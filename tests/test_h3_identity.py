import json
import queue
import sys
import tempfile
import unittest
from itertools import product
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from fastapi.testclient import TestClient
import app
import h3_identity as identity
import pipeline
import render_guard


class ReferenceTests(unittest.TestCase):
    def test_all_role_combinations(self):
        for n in range(1,5):
            for roles in product(identity.ROLES, repeat=n):
                if roles.count("lead") == 1:
                    plan = identity.resolve(roles,n)
                    self.assertEqual(plan["primary"], roles.index("lead")+1)
                    for i in range(1,n+1):
                        self.assertIn(f"<Picture {i}>", plan["definition"])
                else:
                    with self.assertRaises(ValueError):
                        identity.resolve(roles,n)
        self.assertIsNone(identity.resolve([],4))
        with self.assertRaises(ValueError):
            identity.resolve(["lead"],2)

    def test_refinement_and_fallback(self):
        plan = identity.resolve(["environment","lead","view","second"],4,"",
                                ["BAD SCENE","oval face","BAD ANGLE","short hair"])
        self.assertIn("oval face",plan["definition"])
        self.assertIn("short hair",plan["definition"])
        self.assertNotIn("BAD",plan["definition"])
        text=pipeline.generate_clip_prompt(idx=2,total=3,energy=.7,lyric_hint="Stay here",
                                            num_char_refs=4,preserve_nsfw=False,has_motion_ref=True)
        locked=identity.apply(text, plan, True, True)
        self.assertEqual(identity.apply(locked, plan, True, True),locked)
        self.assertIn("<d>[English] Stay here</d>",locked)
        self.assertIn("look of <Picture 2>.",locked)
        self.assertIn("<Video 1>",locked)
        self.assertEqual(identity.apply(text,None),text)
        with self.assertRaises(ValueError):
            identity.validate(locked+" <Picture 5>",plan,4)

    def test_plan_edit_reroll_and_conditioning(self):
        client=TestClient(app.app)
        media=ROOT/"static"/"horizon"
        files=[("audio",("song.mp3",(media/"Horizon.mp3").read_bytes(),"audio/mpeg"))]
        files.extend(("character_refs",(f.name,f.read_bytes(),"image/jpeg")) for f in sorted(media.glob("*.jpg")))
        opts=dict(reference_roles=["environment","lead","view","second"],identity_notes="Oval glasses",
                  start=0,stop=12)
        with tempfile.TemporaryDirectory() as tmp, patch.object(app,"JOBS_DIR",Path(tmp)),patch.object(app,"_job_queue",queue.Queue()):
            data=dict(plan_only=True,auto_lyrics=False,prompt_ai_mode="off",direction=json.dumps(opts),
                      clip_seconds=5,ref_binding_strength=1.25,preserve_nsfw=False)
            res=client.post("/api/jobs",files=files,data=data)
            self.assertEqual(res.status_code,200, res.text[:140])
            job_id=res.json()["job_id"]
            app._run_job_pipeline(job_id,"plan_only")
            job=app._load_job(job_id)
            self.assertEqual(job["status"],"awaiting_approval")
            self.assertGreater(len(job["timeline"]),1)
            for c in job["timeline"]:
                self.assertIn("Oval glasses",c["prompt"])
                self.assertEqual(c["reference_plan"]["primary"],2)
            url=f"/api/jobs/{job_id}"
            rejected=client.post(url+"/timeline",json={"clips":[{"idx":1,"prompt":"Shot with <Subject 9>"}]})
            self.assertEqual(rejected.status_code,400)
            edited=client.post(url+"/timeline",json={"clips":[{"idx":1,"story_beat":"Turn toward the sun."}]})
            self.assertIn("Oval glasses",edited.json()["timeline"][0]["prompt"])
            self.assertEqual(client.post(url+"/clips/2/reroll",json={}).status_code,409)
            self.assertEqual(client.post(url+"/start-render").status_code,200)
            app._update_job(job_id,status="completed")
            reroll=client.post(url+"/clips/2/reroll",json={"lyrics":"Keep moving"})
            self.assertEqual(reroll.status_code,200)
            shot=app._load_job(job_id)["timeline"][1]
            self.assertIn("Keep moving", shot["prompt"])
            self.assertIn("original photos",shot["prompt"])
            shot["end_comfy_name"]="end.png"
            wf=pipeline.build_fast_h3_workflow(
                template=json.loads(pipeline.FAST_WORKFLOW_PATH.read_text(encoding="utf8")),
                spec=shot, start_image_comfy_name=None, start_video_comfy_name="tail.mp4",
                character_ref_comfy_names=["scene.png","lead.png","profile.png","guest.png"],
                ref_binding_strength=1.25, audio_comfy_name="song.wav",audio_mode="native_lock",
                aspect_ratio="16:9 (Widescreen)",job_id=job_id,**render_guard.CLEAN)
            render_guard.check_graph(wf,pipeline.FP16_VIDEO_VAE_NAME)
            self.assertNotIn("225", wf)
            self.assertIn("lead performer from <Picture 2>",wf["104"]["inputs"]["prompt"])
            self.assertEqual(wf["211"]["inputs"]["image"],"lead.png")
            self.assertEqual(wf["104"]["inputs"]["ref_images.ref_image_1"],["211",0])
            self.assertEqual(wf["223"]["inputs"]["positive"],["220",0])
            self.assertEqual(wf["104"]["inputs"]["prompt"],shot["prompt"])
