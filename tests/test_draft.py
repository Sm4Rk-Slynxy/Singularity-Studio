"""Offline checks for matching production and storyboard timing."""
import json
from pathlib import Path
import queue
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import app
import pipeline


class DraftTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app.app)
        media = app.STATIC_DIR / "horizon"
        cls.track = ("audio", ("Horizon.mp3", (media / "Horizon.mp3").read_bytes(), "audio/mpeg"))
        cls.pictures = [("images", (p.name, p.read_bytes(), "image/jpeg"))
                        for p in sorted(media.glob("*.jpg"))]

    def preview(self, scenes=4, files=(), **fields):
        return self.client.post("/api/storyboard/preview", files=[self.track, *files],
                                data=dict(scenes=scenes, **fields))

    def test_matches_production_and_preserves_project_name(self):
        preview = self.preview().json()
        self.assertGreater(len(preview["peaks"]), 1000)
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "JOBS_DIR", Path(tmp)), \
                patch.object(app, "_job_queue", queue.Queue()):
            response = self.client.post("/api/jobs", files=[self.track, *self.pictures],
                                        data={"project_title":"Demo cut", "plan_only":"true"})
            self.assertEqual(response.status_code, 200, response.text[:200])
            job = response.json()
            self.assertEqual(job["title"], "Demo cut")
            self.assertEqual(app._job_queue.get_nowait(), (job["job_id"], "plan_only"))
            self.assertEqual([c["start_sec"] for c in job["timeline"]],
                             [c["start"] for c in preview["clips"]])
            self.assertEqual([c["image_index"] for c in job["timeline"]],
                             [c["image"] for c in preview["clips"]])

    def test_shorter_cycle_and_reference_only(self):
        cycle = self.preview(scenes=2, clip_seconds=6, image_mode="every_clip").json()["clips"]
        self.assertGreater(len(cycle), 4)
        self.assertEqual([c["image"] for c in cycle], [i % 2 for i in range(len(cycle))])
        refs = self.preview(scenes=0).json()["clips"]
        self.assertTrue(all(c["chained"] and not c["image"] for c in refs[1:]))

    def test_rejects_incomplete_and_broken_media(self):
        self.assertEqual(self.preview(files=self.pictures[:1]).status_code, 400)
        self.assertEqual(self.preview(1, [("images", ("bad.png", b"broken"))]).status_code, 400)
        response = self.client.post("/api/storyboard/preview", files={"audio": ("bad.mp3", b"broken")})
        self.assertEqual(response.status_code, 400)

    def test_exported_portrait_mp4(self):
        response = self.preview(files=self.pictures, aspect_ratio="9:16 (Portrait Widescreen)")
        self.assertEqual(response.headers["content-type"], "video/mp4")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "preview.mp4"
            out.write_bytes(response.content)
            probe = subprocess.check_output([pipeline.FFPROBE_BIN, "-v", "error", "-of", "json",
                                             "-show_streams", str(out)])
        video, audio = json.loads(probe)["streams"]
        self.assertEqual((video["width"],video["height"]), (720,1280))
        self.assertEqual((video["codec_name"],audio["codec_name"]), ("h264","aac"))
        self.assertEqual(video["r_frame_rate"], "24/1")
        self.assertAlmostEqual(float(video["duration"]), 48, places=1)
        self.assertAlmostEqual(float(audio["duration"]), 48, places=1)
