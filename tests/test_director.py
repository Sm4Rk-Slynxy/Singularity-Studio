"""Timing, conditioning and offline output tests for Director mode."""
import json
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch, Mock


from fastapi.testclient import TestClient
from PIL import Image

import app
import director as d
import pipeline as p


class DirectorTests(unittest.TestCase):
    def test_four_minutes_and_fractional_tracks(self):
        for duration in (5, 12.25, 12.3, 24.947, 240, 360.58):
            for chain in (1,5):
                for mode in ("sections","chain_only","every_clip"):
                    for count in (0,1,4):
                        tl=d.plan(dict(duration=duration,drops=[8,33,70,120]),count,12,mode,chain,d.Options())
                        cursor=0
                        for c in tl:
                            self.assertEqual(c["start_frame"],cursor)
                            self.assertEqual(c["frames"]%17,5)
                            self.assertLessEqual(c["frames"],294)
                            self.assertGreaterEqual(c["frames"]-c["overlap"],c["visible_frames"])
                            cursor+=c["visible_frames"]
                        self.assertEqual(cursor,round(duration*24))

    def test_beats_and_markers(self):
        audio=dict(duration=48,onsets=[0]*1152)
        audio["onsets"][289]=.5
        self.assertEqual(d.plan(audio,2,12,"sections",5,d.Options(beat=True))[1]["start_frame"],289)
        opts=d.Options(mode="loop",first=2,markers=[dict(time=17.5,image=1)],pin=True)
        tl=d.plan(audio,3,12,"every_clip",5,opts)
        self.assertEqual(tl[0]["image_index"],2)
        self.assertEqual(tl[-1]["end_image"],2)
        middle=next(i for i,c in enumerate(tl) if c["start_sec"]==17.5)
        self.assertEqual(tl[middle-1]["end_image"],1)
        self.assertTrue(tl[middle]["pin_start"])
        with self.assertRaises(ValueError):
            d.plan(audio,2,12,"sections",5,opts)

    def test_workflow_end_conditions(self):
        tpl=json.loads(p.FAST_WORKFLOW_PATH.read_text(encoding="utf8"))
        def graph(visible,refs=None,tail=None):
            spec=dict(idx=1,frames=124,visible_frames=visible,overlap=5 if tail else 0,
                      prompt="A volcanic shore",end_comfy_name="finish.png")
            return p.build_fast_h3_workflow(tpl,spec,"first.png","song.wav","native_lock",
                     "16:9 (Widescreen)",.44,6,"check",character_ref_comfy_names=refs,
                     start_video_comfy_name=tail)
        wf=graph(124)
        self.assertEqual(wf["104"]["inputs"]["first_frame"],["114",0])
        self.assertEqual(wf["104"]["inputs"]["last_frame"],["222",0])
        for refs in ([],["actor.png"]):
            wf=graph(115,refs,"tail.mp4")
            self.assertEqual(wf["223"]["inputs"]["frame_idx"],119)
            self.assertEqual(wf["223"]["inputs"]["positive"],["220",0])
            self.assertEqual(wf["16"]["inputs"]["conditioning"],["223",0])
            self.assertIn("201",wf)
        self.assertEqual(graph(124,["actor.png"])["223"]["inputs"]["frame_idx"],-1)

    def test_turbo_job_preserves_profile_after_approval_and_resume(self):
        client=TestClient(app.app)
        base=app.STATIC_DIR/"horizon"
        files={"audio":("song.mp3",(base/"Horizon.mp3").read_bytes()),
               "images":("scene.jpg",(base/"03.jpg").read_bytes())}
        with tempfile.TemporaryDirectory() as tmp, patch.object(app,"JOBS_DIR",Path(tmp)), patch.object(app,"_job_queue",queue.Queue()):
            response=client.post("/api/jobs",files=files,data=dict(direction=d.Options(sampling="ref2v_4step",
                test=True).model_dump_json(),plan_only=True,prompt_ai_mode="off",auto_lyrics=False,
                unet_model="old_8stepTurbo.safetensors",custom_loras=json.dumps([
                    dict(on=True,lora="creative.safetensors",strength=1),
                    dict(on=True,lora=p.TURBO_4STEP_REF2V_LORA,strength=1)])))
            self.assertEqual(response.status_code,200)
            key=response.json()["job_id"]
            app._run_job_pipeline(key,"plan_only")
            self.assertEqual(app._load_job(key)["status"],"awaiting_approval")
            for endpoint in ("start-render","resume","clips/1/reroll"):
                r=client.post(f"/api/jobs/{key}/{endpoint}",json={})
                self.assertEqual(r.status_code,200)
                settings=app._load_job(key)["settings"]
                self.assertEqual(settings["steps"],4)
                self.assertEqual(settings["speed_preset"],"turbo_4step")
                self.assertEqual(settings["unet_model"],p.DEFAULT_H3_MODEL)
                self.assertEqual(len(settings["custom_loras"]),1)
                app._update_job(key,status="failed")
            self.assertEqual(app._load_config()["steps"],8)

    def test_selected_job_and_edit(self):
        client=TestClient(app.app)
        base=app.STATIC_DIR/"horizon"
        files=[("audio",("song.mp3",(base/"Horizon.mp3").read_bytes(),"audio/mpeg"))]
        files.extend(("images",(f.name,f.read_bytes(),"image/jpeg")) for f in sorted(base.glob("*.jpg")))
        with tempfile.TemporaryDirectory() as tmp, patch.object(app,"JOBS_DIR",Path(tmp)), patch.object(app,"_job_queue",queue.Queue()):
            opts=d.Options(mode="sequence",start=14,stop=19,pin=True)
            response=client.post("/api/jobs",files=files,data=dict(direction=opts.model_dump_json(),
                                 plan_only=True,prompt_ai_mode="off",auto_lyrics=False,steps=6,megapixels=.48,
                                 speed_preset="fast_6step",vae_mode="tiled_fp16",attention_accel="sol_bf16"))
            self.assertEqual(response.status_code,200)
            job=response.json()
            self.assertEqual(job["audio_duration"],5)
            for key,expected in dict(steps=8,megapixels=0.44,vae_mode="standard_fp16",speed_preset="quality_8step",
                                    attention_accel="off",diffusion_cache="off",low_vram_mode="balanced").items():
                self.assertEqual(app.DEFAULT_CONFIG[key],expected)
                self.assertEqual(job["settings"][key],expected)
            self.assertEqual(job["timeline"][0]["end_image"],1)
            self.assertEqual(job["timeline"][1]["image_index"],1)
            app._run_job_pipeline(job["job_id"],"plan_only")
            edited=app.update_job_timeline(job["job_id"],dict(clips=[dict(idx=1,first_override="2",end_image="3")]))
            self.assertEqual(edited["timeline"][0]["end_image"],3)
            self.assertEqual(edited["timeline"][0]["image_index"],2)

    def test_memory_recovery_respects_other_work(self):
        self.assertTrue(p.memory_error(RuntimeError("Fault failed: 2")))
        self.assertTrue(p.memory_error(RuntimeError("VRAM grow failed: 231340032 bytes")))
        self.assertFalse(p.memory_error(RuntimeError("Missing input")))
        with patch.object(p,"check_comfy_status") as status, patch.object(p,"free_comfy_memory") as release:
            status.return_value={"queue_running":0,"queue_pending":1}
            self.assertFalse(p.release_idle_cache("local",print))
            release.assert_not_called()
            status.return_value={"queue_running":0,"queue_pending":0}
            self.assertTrue(p.release_idle_cache("local",print))
            release.assert_called_once_with("local")

    def test_batch_and_cache(self):
        response=Mock()
        response.__enter__=lambda x:x
        response.__exit__=lambda *a:False
        response.read.return_value=json.dumps({"choices":[{"message":{"content":'["Arc left","Pull back"]'}}]})
        shots=[dict(idx=i,energy=.4,image_index=0,lyrics="song",prompt="detailed_description: <d>song</d>") for i in [1,2]]
        with patch("urllib.request.urlopen",return_value=response) as fetch:
            d.batch_prompts(shots,[],"",dict(llm_model="test",llm_base_url="http://localhost"),print,threading.Event())
            self.assertEqual(fetch.call_count,1)
            self.assertIn("Arc left <d>song",shots[0]["prompt"])
        calls=[]
        def analyze(**kwargs):
            calls.append(1)
            return "test"
        for _ in range(2):
            d.cached(analyze,Path(__file__),d.Options(),log_fn=print)
        self.assertEqual(len(calls),1)

    def test_seams_and_padding_are_removed_without_intermediate_encodes(self):
        with tempfile.TemporaryDirectory(prefix="studio's join ") as tmp:
            folder=Path(tmp)
            (folder/"clips").mkdir()
            def ff(*args):
                subprocess.run([p.FFMPEG_BIN,"-v","error","-y","-f","lavfi","-i",*args],check=True)
            audio=folder/"song.wav"
            ff("sine=duration=3",audio)
            shots=[]
            for i,(color,skip) in enumerate([("red",0),("blue",5),("lime",1)],1):
                clip=folder/"clips"/f"clip_{i:02d}_24fps.mp4"
                ff(f"color={color}:s=160x96:r=24,drawbox=c=black:t=fill:enable='lt(n,{skip})+gte(n,{skip+24})'",
                   "-frames:v",str(skip+26),clip)
                shots.append(dict(idx=i,visible_frames=24,overlap=skip,
                                  start_source="prev_lastframe" if skip else "image"))
            master,_,_=p.assemble_24fps(folder,audio,shots,print,fade=False)
            rgb=subprocess.check_output([p.FFMPEG_BIN,"-v","error","-i",str(master),"-vf","scale=1:1",
                                        "-pix_fmt","rgb24","-f","rawvideo","-"])
            self.assertEqual(len(rgb),72*3)
            for i in range(72):
                self.assertGreater(rgb[3*i+(0,2,1)[i//24]],220)
            self.assertFalse(list(folder.rglob("*seam*")))
            original=master.read_bytes()
            with patch.object(d,"encode",side_effect=RuntimeError("encode failed")), self.assertRaises(RuntimeError):
                p.assemble_24fps(folder,audio,shots,print)
            self.assertEqual(master.read_bytes(),original)

    def test_encoder_reports_cause(self):
        with patch.object(d.subprocess,"run",return_value=Mock(returncode=255,stderr=b"decoder stopped")):
            with self.assertRaisesRegex(RuntimeError,"exit 255.*decoder stopped"):
                d.encode(["ffmpeg","out.mp4"],False,print)

    def test_chain_and_exact_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            clips=folder/"clips"
            clips.mkdir()
            song=folder/"master.wav"
            def ff(*args):
                subprocess.run([p.FFMPEG_BIN,"-v","error","-y",*args],check=True)
            ff("-f","lavfi","-i","sine=duration=14","-ar","48000",song)
            shots=d.plan(dict(duration=14),2,10,"sections",5,d.Options(mode="anchors",last=1,pin=True))
            self.assertEqual(shots[1]["overlap"],5)
            colors=["red","blue"]
            paths=[]
            for c,color in zip(shots,colors):
                clip=clips/f"clip_{c['idx']:02d}_24fps.mp4"
                path=folder/(color+".png")
                Image.new("RGB",(192,128),color).save(path)
                paths.append(path)
                ff("-f","lavfi","-i","testsrc2=size=192x128:rate=24","-frames:v",str(c["frames"]),clip)
                d.normalize_clip(c,clip,clips/"last.png",None,False,print)
            assembled,_,probe=p.assemble_24fps(folder,song,shots,print,fade=False)
            self.assertEqual(int(probe["streams"][0]["nb_frames"]),336)
            final=d.pin_frames(assembled,shots,paths,False,print)
            raw=subprocess.check_output([p.FFMPEG_BIN,"-v","error","-i",str(final),"-vf",
                 "select=eq(n\\,0)+eq(n\\,335),scale=1:1","-pix_fmt","rgb24","-fps_mode","passthrough","-f","rawvideo","-"])
            self.assertEqual(len(raw),6)
            self.assertGreater(raw[0],220)
            self.assertGreater(raw[5],220)
