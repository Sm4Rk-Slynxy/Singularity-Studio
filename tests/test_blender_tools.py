import subprocess
import base64
import io
import json
import os
import queue
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image
from fastapi.testclient import TestClient

APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

import app as web_app  # noqa: E402
import blender_tools  # noqa: E402
import pipeline  # noqa: E402
import render_guard as guard


class BlenderToolsTests(unittest.TestCase):
    @unittest.skipUnless(os.getenv("STUDIO_TEST_BLENDER") == "1", "Optional Blender integration")
    def test_natural_finish_preview_and_reapply(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(web_app,"JOBS_DIR",Path(tmp)), \
                mock.patch.object(web_app,"_job_queue",queue.Queue()):
            job_dir=Path(tmp)/"demo"
            job_dir.mkdir()
            master=job_dir/"assembled_24fps.mp4"
            # Dark first half and mid-gray second half catch a preview stuck on frame one.
            subprocess.run([pipeline.FFMPEG_BIN,"-v","error","-f","lavfi","-i",
                "nullsrc=s=256x160:r=24:d=1,geq=lum='if(lt(N,12),16,126)':cb=128:cr=128",
                "-c:v","libx264","-pix_fmt","yuv420p",str(master)],check=True)
            guard.certify(master)
            job=dict(job_id="demo",status="completed",drops=[.5],settings={})
            web_app._save_job(job)
            original=web_app._load_job("demo")
            client=TestClient(web_app.app)
            url="/api/jobs/demo/blender-"
            data=dict(blender_finish_preset="natural_realism",seconds=.50,blender_beat_reactive=True)
            response=client.post(url+"preview",data=data)
            self.assertEqual(response.status_code,200,response.text[:100])
            d=response.json()
            self.assertEqual(d["frame"],13)
            for key in ("before","after"):
                with Image.open(io.BytesIO(base64.b64decode(d[key]))) as image:
                    self.assertEqual(image.size,(256,160))
                    rgb=image.getpixel((128,80))
                    self.assertLess(max(rgb)-min(rgb),4)
                    self.assertTrue(120<rgb[0]<136,rgb)
            self.assertEqual(web_app._load_job("demo"),original)
            self.assertTrue(web_app._job_queue.empty())
            self.assertEqual(client.post(url+"preview",data=dict(data,blender_finish_preset="bad")).status_code,400)
            self.assertEqual(client.post(url+"finish",data=data).status_code,200)
            self.assertEqual(web_app._job_queue.get_nowait(),("demo","blender_finish_only"))
            self.assertFalse(web_app._load_job("demo")["settings"]["blender_beat_reactive"])
            self.assertEqual(client.post(url+"preview",data=data).status_code,409)

    def test_natural_video_presets_keep_black_and_suppress_pulses(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            video,audio=root/"test.mp4",root/"test.wav"
            for source,path in (("nullsrc=s=256x160:r=24:d=0.5,geq=lum='16+219*X/W':cb=128:cr=128",video),
                                ("sine=duration=0.5",audio)):
                subprocess.run([pipeline.FFMPEG_BIN,"-v","error","-f","lavfi","-i",source,str(path)],check=True)
            levels={}
            for preset in ("natural_realism","soft_portrait","daylight_documentary","night_detail"):
                path,probe=blender_tools.run_blender_finish(root,video,audio,preset,[.25],True)
                self.assertEqual(int(probe["streams"][0]["nb_frames"]),12)
                cfg=json.loads((root/"blender"/"finish_cfg.json").read_text())
                self.assertFalse(cfg["beat_reactive"])
                self.assertEqual(cfg["drop_frames"],[])
                samples=subprocess.check_output([pipeline.FFMPEG_BIN,"-v","error","-i",str(path),
                    "-frames:v","1","-pix_fmt","rgb24","-f","rawvideo","-"])
                self.assertLess(max(samples[:3]),10)
                levels[preset]=samples[3*128:3*129]
            self.assertGreater(levels["night_detail"][0],levels["natural_realism"][0]+4)
            self.assertGreater(levels["soft_portrait"][0],levels["soft_portrait"][2])
            self.assertLess(levels["daylight_documentary"][0],levels["natural_realism"][0])

    @unittest.skipUnless(os.getenv("STUDIO_TEST_BLENDER") == "1", "Optional Blender integration")
    def test_blender_executable_detected(self):
        exe = blender_tools.find_blender_exe()
        self.assertIsNotNone(exe, "Expected Blender to be installed on this PC")
        status = blender_tools.get_blender_status()
        self.assertTrue(status["available"])
        self.assertIn("Blender", status["version"])
        self.assertIn("cinematic_agx", status["finish_presets"])
        self.assertIn("neon_stage", status["stage_presets"])

    def test_blender_routes_and_config_roundtrip(self):
        paths = {r.path for r in web_app.app.routes}
        self.assertIn("/api/blender/status", paths)
        self.assertIn("/api/blender/stage", paths)
        self.assertIn("/api/blender/stages/{session_id}/{filename}", paths)
        self.assertIn("/api/jobs/{job_id}/blender-finish", paths)

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            with mock.patch.object(web_app, "CONFIG_PATH", cfg_path):
                res = web_app.save_settings(
                    {
                        "blender_finish_preset": "neon_music_video",
                        "blender_beat_reactive": False,
                    }
                )
                self.assertTrue(res["ok"])
                loaded = web_app.get_settings()
                self.assertEqual(loaded["blender_finish_preset"], "neon_music_video")
                self.assertFalse(loaded["blender_beat_reactive"])

    @unittest.skipUnless(os.getenv("STUDIO_TEST_BLENDER") == "1", "Optional Blender integration")
    def test_blender_stage_anchor_real_render_smoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "stage_test"
            res = blender_tools.render_blender_stage_anchors(
                out_dir=out_dir,
                preset="neon_stage",
                aspect_ratio="1:1 (Square)",
                num_angles=2,
                accent_color="#00d4ff",
                stage_mode="empty_stage",
                resolution_override=(256, 256),
                samples=8,
            )
            self.assertEqual(res["width"], 256)
            self.assertEqual(res["height"], 256)
            self.assertEqual(len(res["images"]), 2)
            self.assertTrue((out_dir / res["blend_file"]).exists())
            for item in res["images"]:
                img_path = out_dir / item["filename"]
                self.assertTrue(img_path.exists())
                with Image.open(img_path) as im:
                    self.assertEqual(im.size, (256, 256))

    @unittest.skipUnless(os.getenv("STUDIO_TEST_BLENDER") == "1", "Optional Blender integration")
    def test_blender_finish_real_render_smoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp) / "job_smoke"
            job_dir.mkdir(parents=True, exist_ok=True)
            in_vid = job_dir / "assembled_24fps.mp4"
            audio_wav = job_dir / "song.wav"

            # Synthesize a tiny 0.5s 24fps H264 video + 0.5s sine wave audio
            subprocess.run(
                [
                    pipeline.FFMPEG_BIN,
                    "-y",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=size=256x256:rate=24:duration=0.5",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    str(in_vid),
                ],
                check=True,
            )
            subprocess.run(
                [
                    pipeline.FFMPEG_BIN,
                    "-y",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:duration=0.5",
                    str(audio_wav),
                ],
                check=True,
            )

            logs: list[str] = []
            final_mp4, probe = blender_tools.run_blender_finish(
                job_dir=job_dir,
                input_video=in_vid,
                audio_path=audio_wav,
                preset="cinematic_agx",
                drops=[0.25],
                beat_reactive=True,
                log_fn=logs.append,
            )
            self.assertTrue(final_mp4.exists())
            self.assertEqual(final_mp4.name, "final_blender.mp4")
            streams = probe.get("streams", [])
            v_streams = [s for s in streams if s.get("codec_type") == "video"]
            a_streams = [s for s in streams if s.get("codec_type") == "audio"]
            self.assertEqual(len(v_streams), 1)
            self.assertEqual(len(a_streams), 1)
            self.assertEqual(v_streams[0]["width"], 256)
            self.assertEqual(v_streams[0]["height"], 256)
            self.assertEqual(int(v_streams[0]["nb_frames"]), 12)
            self.assertAlmostEqual(float(a_streams[0]["duration"]), .5, places=2)

    def test_blender_and_daz_libraries_and_routes(self):
        paths = {r.path for r in web_app.app.routes}
        for route in (
            "/api/blender/library/characters",
            "/api/blender/library/preview/{asset_id}",
            "/api/blender/library/poses",
            "/api/daz/library",
            "/api/daz/preview/{product_id}",
            "/api/daz/stage",
            "/api/blender/character-sheet",
            "/api/blender/previs",
            "/api/blender/previs/{session_id}/{filename}",
            "/api/comfy/patches",
            "/api/comfy/photorealize",
            "/api/jobs/{job_id}/start-render",
            "/api/jobs/{job_id}/timeline",
            "/api/jobs/{job_id}/clips/{clip_idx}/reroll",
        ):
            self.assertIn(route, paths)

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(blender_tools, "BLENDER_LIBRARY_DIR", Path(tmp)), mock.patch.object(blender_tools, "DAZ_LIBRARY_DIR", Path(tmp)):
            self.assertFalse(blender_tools.list_blender_characters()["characters"])
            self.assertFalse(blender_tools.search_daz_library(query="",limit=10)["products"])

    @unittest.skipUnless(os.getenv("STUDIO_TEST_BLENDER") == "1", "Optional Blender integration")
    def test_blender_previs_real_render_smoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "previs_smoke"
            res = blender_tools.render_blender_previs_clip(
                out_dir=out_dir,
                preset="neon_stage",
                camera_move="orbit_arc",
                aspect_ratio="1:1 (Square)",
                duration_sec=0.5,
                export_passes=True,
                resolution_override=(256, 256),
                samples=4,
            )
            self.assertTrue((out_dir / res["first_frame_file"]).exists())
            self.assertTrue((out_dir / res["blend_file"]).exists())
            vid_p = out_dir / res["video_file"]
            self.assertTrue(vid_p.exists())
            self.assertIsNotNone(pipeline.ffprobe_info(vid_p))
            self.assertTrue(res.get("depth_video_file"))
            self.assertTrue(res.get("normal_video_file"))
            depth_p = out_dir / res["depth_video_file"]
            norm_p = out_dir / res["normal_video_file"]
            self.assertTrue(depth_p.exists())
            self.assertTrue(norm_p.exists())
            self.assertIsNotNone(pipeline.ffprobe_info(depth_p))
            self.assertIsNotNone(pipeline.ffprobe_info(norm_p))

    @unittest.skipUnless(os.getenv("STUDIO_TEST_BLENDER") == "1", "Optional Blender integration")
    def test_blender_character_turnaround_real_render_smoke(self):
        chars = blender_tools.list_blender_characters()
        ready = [c for c in chars.get("characters", []) if c["texture_status"] in ("packed", "local_ok")]
        if not ready:
            self.skipTest("No packed/local_ok characters present in current inventory checkpoint")
        char_id = ready[0]["id"]
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "char_sheet_smoke"
            res = blender_tools.render_character_turnaround_sheet(
                out_dir=out_dir,
                character_id=char_id,
                collections=None,
                view_size=(192, 256),
                samples=4,
            )
            sheet_p = out_dir / res["sheet_file"]
            self.assertTrue(sheet_p.exists())
            self.assertTrue((out_dir / res["blend_file"]).exists())
            self.assertEqual(len(res["views"]), 4)
            with Image.open(sheet_p) as im:
                self.assertEqual(im.size, (192 * 2 + 8, 256 * 2 + 8))


if __name__ == "__main__":
    unittest.main()
