"""Public release defaults and boundaries. All requests use local in-memory test clients."""
import os
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

import app
import pipeline
from studio_paths import DATA


class ReleaseTests(unittest.TestCase):
    def test_default_graph_has_no_loras(self):
        w = json.loads(pipeline.FAST_WORKFLOW_PATH.read_text(encoding="utf8"))
        self.assertNotIn("121", w)
        self.assertEqual(w["122"]["inputs"]["on_true"], ["6",0])
        self.assertFalse(any(k.startswith("lora_") for k in w["127"]["inputs"]))
        self.assertEqual(app.DEFAULT_CONFIG["custom_loras"], [])
        self.assertFalse(app.DEFAULT_CONFIG["keep_workflow_loras"])
        self.assertFalse(DATA.is_relative_to(app.APP_DIR))

    def test_origin_and_settings(self):
        client = TestClient(app.app)
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "CONFIG_PATH", Path(tmp)/"config.json"):
            self.assertEqual(client.get("/",headers={"host":"outside.invalid"}).status_code,403)
            for headers in ({"origin":"https://outside.invalid"},{"sec-fetch-site":"same-site"}):
                self.assertEqual(client.post("/api/settings",json={},headers=headers).status_code,403)
            self.assertFalse(app.CONFIG_PATH.exists())
            result=client.post("/api/settings",json={"llm_api_key":"test-marker"})
            self.assertEqual(result.status_code,200)
            self.assertNotIn("test-marker",app.CONFIG_PATH.read_text())
            self.assertNotIn("test-marker",result.text)
            self.assertNotIn("llm_api_key",client.get("/api/settings").json())
            self.assertEqual(result.headers["cache-control"],"no-store")

    def test_api_key_bound_to_trusted_endpoint(self):
        with patch.object(pipeline, "_LLM_SECRET", "test-marker"), patch.dict(os.environ,STUDIO_LLM_URL="https://trusted.invalid/v1"):
            req=pipeline._llm_request("https://trusted.invalid/v1/models")
            self.assertEqual(req.get_header("Authorization"),"Bearer test-marker")
            self.assertNotIn("Authorization",req.headers)
            self.assertFalse(pipeline._llm_request("https://other.invalid/v1/models").has_header("Authorization"))

    def test_service_urls_reject_credentials_before_storage(self):
        client = TestClient(app.app)
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "CONFIG_PATH", Path(tmp)/"config.json"):
            for value in ["file:///tmp", "https://" + "user:pass" + "@example.invalid", "https://example.invalid/?key=secret", "http://[", 123]:
                self.assertEqual(client.post("/api/settings",json={"comfy_url":value}).status_code,400)
            self.assertFalse(app.CONFIG_PATH.exists())

    def test_only_media_in_job_directory(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(app,"JOBS_DIR",Path(tmp)):
            folder=Path(tmp)/"demo"
            folder.mkdir()
            (folder/"job.json").write_text("{}")
            (folder/"clip.mp4").touch()
            for name in ["..",".","../other","x/y"]:
                with self.assertRaises(HTTPException):
                    app._job_file(name)
            with self.assertRaises(HTTPException):
                app.serve_job_file("demo","job.json")
            self.assertEqual(app.serve_job_file("demo","clip.mp4").status_code,200)
