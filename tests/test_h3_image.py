import io
import hashlib
import tempfile
from pathlib import Path
import json
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

import app
import h3_image as hi
import pipeline
import install_h3_image


class ImageTests(unittest.TestCase):
    aspect = "3:4 (Portrait Standard)"
    files = dict(diffusion_models=hi.MODELS[0], vae=hi.VAE, text_encoders=hi.ENCODERS[0])

    def test_installer_verifies_existing_and_never_overwrites(self):
        files={k:(4,hashlib.sha256(b"test").hexdigest()) for k in install_h3_image.FILES}
        def download(args,check):
            Path(args[args.index("--output")+1]).write_bytes(b"test")
        with tempfile.TemporaryDirectory() as folder, patch.object(install_h3_image,"FILES",files), \
                patch.object(install_h3_image.subprocess,"run",side_effect=download) as fetch:
            root=Path(folder)
            for name in files:
                (root/name).parent.mkdir()
            install_h3_image.install(root)
            install_h3_image.install(root)
            self.assertEqual(fetch.call_count,2)
            first=root/next(iter(files))
            first.write_bytes(b"fail")
            with self.assertRaisesRegex(SystemExit,"Checksum mismatch"):
                install_h3_image.install(root)
            self.assertEqual(first.read_bytes(),b"fail")

    def test_inventory_ignores_video_and_prompt_enhancer(self):
        def read(url, timeout):
            choices = {"diffusion_models":["minimax_h3_ref2va_pruned_int8_convrot.safetensors"],
                       "text_encoders":["qwen3.8_27b_minimax_h3_image_pe_w4a8_gptq.safetensors",
                                        "h3/"+hi.ENCODERS[0]],
                       "vae":[pipeline.FP16_VIDEO_VAE_NAME],
                       "system_stats":{"devices":[{"vram_total":12*1024**3}]},"TS_FreeVRAM":{},
                       "MiniMaxH3ImageConditioning":{"MiniMaxH3ImageConditioning": {"input":{}}}}
            return io.BytesIO(json.dumps(choices[url.split("/")[-1]]).encode())
        with patch("urllib.request.urlopen",side_effect=read):
            result=hi.inventory("http://local")
        self.assertFalse(result["ready"])
        self.assertEqual(result["missing"],["diffusion_models/"+hi.MODELS[0],"vae/"+hi.VAE])
        self.assertEqual(result["files"]["text_encoders"],"h3/"+hi.ENCODERS[0])

    def test_text_and_reference_endpoint(self):
        data=dict(prompt="A violin on a chair",aspect=self.aspect,options='{"engine":"image","size":4}')
        client=TestClient(app.app)
        def download(url,item,path):
            Image.new("RGB",hi.dimensions(self.aspect,4)).save(path)
        history={"outputs":{"8":{"images":[{}]}}}
        ref=io.BytesIO()
        Image.new("RGB",(160,160)).save(ref,"PNG")
        with patch.object(hi,"inventory",return_value=dict(ready=True,files=self.files)), \
             patch.object(pipeline,"upload_to_comfy",return_value="ref.png") as upload, \
             patch.object(pipeline,"queue_and_wait",return_value=history) as queue, \
             patch.object(pipeline,"download_comfy_file",side_effect=download):
            for edit in [False,True]:
                files={"reference":("abc.png",ref.getvalue(),"image/png")} if edit else None
                res=client.post("/api/images/generate",data=data,files=files)
                self.assertEqual(res.status_code,200,res.text[:120] if not res.is_success else "")
                self.assertIn("X-Image-Seed",res.headers)
                self.assertEqual(res.headers["Content-Type"],"image/png")
                wf=queue.call_args.args[1]
                self.assertEqual("images.image_1" in wf["4"]["inputs"],edit)
                self.assertEqual(upload.called,edit)
                self.assertEqual(wf["4"]["inputs"]["vae"],["3",0])
                self.assertEqual(wf["6"]["inputs"]["latent_image"],["4",1])
                self.assertEqual(wf["6"]["inputs"]["steps"],6)
                self.assertEqual(wf["6"]["inputs"]["cfg"],1)
                self.assertEqual(wf["7"]["inputs"]["vae"],["3",0])
            self.assertEqual(client.post("/api/images/generate",data={**data,"options":"{}"}).status_code,400)
            self.assertEqual(queue.call_count,2)

    def test_moss_edit_lora_only_runs_for_references(self):
        files={k:options[0] for k,options in hi.MOSS_FILES.items()}
        text=hi.moss_workflow(files,"singer",[],self.aspect,1,42,"test")
        self.assertEqual(text["6"]["inputs"]["steps"],25)
        self.assertNotIn("11",text)
        self.assertEqual(text["4"]["class_type"],"CLIPTextEncode")
        edit=hi.moss_workflow(files,"sing",["face.png","set.png"],self.aspect,1,42,"test")
        self.assertEqual(edit["6"]["inputs"]["steps"],30)
        self.assertEqual(edit["10"]["inputs"]["model"],["11",0])
        self.assertEqual(edit["11"]["inputs"]["lora_name"],files["loras"])
        for node in ("4","5"):
            self.assertEqual(edit[node]["inputs"]["images.image_0"],["21",0])
            self.assertEqual(edit[node]["inputs"]["images.image_1"],["23",0])
            self.assertEqual(edit[node]["inputs"]["vae"],["3",0])

    def test_small_gpu_releases_after_sampling_and_retries_only_oom(self):
        files={k:options[0] for k,options in hi.MOSS_FILES.items()}
        status=dict(ready=True,files=files,release=True,compact=True)
        with patch.object(hi,"inventory",return_value=status), \
                patch.object(pipeline,"queue_and_wait",side_effect=[RuntimeError("out of memory"),{}]) as queue, \
                patch.object(pipeline,"release_idle_cache",return_value=True) as release:
            with self.assertRaisesRegex(ValueError,"1 or 2 MP"):
                hi.generate("local","test",[],self.aspect,9,Path("."),"moss")
            queue.assert_not_called()
            with self.assertRaisesRegex(RuntimeError,"finished image"):
                hi.generate("local","test",[],self.aspect,1,Path("."),"moss")
            release.assert_called_once()
            self.assertEqual(queue.call_count,2)
            wf=queue.call_args.args[1]
            self.assertEqual(wf["12"]["inputs"]["model"],["10",0])
            self.assertEqual(wf["7"]["inputs"]["samples"],["12",0])
