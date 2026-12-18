import io
import json
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image, ImageChops

import app
import face_review
import h3_image
import pipeline


def png(img):
    out=io.BytesIO()
    img.save(out,format="PNG")
    return out.getvalue()


class EditTests(unittest.TestCase):
    def setUp(self):
        self.client=TestClient(app.app)
        self.image=Image.new("RGB",(240,350),(21,24,28))
        self.mask=Image.new("L",self.image.size)
        self.mask.paste(255,(90,70,160,180))

    def edit(self,mode="recolor",**opts):
        data=dict(prompt="Purple fabric",options=json.dumps(dict(engine="realism",edit_mode=mode,**opts)),
                  aspect="1:1 (Square)")
        return self.client.post("/api/images/generate",data=data,files={
            "reference":("a.png",png(self.image),"image/png"),"mask":("m.png",png(self.mask),"image/png")})

    def verify(self,response):
        self.assertEqual(response.status_code,200)
        result=Image.open(io.BytesIO(response.content))
        self.assertEqual(result.size,self.image.size)
        diff=ImageChops.difference(result,self.image)
        self.assertIsNotNone(diff.getbbox())
        diff.paste((0,0,0),mask=self.mask)
        self.assertIsNone(diff.getbbox())

    def test_recolor_only_selected_pixels_without_gpu(self):
        with patch.object(h3_image,"inventory") as check:
            response=self.edit(color="#9933aa")
            self.verify(response)
            check.assert_not_called()
            self.assertEqual(Image.open(io.BytesIO(response.content)).getpixel((110,100)),(153,51,170))

    def test_empty_full_wrong_ratio_masks_fail_before_render(self):
        with patch.object(h3_image,"generate") as generate:
            for size,value in ((self.image.size,0),(self.image.size,255),((100,100),128)):
                self.mask=Image.new("L",size,value)
                self.assertEqual(self.edit("precision").status_code,400)
            generate.assert_not_called()

    def test_transparency_survives_recolor(self):
        self.image=self.image.convert("RGBA")
        self.image.putalpha(122)
        response=self.edit()
        self.assertEqual(response.status_code,200)
        result=Image.open(io.BytesIO(response.content))
        self.assertEqual(result.getchannel("A").getextrema(),(122,122))
        self.assertEqual(result.getpixel((10,10)),(21,24,28,122))

    def test_model_selection_never_falls_back_to_int8(self):
        models={name:[names[0]] for name,names in h3_image.MOSS_FILES.items()}
        def read(url,timeout):
            key=url.split("/")[-1]
            value=models.get(key,{key:{"input":{}}})
            return io.BytesIO(json.dumps(value).encode())
        with patch("urllib.request.urlopen",side_effect=read):
            self.assertFalse(h3_image.inventory("local","realism")["ready"])
            models["diffusion_models"].append(h3_image.REALISM)
            self.assertEqual(h3_image.inventory("local","realism")["files"]["diffusion_models"],h3_image.REALISM)
            self.assertNotEqual(h3_image.inventory("local","moss")["files"]["diffusion_models"],h3_image.REALISM)

    def test_strict_blocks_failed_checks(self):
        for reason in ("manual","unavailable","drift"):
            with patch.object(face_review,"check",return_value=reason):
                response=self.edit(strict=True)
                self.assertEqual(response.status_code,409)
                self.assertIn("Strict identity",response.json()["detail"])

    def test_masked_graph_uses_encoded_pixels_mask_and_original_dimensions(self):
        files={k:v[0] for k,v in h3_image.MOSS_FILES.items()}
        files["diffusion_models"]=h3_image.REALISM
        def download(url,item,dest):
            args=queue.call_args.args[1]["21"]["inputs"]
            self.assertLess(abs(args["width"]/args["height"]-240/350),.02)
            Image.new("RGB",(args["width"],args["height"]),"purple").save(dest)
        def crop(source,dest):
            self.image.save(dest)
            return True
        with patch.object(face_review,"crop",side_effect=crop), \
             patch.object(h3_image,"inventory",return_value=dict(ready=True,files=files)), \
             patch.object(pipeline,"upload_to_comfy",side_effect=lambda u,p,n:n), \
             patch.object(pipeline,"queue_and_wait",return_value={"outputs":{"8":{"images":[{}]}}}) as queue, \
             patch.object(pipeline,"download_comfy_file",side_effect=download):
            response=self.edit("precision",face_crop=True,framing="Medium shot",lighting="Sunlight")
            self.verify(response)
            self.assertEqual(response.headers["X-Face-Crop"],"yes")
            wf=queue.call_args.args[1]
            self.assertEqual(wf["1"]["inputs"]["unet_name"],h3_image.REALISM)
            self.assertEqual(wf["9"]["class_type"],"SetLatentNoiseMask")
            self.assertEqual(wf["15"]["class_type"],"VAEEncode")
            self.assertEqual(wf["6"]["inputs"]["denoise"],.55)
            self.assertIn("images.image_1",wf["4"]["inputs"])
            self.assertNotIn("Medium shot",wf["4"]["inputs"]["prompt"])
            self.assertNotIn("Sunlight",wf["4"]["inputs"]["prompt"])
