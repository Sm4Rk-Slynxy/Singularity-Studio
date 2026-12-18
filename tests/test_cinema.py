import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.parse

import director
import h3_cinema as cinema
import pipeline
import render_guard as guard


class CinemaTests(unittest.TestCase):
    def graph(self, mode, steppe, refs=True, audio="native_lock"):
        return pipeline.build_fast_h3_workflow(
            template=json.loads(pipeline.FAST_WORKFLOW_PATH.read_text(encoding="utf-8")),
            spec=dict(idx=1,frames=141,visible_frames=120,overlap=5,prompt="A red train at sunrise.",
                      end_comfy_name="end.png",guide_files=[(24,"a.png"),(48,"b.png"),(96,"c.png")]),
            start_image_comfy_name="first.png",audio_comfy_name="speech.wav",audio_mode=audio,
            aspect_ratio="16:9",job_id="test",character_ref_comfy_names=["lead.png"] if refs else [],
            capabilities={"nodes":{"TS_FreeVRAM":True},"turbo_loras":{"ref2v_4step":guard.REF2V_LORA}},
            custom_loras=[],keep_workflow_loras=False,
            steppe=steppe,**guard.profile(mode))

    def test_default_and_graph_matrix(self):
        self.assertEqual(director.Options().sampling,"clean")
        self.assertFalse(director.Options().steppe)
        self.assertEqual(guard.profile("clean")["steps"],8)
        for mode in ("clean",cinema.PI,"ref2v_4step"):
            for steppe in (False,True):
                for audio in ("none","native_lock"):
                    with self.subTest(mode=mode,steppe=steppe,audio=audio):
                        wf=self.graph(mode,steppe,audio=audio)
                        guard.check_graph(wf,pipeline.FP16_VIDEO_VAE_NAME,mode,steppe)
                        node=wf["16"]["inputs"]["conditioning"][0]
                        frames=[]
                        while wf[node]["class_type"]=="MiniMaxH3AddGuide":
                            frames.append(wf[node]["inputs"]["frame_idx"])
                            node=wf[node]["inputs"]["positive"][0]
                        self.assertEqual(frames,[124,101,53,29,0])
                        self.assertEqual(node,"104")
                        self.assertEqual(wf["104"]["inputs"]["ref_images.ref_image_0"],["210",0])
                        self.assertEqual(wf["91"]["inputs"]["audio"],["201",2] if audio=="native_lock" else ["23",0])
                        if steppe:
                            self.assertEqual(wf["252"]["inputs"]["av_latent"],["246",0])
                            self.assertFalse(wf["254"]["inputs"]["temporal"])
                        if mode==cinema.PI:
                            self.assertEqual(wf["10"]["class_type"],"VAEDecode" if steppe else "DWD Decode")
                            self.assertEqual(wf["9"]["inputs"]["final_step_size_scale"],.5)
                            self.assertNotIn("121",wf)
                            self.assertEqual(wf["6"]["inputs"]["unet_name"],cinema.BASE)
                            with self.assertRaises(RuntimeError):
                                guard.check_graph(wf,pipeline.FP16_VIDEO_VAE_NAME,"clean",steppe)

    def test_reject_mixed_or_changed_graph(self):
        for key,field,value in [("250","adapter_name","bad"),("254","temporal",True),
                                ("9","max_raw_t",.8),("17","sampler_name","lcm")]:
            wf=self.graph(cinema.PI,True,False)
            wf[key]["inputs"][field]=value
            with self.assertRaises(RuntimeError):
                guard.check_graph(wf,pipeline.FP16_VIDEO_VAE_NAME,cinema.PI,True)
        self.assertEqual(pipeline.sampling_inputs(cinema.PI,"other",[dict(lora="old")]),(cinema.BASE,[]))

    def test_optional_h3_tiling_and_release_models(self):
        fields={"Load LakonLab Adapter":dict(adapter_name=[[cinema.ADAPTER]],model=[],adapter_strength=[]),
                "pi-Flow Scheduler":cinema.PI_SCHEDULE,"DWD Decode":dict(samples=[]),
                "SteppeLoadUpscaler":dict(model_name=[[cinema.STEPPE]],compile=[]),
                "SteppeUpscaleLatent":dict(latent=[]),"MiniMaxH3AddGuide":dict(image=[]),
                "LTXVSeparateAVLatent":dict(av_latent=[])}
        def fetch(url,timeout):
            name=urllib.parse.unquote(url.split("/")[-1])
            data={"latent_upscale_models":[cinema.STEPPE],"diffusion_models":[cinema.BASE]}.get(name)
            if data is None:
                data={name:dict(input=dict(required=fields[name],optional=dict(h3_tiling=["auto"])))}
            return io.BytesIO(json.dumps(data).encode())
        with patch("urllib.request.urlopen",side_effect=fetch):
            caps=cinema.capabilities("http://server")
            self.assertEqual(caps,dict(pi=[],steppe=[],guides=True))
            fields["SteppeLoadUpscaler"]["model_name"]=[["wan"]]
            with self.assertRaisesRegex(ValueError,"Steppe"):
                cinema.require(cinema.capabilities("http://server"),"clean",True)

    def test_missing_before_upload(self):
        with tempfile.TemporaryDirectory() as d, patch.object(pipeline,"fetch_comfy_capabilities",return_value={}), \
                patch.object(cinema,"capabilities",return_value=dict(pi=["piFlow"],steppe=[])), \
                patch.object(pipeline,"upload_to_comfy") as upload, self.assertRaisesRegex(ValueError,"piFlow"):
            pipeline.generate_clips(Path(d),[],[], "local","16:9",False,print,print,
                                    director_options=director.Options(sampling=cinema.PI))
        upload.assert_not_called()
