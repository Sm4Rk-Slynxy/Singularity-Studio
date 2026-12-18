"""Exercise the review workflow without submitting real GPU requests."""
import queue
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

import app
import board_stills as bs
import h3_image as hi
import director
import h3_identity
import pipeline
import render_guard as guard


class StillTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.inputs=Path(tmp.name)/"demo"/"inputs"
        self.inputs.mkdir(parents=True)
        for name,value in (("JOBS_DIR",Path(tmp.name)),("_job_queue",queue.Queue())):
            mock=patch.object(app,name,value)
            mock.start()
            self.addCleanup(mock.stop)
        self.client=TestClient(app.app)
        plan=h3_identity.resolve(["view","lead"],2,"Dark curls.")
        timeline=director.plan(dict(duration=25),1,10,"chain_only",5,director.Options())
        for c in timeline:
            c.update(story_beat="Open the door.",board_action="Open the door.",board_locked=True,
                     prompt="summary: Open the door.\n\ndetailed_description: Walk."+pipeline.CHAIN_NOTE)
        h3_identity.bind_timeline(timeline,plan,2)
        self.job=dict(job_id="demo",status="awaiting_approval",plan_only=True,settings=dict(comfy_url="local"),
                      timeline=timeline,character_refs=["view.png","lead.png"],aspect_ratio="1:1 (Square)",
                      input_images=["set.png"],image_descriptions=["set"])
        app._save_job(self.job)
        self.api="/api/jobs/demo"
        self.still=self.api+"/clips/2/still"

    def make(self,name="candidate.png"):
        file=self.inputs/name
        Image.new("RGB",(128,128),"green").save(file)
        data=dict(file=name,seed=12,sha256=guard.fingerprint(file))
        with patch.object(bs,"generate",return_value=data):
            response=self.client.post(self.still)
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json()["draft"],data)

    def choose(self,action="use",name="candidate.png"):
        return self.client.post(self.still+"/selection",json=dict(action=action,file=name))

    def test_timed_guides_preserve_chain_and_refs(self):
        def post(frame,name="set.png",action="guide"):
            return self.client.post(self.still+"/selection",json=dict(action=action,frame=frame,file=name))
        Image.new("RGB",(128,128),"blue").save(self.inputs/"set.png")
        self.make()
        self.assertEqual(post(48,"candidate.png").status_code,200)
        self.assertEqual(post(48).status_code,409)
        self.assertEqual(post(0).status_code,400)
        self.assertEqual(post(999).status_code,400)
        self.assertEqual(post(24,"../set.png").status_code,409)
        self.assertEqual(post(24).status_code,200)
        self.assertEqual(post(72).status_code,200)
        self.assertEqual(post(80).status_code,409)
        self.assertEqual(post(72,action="remove_guide").status_code,200)
        self.assertEqual(self.client.post(self.api+"/start-render").status_code,200)
        job=app._load_job("demo")
        shot=job["timeline"][1]
        self.assertEqual(shot["timed_guides"],[dict(frame=24,image=0),dict(frame=48,image=1)])
        self.assertEqual(shot["start_source"],"prev_lastframe")
        self.assertEqual(shot["overlap"],5)
        self.assertEqual(job["character_refs"],self.job["character_refs"])
        self.assertEqual(post(60).status_code,409)

    def test_guide_integrity(self):
        self.make()
        data=dict(action="guide",frame=36,file="candidate.png")
        self.assertEqual(self.client.post(self.still+"/selection",json=data).status_code,200)
        (self.inputs/"candidate.png").write_bytes(b"changed")
        self.assertEqual(self.client.post(self.api+"/start-render").status_code,409)
        self.assertTrue(app._job_queue.empty())

    def test_strict_scene_guide_checks_primary_and_respects_pins(self):
        self.job["timeline"][1]["pin_start"]=True
        app._save_job(self.job)
        Image.new("RGB",(128,128),"blue").save(self.inputs/"set.png")
        data=dict(action="guide",frame=50,file="set.png",strict=True)
        with patch.object(app.face_review,"check",side_effect=["drift","similar"]) as review:
            self.assertEqual(self.client.post(self.still+"/selection",json=data).status_code,409)
            self.assertEqual(self.client.post(self.still+"/selection",json=data).status_code,200)
            review.assert_called_with(self.inputs/"lead.png",self.inputs/"set.png")
        self.assertTrue(app._load_job("demo")["timeline"][1]["pin_start"])

    def test_references_keep_their_roles_and_clean_graph(self):
        c=self.job["timeline"][1]
        self.job["settings"]["custom_loras"]=[dict(lora=guard.REF2V_LORA,on=True)]
        sources=bs.sources(self.job,c)
        self.assertEqual(sources,["view.png","lead.png","set.png"])
        wf=bs.workflow(self.job,c,sources,"test",42,{})
        guard.check_graph(wf,pipeline.FP16_VIDEO_VAE_NAME)
        self.assertEqual(wf["211"]["inputs"]["image"],"lead.png")
        self.assertEqual(wf["131"]["inputs"]["batch_index"],0)
        self.assertNotIn("133",wf)
        self.assertNotIn("220",wf)
        for text in ("Open the door.","from <Picture 2>","<Picture 3> only for the set"):
            self.assertIn(text,wf["104"]["inputs"]["prompt"])
        self.assertEqual(c["reference_plan"]["roles"],["view","lead"])
        self.job["character_refs"]+=["other.png","lighting.png"]
        self.assertEqual(bs.sources(self.job,c),self.job["character_refs"])

    def test_approved_still_is_applied_only_at_render_and_never_becomes_the_face(self):
        self.make()
        self.assertEqual(self.choose().status_code,200)
        self.make("other.png")
        self.assertEqual(self.choose().status_code,409)
        self.assertEqual(app._load_job("demo")["timeline"],self.job["timeline"])
        self.assertTrue(app._job_queue.empty())
        r=self.client.post(self.api+"/start-render")
        self.assertEqual(r.status_code,200,r.text)
        saved=app._load_job("demo")
        self.assertEqual(saved["character_refs"],self.job["character_refs"])
        self.assertEqual(saved["input_images"],["set.png","candidate.png"])
        c=saved["timeline"][1]
        self.assertEqual((c["image_index"],c["start_source"],c["overlap"]),(1,"image",0))
        self.assertEqual(c["visible_frames"],self.job["timeline"][1]["visible_frames"])
        self.assertEqual(c["frames"],pipeline.snap_h3_frames(c["visible_frames"]/24))
        self.assertTrue(c["board_verified"])
        self.assertNotIn(pipeline.CHAIN_NOTE,c["prompt"])
        self.assertNotIn("preceding frames",c["prompt"])
        self.assertEqual(saved["timeline"][2]["start_source"],"prev_lastframe")
        self.assertEqual(self.client.post(self.still).status_code,409)

    def test_restore_discard_and_edit(self):
        self.make()
        self.choose()
        self.assertIn("draft",self.choose("restore").json())
        self.assertEqual(self.choose("discard").json(),{})
        self.make()
        self.choose()
        response=self.client.post(self.api+"/timeline",json=dict(clips=[dict(idx=2,unlock=True,story_beat="Dance.")]))
        self.assertEqual(response.status_code,200,response.text)
        self.assertFalse(app._load_job("demo")["board_stills"])

    def test_no_implicit_approval(self):
        self.make()
        self.assertEqual(self.client.post(self.api+"/start-render").status_code,200)
        self.assertEqual(app._load_job("demo")["timeline"][1]["start_source"],"prev_lastframe")

    def test_link_shared_frame_only_if_previous_end_is_free(self):
        self.make()
        data=dict(action="use",file="candidate.png",bridge=True)
        original=app._load_job("demo")
        pinned=app._load_job("demo")
        pinned["timeline"][0]["pin_end"]=True
        app._save_job(pinned)
        self.assertEqual(self.client.post(self.still+"/selection",json=data).status_code,409)
        app._save_job(original)
        self.assertEqual(self.client.post(self.still+"/selection",json=data).status_code,200)
        self.assertEqual(self.client.post(self.api+"/start-render").status_code,200)
        saved=app._load_job("demo")
        self.assertEqual(saved["timeline"][0]["end_image"],1)
        self.assertEqual(saved["timeline"][1]["image_index"],1)
        self.assertEqual(saved["character_refs"],self.job["character_refs"])

    def test_drift_flag_requires_manual_confirmation(self):
        Image.new("RGB",(128,128),"green").save(self.inputs/"lead.png")
        with patch.object(app.face_review,"check",return_value="drift"):
            data=dict(file="candidate.png",seed=12,sha256="test")
            with patch.object(bs,"generate",return_value=data):
                response=self.client.post(self.still,json={"engine":"moss"})
        self.assertEqual(response.json()["draft"]["face_review"],"drift")
        self.assertEqual(self.choose().status_code,409)
        accept=self.client.post(self.still+"/selection",json=dict(action="use",file="candidate.png",accept_drift=True))
        self.assertEqual(accept.status_code,200)

    def test_strict_rejection_keeps_approved_shot(self):
        self.make()
        self.choose()
        Image.new("RGB",(128,128),"green").save(self.inputs/"lead.png")
        with patch.object(app.face_review,"check",return_value="drift"), \
             patch.object(bs,"generate",return_value=dict(file="rejected.png")):
            response=self.client.post(self.still,json={"engine":"realism","strict":True})
            self.assertEqual(response.status_code,409)
        entry=app._load_job("demo")["board_stills"]["2"]
        self.assertNotIn("draft",entry)
        self.assertEqual(entry["approved"]["file"],"candidate.png")

    def test_extra_face_crop_does_not_displace_scene_or_lead(self):
        c=self.job["timeline"][1]
        wf=bs.workflow(self.job,c,["view","lead","set","face"],"test",42,{},cropped=True)
        prompt=wf["104"]["inputs"]["prompt"]
        for text in ("from <Picture 2>","<Picture 3> only for the set","<Picture 4> is a close-up"):
            self.assertIn(text,prompt)
        self.assertEqual(c["reference_plan"]["roles"],["view","lead"])

    def test_native_still_keeps_original_primary_across_shots(self):
        with patch.object(hi,"generate",return_value=dict(file="new.png")) as generate:
            response=self.client.post(self.still,json=dict(engine="image",notes="Golden hour",keep=["hair"]))
            self.assertEqual(response.status_code,200,response.text)
        args=generate.call_args.args
        self.assertEqual([p.name for p in args[2]],["lead.png","view.png","set.png"])
        for text in ("Open the door.","Golden hour","<Picture 1> as the original lead","<Picture 3> only"):
            self.assertIn(text,args[1])
        self.assertNotIn("clothes",args[1])
        self.assertEqual(app._load_job("demo")["timeline"][1]["reference_plan"]["primary"],2)

    def test_bad_grid_retry_cannot_replace_an_approved_start(self):
        self.make()
        self.choose()
        def download(url, item, destination):
            # Alternate the brightness of 16 px squares in both directions.
            im=Image.new("L",(128,128))
            im.putdata([255*((x//16+y//16)%2) for y in range(128) for x in range(128)])
            im.save(destination)
        history={"outputs":{"132":{"images":[{}]}}}
        with patch.object(pipeline,"fetch_comfy_capabilities",return_value={}), \
                patch.object(pipeline,"upload_to_comfy",side_effect=lambda u,p,n:n), \
                patch.object(pipeline,"queue_and_wait",return_value=history), \
                patch.object(pipeline,"download_comfy_file",side_effect=download):
            response=self.client.post(self.still)
            self.assertEqual(response.status_code,502)
            self.assertIn("Grid detected",response.json()["detail"])
        saved=app._load_job("demo")["board_stills"]["2"]
        self.assertNotIn("draft",saved)
        self.assertEqual(saved["approved"]["file"],"candidate.png")

    def test_pins_and_missing_approved_file_block_changes(self):
        self.make()
        self.choose()
        (self.inputs/"candidate.png").write_bytes(b"changed")
        self.assertEqual(self.client.post(self.api+"/start-render").status_code,409)
        self.assertTrue(app._job_queue.empty())
        self.job["timeline"][1]["pin_start"]=True
        app._save_job(self.job)
        self.assertEqual(self.client.post(self.still).status_code,409)

    def test_edit_during_generation_rejects_stale_result(self):
        def change(*args):
            self.assertEqual(self.client.post(self.api+"/start-render").status_code,409)
            self.job["timeline"][1]["story_beat"]="Changed"
            app._save_job(self.job)
            return dict(file="old.png")
        with patch.object(bs,"generate",side_effect=change):
            self.assertEqual(self.client.post(self.still).status_code,409)
        self.assertNotIn("board_stills",app._load_job("demo"))
        self.assertNotIn("demo",app._making_stills)
