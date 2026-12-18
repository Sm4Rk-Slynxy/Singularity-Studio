import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app
import director
import pipeline
import render_guard as guard

import subprocess


class CleanRenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Produce known clean and visibly gridded clips without including anyone's renders.
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.samples = Path(temp.name)
        for name, frames in [("Native",124),("Clean",120),("Quality",120)]:
            source = "color=c=0x143050:s=320x192:r=24"
            if name == "Quality":
                source += ",drawgrid=w=16:h=16:t=1:color=white"
            subprocess.run([pipeline.FFMPEG_BIN, "-v","error","-f","lavfi","-i", source,
                            "-frames:v",str(frames),"-c:v","libx264","-crf","10",
                            str(cls.samples/(name+".mp4"))],check=True)
        for name in ("Turbo","Balanced"):
            shutil.copyfile(cls.samples/"Quality.mp4",cls.samples/(name+".mp4"))
        shutil.copyfile(cls.samples/"Clean.mp4",cls.samples/"Turbo-FP16.mp4")

    def test_grid_detection_on_generated_clips(self):
        for name in ("Quality", "Turbo", "Balanced", "Clean", "Native", "Turbo-FP16"):
            path = self.samples / (name + ".mp4")
            with self.subTest(name=name):
                def scan():
                    return guard.inspect_clip(path, pipeline.FFMPEG_BIN, pipeline.ffprobe_info(path))
                if name in ("Clean", "Native", "Turbo-FP16"):
                    self.assertEqual(scan(), 124 if name == "Native" else 120)
                else:
                    self.assertRaises(guard.GridArtifact, scan)

    def test_old_profile_cannot_override_clean(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "CONFIG_PATH", Path(tmp)/"settings.json"):
            old = dict(vae_mode="tiled_fp16", steps=6, speed_preset="fast_6step",
                       attention_accel="sol_bf16", megapixels=0.48, diffusion_cache="easycache")
            app.CONFIG_PATH.write_text(json.dumps(old))
            for config in [app._load_config(), app._save_config(old), json.loads(app.CONFIG_PATH.read_text())]:
                self.assertEqual({k:config[k] for k in guard.CLEAN}, guard.CLEAN)

    def simulate(self, folder, samples, turbo=False):
        scene = ROOT / "static" / "horizon" / "01.jpg"
        inputs = iter(samples)
        seeds = []
        def submit(url, wf, *args, **kwargs):
            four = turbo and not seeds
            guard.check_graph(wf, pipeline.FP16_VIDEO_VAE_NAME, "ref2v_4step" if four else "clean")
            for branch in ("124", "125"):
                self.assertEqual(wf[branch]["inputs"]["value"], 4 if four else 8)
            if four:
                self.assertEqual(wf["104"]["inputs"]["ref_images.ref_image_0"],["210",0])
                self.assertEqual(wf["241"]["inputs"]["lora_name"], guard.REF2V_LORA)
                self.assertEqual(wf["127"]["inputs"]["lora_1"]["lora"],"creative.safetensors")
                self.assertNotIn("lora_2",wf["127"]["inputs"])
                self.assertEqual(wf["6"]["inputs"]["unet_name"], pipeline.DEFAULT_H3_MODEL)
                with self.assertRaises(RuntimeError):
                    guard.check_graph(wf, pipeline.FP16_VIDEO_VAE_NAME)
                wf["241"]["inputs"]["strength_model"]=2
                with self.assertRaises(RuntimeError):
                    guard.check_graph(wf, pipeline.FP16_VIDEO_VAE_NAME,"ref2v_4step")
                wf["241"]["inputs"]["strength_model"]=1
            else:
                self.assertNotIn("241",wf)
            seeds.append(wf["15"]["inputs"]["noise_seed"])
            return {"outputs":{"133":{"videos":[{"filename":next(inputs)}]},
                               "132":{"images":[{"filename":"still"}]}}}
        def download(url, entry, dest):
            name = entry["filename"]
            shutil.copyfile(scene if name == "still" else self.samples / (name + ".mp4"), dest)
        with (patch.object(pipeline, "fetch_comfy_capabilities", return_value={"ok":True,"turbo_loras":{"ref2v_4step":guard.REF2V_LORA}}),
              patch.object(pipeline, "upload_to_comfy", return_value="start.jpg"),
              patch.object(pipeline, "download_comfy_file", side_effect=download),
              patch.object(pipeline, "queue_and_wait", side_effect=submit),
              patch.object(pipeline, "release_idle_cache")):
            pipeline.generate_clips(
                folder, [scene], [dict(idx=1, frames=124, prompt="volcanic shore", image_index=0,
                                        start_source="image")], "local", "16:9 (Widescreen)", False,
                lambda line:None, lambda idx,info: self.assertEqual(info["clean_check"],guard.VERSION),
                director_options=director.Options(sampling="ref2v_4step" if turbo else "clean"),
                custom_loras=[dict(on=True,lora=name,strength=1) for name in
                              ("creative.safetensors",guard.REF2V_LORA,guard.REF2V_LORA,"old_8step.safetensors")] if turbo else [],
                unet_model="model_8stepTurbo.safetensors")
        return seeds

    def test_ref2v_grid_falls_back_to_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(len(set(self.simulate(Path(tmp), ["Turbo","Clean"], turbo=True))),2)

    def test_missing_ref2v_adapter_stops_before_upload(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
                pipeline, "fetch_comfy_capabilities", return_value={"ok":True}), patch.object(
                pipeline, "upload_to_comfy") as upload, self.assertRaisesRegex(RuntimeError,"Ref2V"):
            pipeline.generate_clips(Path(tmp),[Path("scene.jpg")],[], "local","16:9",False,
                lambda line:None,lambda idx,info:None,director_options=director.Options(sampling="ref2v_4step"))
        upload.assert_not_called()

    def test_reject_then_retry_and_verify_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            clip = folder / "clips/clip_01_24fps.mp4"
            clip.parent.mkdir()
            shutil.copyfile(self.samples/"Quality.mp4",clip)
            last = clip.parent / "clip_01_lastframe.png"
            shutil.copyfile(ROOT/"static/horizon/01.jpg",last)
            self.assertFalse(guard.verified(clip))
            seeds = self.simulate(folder, ["Quality","Clean"])
            self.assertEqual(len(set(seeds)),2)
            self.assertTrue(guard.verified(clip,last))
            self.assertEqual(self.simulate(folder, []), [])
            last.write_bytes(b"modified")
            self.assertFalse(guard.verified(clip,last))

    def test_tara_error_retries_same_audio_and_seed(self):
        scene = ROOT / "static" / "horizon" / "01.jpg"
        submissions = []
        def submit(url, wf, *args, **kwargs):
            submissions.append(wf)
            if len(submissions) == 1:
                raise RuntimeError("ComfyUI error: BFSMiniMaxH3ReferenceBinding")
            return {"outputs":{"133":{"videos":[{"filename":"clip"}]},
                               "132":{"images":[{"filename":"still"}]}}}
        def download(url, entry, dest):
            shutil.copyfile(scene if entry["filename"] == "still" else self.samples/"Clean.mp4", dest)
        caps = {"ok":True, "nodes":{pipeline.TARA_NODE:True,pipeline.BINDING_NODE:True}}
        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(pipeline, "fetch_comfy_capabilities", return_value=caps),
              patch.object(pipeline, "upload_to_comfy", side_effect=lambda url,path,name:name),
              patch.object(pipeline, "download_comfy_file", side_effect=download),
              patch.object(pipeline, "queue_and_wait", side_effect=submit),
              patch.object(pipeline, "release_idle_cache")):
            mode=pipeline.generate_clips(
                Path(tmp), [], [dict(idx=1, frames=124, prompt="volcanic shore", image_index=0,
                                      start_source="ref_only")], "local", "16:9 (Widescreen)", False,
                lambda line:None, lambda idx,info:None, character_ref_paths=[scene],
                motion_ref_path=self.samples/"Native.mp4", ref_binding_strength=1.25)
        first, retry = submissions
        self.assertEqual(mode, "native_lock")
        self.assertIn("225",first)
        self.assertNotIn("225",retry)
        self.assertNotIn("224",retry)
        for key in ("104","15","200","210","230"):
            self.assertEqual(first[key],retry[key])

    def test_persistent_grid_stops_before_assembly(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with self.assertRaisesRegex(RuntimeError, "rejected"):
                self.simulate(folder, ["Turbo","Quality"])
            self.assertEqual(list((folder/"clips").glob("*.mp4")), [])
            self.assertFalse((folder/"clips/clip_01_lastframe.png").exists())
