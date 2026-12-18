"""Regression checks for Windows job file sharing and storyboard recovery."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import queue
import tempfile
import threading
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import app


class JobStorageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for key, value in (("JOBS_DIR", self.root), ("_job_queue", queue.Queue())):
            override = patch.object(app, key, value)
            override.start()
            self.addCleanup(override.stop)
        (self.root/"demo").mkdir()
        self.path = self.root/"demo"/"job.json"
        app._save_job(dict(job_id="demo", title="demo", status="failed", current_clip=0,
                           total_clips=25, settings={}, timeline=[{"idx":1}], logs=[]))

    def test_transient_denial_retries_same_file(self):
        original = os.replace
        calls = []
        def replace(src, dst):
            calls.append(src)
            if len(calls) <= 2:
                raise PermissionError("in use")
            original(src, dst)
        with patch.object(app.os, "replace", side_effect=replace):
            app._update_job("demo", current_clip=1)
        self.assertEqual(len(calls), 3)
        self.assertEqual(len(set(calls)), 1)
        self.assertEqual(app.get_job("demo")["current_clip"], 1)

    def test_permanent_failure_keeps_old_file(self):
        original = self.path.read_bytes()
        with patch.object(app.os, "replace", side_effect=PermissionError("locked")), \
                patch.object(app.time, "sleep"), self.assertRaises(PermissionError):
            app._update_job("demo", current_clip=2)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    @unittest.skipUnless(os.name == "nt", "Windows sharing rules")
    def test_actual_open_reader(self):
        attempts = []
        original = os.replace
        def replace(src, dst):
            try:
                original(src, dst)
            except PermissionError as exc:
                attempts.append(exc.winerror)
                reader.close()
                raise
        with self.path.open("rb") as reader, patch.object(app.os, "replace", side_effect=replace):
            app._update_job("demo", phase="analyzing")
        self.assertIn(attempts[0], (5,32,33))
        self.assertEqual(app.get_job("demo")["phase"], "analyzing")

    def test_concurrent_reads_and_updates(self):
        start = threading.Barrier(4)
        def query(index):
            start.wait()
            for i in range(50):
                if index == 0:
                    app._update_job("demo", current_clip=i)
                elif index == 1:
                    app._update_job("demo", progress=i)
                elif index == 2:
                    self.assertEqual(app.get_job("demo")["job_id"], "demo")
                else:
                    self.assertEqual([j["job_id"] for j in app.list_jobs()], ["demo"])
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(query, range(4)))
        saved = app._load_job("demo")
        self.assertEqual((saved["progress"],saved["current_clip"]), (49,49))

    def test_resume_planning_survives_restart(self):
        client = TestClient(app.app)
        url = "/api/jobs/demo"
        r = client.post(url+"/resume?plan_only=true")
        self.assertTrue(r.json()["plan_only"])
        self.assertEqual(app._job_queue.get_nowait(), ("demo","plan_only"))
        app._mark_stale_jobs_on_boot()
        self.assertEqual(client.post(url+"/start-render").status_code,409)
        self.assertTrue(client.post(url+"/resume").json()["plan_only"])
        self.assertEqual(app._job_queue.get_nowait(), ("demo","plan_only"))
        app._update_job("demo", status="awaiting_approval")
        self.assertEqual(client.post(url+"/resume").status_code,409)
        self.assertEqual(client.post(url+"/clips/1/reroll", json={}).status_code,409)
        self.assertTrue(app._job_queue.empty())
        self.assertEqual(client.post(url+"/start-render").status_code,200)
        self.assertEqual(app._job_queue.get_nowait(), ("demo","full"))
        self.assertFalse(app._load_job("demo")["plan_only"])
