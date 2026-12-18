"""Offline checks for the shot board, vocal guides and fixed-clock video edits."""
import io
import json
import queue
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import wave

from fastapi.testclient import TestClient
from PIL import Image

import app
import director
import pipeline
import song_edit
import storyboard


def answer(value):
    content = json.dumps(value)
    return io.BytesIO(json.dumps(dict(choices=[dict(message=dict(content=content))])).encode())


SETTINGS = dict(llm_model="stub", llm_base_url="http://localhost:1234/v1")


class BoardTests(unittest.TestCase):
    def test_adult_writer_protects_written_actions_and_is_opt_in(self):
        req = storyboard.Request(story="Two adults meet on a platform.", shots=[
            dict(at=0, frames=120, energy=.3, action="Turn away."),
            dict(at=120, frames=120, energy=.5)])
        self.assertFalse(req.nsfw_mode)
        self.assertFalse(director.Options().nsfw_mode)
        with patch("urllib.request.urlopen", return_value=answer([
                dict(id=1,action="Wait."), dict(id=2,action="Go.")])) as ai:
            self.assertEqual(storyboard.write(req, SETTINGS), ["Wait.", "Go."])
            self.assertNotIn("NSFW", json.loads(ai.call_args.args[0].data)["messages"][0]["content"])
        req.nsfw_mode=True
        with patch("urllib.request.urlopen", return_value=answer([dict(id=2,action="Go.")])) as ai:
            self.assertEqual(storyboard.write(req, SETTINGS), ["Turn away.", "Go."])
            messages=json.loads(ai.call_args.args[0].data)["messages"]
            self.assertIn(pipeline.ADULT_WRITER, messages[0]["content"])
            self.assertEqual(json.loads(messages[1]["content"])["requested_ids"], [2])
        with patch("urllib.request.urlopen",return_value=answer([dict(id=1,action="Change.")])), self.assertRaises(ValueError):
            storyboard.write(req, SETTINGS)

    def test_mature_planning_and_edits(self):
        demo=app.STATIC_DIR/"horizon"
        files={"audio":("mix.mp3",(demo/"Horizon.mp3").read_bytes()),
               "images":("scene.jpg",(demo/"01.jpg").read_bytes())}
        opts=director.Options(nsfw_mode=True,stop=19,board=[dict(at=0,action="Turn away.")])
        with tempfile.TemporaryDirectory() as tmp, patch.object(app,"JOBS_DIR",Path(tmp)), \
                patch.object(app,"_job_queue",queue.Queue()), patch.object(director,"cached",return_value="Station."), \
                patch.object(director,"Lookahead",side_effect=AssertionError("Locked shots cannot be rewritten")):
            client=TestClient(app.app)
            r=client.post("/api/jobs",files=files,data=dict(direction=opts.model_dump_json(),plan_only=True,
                story_prompt="Meet at a station.",prompt_ai_mode="openai_vlm",auto_lyrics=False,**SETTINGS))
            self.assertEqual(r.status_code,200,r.text[:100])
            key=r.json()["job_id"]
            n=len(app._load_job(key)["timeline"])
            self.assertGreater(n,1)
            with patch("urllib.request.urlopen",return_value=answer(["Change."]+["Wave."]*(n-1))) as ai:
                app._run_job_pipeline(key,"plan_only")
                messages=json.loads(ai.call_args.args[0].data)["messages"]
                self.assertIn(pipeline.ADULT_WRITER,messages[0]["content"])
                self.assertIn("Turn away.",messages[1]["content"])
            job=app._load_job(key)
            self.assertEqual(job["status"],"awaiting_approval",job.get("error"))
            self.assertEqual(job["director"]["sampling"],"clean")
            self.assertTrue(all(s["board_verified"] for s in job["timeline"]))
            self.assertEqual(job["timeline"][0]["board_action"],"Turn away.")
            self.assertEqual(job["timeline"][1]["board_action"],"Wave.")
            url=f"/api/jobs/{key}/timeline"
            change=dict(idx=1,story_beat="Walk away.")
            self.assertEqual(client.post(url,json={"clips":[change]}).status_code,409)
            change["unlock"]=True
            self.assertEqual(client.post(url,json={"clips":[change]}).status_code,200)
            shot=app._load_job(key)["timeline"][0]
            self.assertTrue(shot["board_verified"])
            self.assertIn(pipeline.ADULT_DIRECTION,shot["prompt"])
            self.assertEqual(shot["board_action"],"Walk away.")
            shot["prompt"]=shot["prompt"].replace("Walk away.","Turn around.",1)
            with self.assertRaisesRegex(ValueError,"exact storyboard action"):
                storyboard.approve(shot)

    def test_lock_and_order(self):
        req = storyboard.Request(story="Catch a train.", shots=[
            dict(at=0, frames=120, energy=.3),
            dict(at=120, frames=120, energy=.7, locked=True, action="Board."),
            dict(at=240, frames=120, energy=.1)])
        with patch("storyboard.urllib.request.urlopen",return_value=answer(
                [dict(id=3,action="Depart."),dict(id=1,action="Wait.")])):
            self.assertEqual(storyboard.write(req, SETTINGS),["Wait.","Board.","Depart."])
        for ids in ([1,2,3],[1],[1,1]):
            with patch("storyboard.urllib.request.urlopen",return_value=answer(
                    [dict(id=i,action="Wrong.") for i in ids])), self.assertRaises(ValueError):
                storyboard.write(req, SETTINGS)

    def test_incomplete_times_and_cut_words(self):
        with self.assertRaises(ValueError):
            song_edit.timed_text("[00:01] First line\nsecond line",12)
        shots = [dict(start_sec=i*2,dur_sec=2) for i in range(2)]
        for text in ("[00:01] one two three four\n[00:05]",
                     "1\n00:00:01,000 --> 00:00:05,000\none two three four\n"):
            song_edit.assign_cues(shots,song_edit.timed_text(text,6),1)
            self.assertEqual([s["lyrics"] for s in shots],["one two","three four"])

    def test_scene_override_survives_chained_crop(self):
        opts=director.Options(start=7,stop=11,board=[dict(at=0,scene=1)])
        shots=director.plan(dict(duration=18),2,5,"chain_only",5,opts)
        self.assertEqual({s["image_index"] for s in shots},{1})
        self.assertEqual(shots[0]["start_source"],"image")

    def test_marker_and_crop(self):
        opts=director.Options(mode="cuts",markers=[dict(time=3,image=1)],start=1,
            board=[dict(at=0,action="Open",locked=True),dict(at=72,camera="orbit")],
            transition="dissolve")
        shots=director.plan(dict(duration=6),2,12,"sections",5,opts)
        self.assertEqual(shots[0]["board_action"],"Open")
        self.assertIsNone(shots[0]["end_image"])
        self.assertEqual(shots[1]["camera"],"orbit")
        self.assertEqual(shots[1]["transition"],"dissolve")
        opts.pin=True
        self.assertEqual(director.plan(dict(duration=6),2,12,"sections",5,opts)[1]["transition"],"cut")
        opts.markers=[]
        with self.assertRaises(ValueError):
            director.plan(dict(duration=6),2,12,"sections",5,opts)

    def test_cutaway_keeps_song_without_a_performance_cue(self):
        shot=dict(idx=1,energy=.3,lyrics="Watch the stars.",start_source="image")
        storyboard.apply(shot,storyboard.Shot(at=0,cutaway=True,locked=True,action="A star falls."),1)
        pipeline.recompile_timeline_prompts([shot])
        storyboard.approve(shot)
        self.assertIn("A star falls.",shot["prompt"])
        self.assertNotIn("<d>",shot["prompt"])
        self.assertNotIn("locks eyes",shot["prompt"])
        self.assertEqual(shot["lyrics"],"Watch the stars.")

    def test_guide_and_approval(self):
        demo=app.STATIC_DIR/"horizon"
        audio=(demo/"Horizon.mp3").read_bytes()
        files={"audio":("mix.mp3",audio),"vocal_stem":("guide.mp3",audio),
               "images":("scene.jpg",(demo/"01.jpg").read_bytes())}
        opts=director.Options(start=1,stop=13,board=[dict(at=0,action="Wave from the bridge.",locked=True)])
        with tempfile.TemporaryDirectory() as tmp, patch.object(app,"JOBS_DIR",Path(tmp)), \
                patch.object(app,"_job_queue",queue.Queue()):
            client=TestClient(app.app)
            r=client.post("/api/jobs",files=files,data=dict(direction=opts.model_dump_json(),plan_only=True,
                prompt_ai_mode="off",auto_lyrics=False,lyrics_notes="[00:01] Hello there\n[00:03]"))
            self.assertEqual(r.status_code,200,r.text[:100])
            key=r.json()["job_id"]
            app._run_job_pipeline(key,"plan_only")
            job=app._load_job(key)
            self.assertEqual(job["status"],"awaiting_approval",job.get("error"))
            shots=job["timeline"]
            self.assertGreaterEqual(len(shots),3)
            self.assertTrue(shots[0]["board_verified"])
            self.assertEqual(shots[0]["lyrics"],"Hello there")
            self.assertIn("Wave from the bridge.",shots[0]["prompt"])
            self.assertNotEqual(job["input_audio"],job["vocal_guide"])
            root=Path(tmp)/key
            song_edit.slice_guide(root/"inputs"/job["vocal_guide"],shots,root/"slices")
            for shot in shots:
                with wave.open(str(root/"slices"/f"clip_{shot['idx']:02d}.wav")) as sound:
                    self.assertEqual(sound.getnframes(),shot["frames"]*2000)
            url=f"/api/jobs/{key}/timeline"
            change=dict(idx=1,story_beat="Walk away.")
            self.assertEqual(client.post(url,json={"clips":[change]}).status_code,409)
            change["unlock"]=True
            self.assertEqual(client.post(url,json={"clips":[change]}).status_code,200)
            job=app._load_job(key)
            self.assertFalse(job["timeline"][0]["board_locked"])
            self.assertTrue(job["timeline"][1]["needs_render"])
            self.assertIn("Walk away.",job["timeline"][0]["prompt"])

    def test_cuts_visual_review_and_transitions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"cuts.mp4"
            subprocess.run([pipeline.FFMPEG_BIN,"-v","error","-f","lavfi","-i",
                r"color=red:s=160x90:r=24:d=6,drawbox=x=0:y=0:w=iw:h=ih:color=blue:t=fill:enable=gte(n\,72)",
                "-c:v","libx264",str(path)],check=True)
            r=TestClient(app.app).post("/api/storyboard/scenes",files=dict(video=("clip.mp4",path.read_bytes())))
            self.assertEqual([s["frame"] for s in r.json()["scenes"]],[0,72])
            with patch("storyboard.urllib.request.urlopen",return_value=answer(
                    dict(verdict="uncertain",reason="No motion."))):
                result=storyboard.compare(path,dict(story_beat="Walk.",frames=144),SETTINGS)
                self.assertEqual(result["verdict"],"uncertain")
                import base64
                image=Image.open(io.BytesIO(base64.b64decode(result["sample"].split(",")[1])))
                self.assertEqual(image.size,(1152,384))
            for mode in ("dissolve","black","white"):
                for rate in (24,48):
                    filters=director.video_filters(rate,6,False,[dict(start_frame=72,
                        transition_frames=8,transition=mode)])
                    data=subprocess.check_output([pipeline.FFMPEG_BIN,"-v","error","-i",str(path),"-vf",
                        filters+",scale=1:1,format=rgb24","-f","rawvideo","-"])
                    self.assertEqual(len(data),6*rate*3)
                    middle=data[rate*9:rate*9+3]
                    if mode=="dissolve":
                        self.assertGreater(min(middle[0],middle[2]),60)
                    elif mode=="black":
                        self.assertLess(max(middle),10)
                    else:
                        self.assertGreater(min(middle),240)
