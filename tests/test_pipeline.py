import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from PIL import Image

APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

import pipeline  # noqa: E402
import app as web_app  # noqa: E402
import render_guard as guard  # noqa: E402


class PipelineTests(unittest.TestCase):
    def test_snap_h3_frames_grid(self):
        for sec in (4.5, 6.0, 8.7, 12.0, 14.0):
            f = pipeline.snap_h3_frames(sec)
            self.assertGreaterEqual(f, 5)
            self.assertLessEqual(f, pipeline.MAX_H3_FRAMES)
            self.assertEqual((f - 5) % 17, 0)

    def test_detect_aspect_ratio(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            sq = t / "sq.png"
            pt = t / "pt.png"
            ls = t / "ls.png"
            Image.new("RGB", (1024, 1024)).save(sq)
            Image.new("RGB", (720, 1280)).save(pt)
            Image.new("RGB", (1280, 720)).save(ls)
            self.assertEqual(pipeline.detect_aspect_ratio(sq), "1:1 (Square)")
            self.assertEqual(pipeline.detect_aspect_ratio(pt), "9:16 (Portrait Widescreen)")
            self.assertEqual(pipeline.detect_aspect_ratio(ls), "16:9 (Widescreen)")

    def test_plan_timeline_multi_image_and_drops(self):
        audio_info = {
            "duration": 62.0,
            "rms_1s": [0.2] * 24 + [0.9] * 16 + [0.3] * 10 + [0.95] * 12,
            "drops": [24.0, 50.0],
            "waveform": [0.5] * 80,
        }
        tl = pipeline.plan_timeline(
            audio_info=audio_info,
            num_images=3,
            clip_seconds=12.0,
            image_mode="sections",
            vibe_prompt="neon cyberpunk rain",
            lyrics_notes="Line one\nLine two",
        )
        self.assertGreaterEqual(len(tl), 5)
        total_dur = sum(c["frames"] / pipeline.FPS for c in tl)
        self.assertGreaterEqual(total_dur, 62.0 - 0.05)
        used_imgs = {c["image_index"] for c in tl}
        self.assertEqual(used_imgs, {0, 1, 2})
        self.assertEqual(tl[0]["start_source"], "image")
        self.assertIn("neon cyberpunk rain", tl[0]["prompt"])

    def test_fast_workflow_excludes_rife_and_wires_native_lock(self):
        tpl = json.loads(pipeline.FAST_WORKFLOW_PATH.read_text(encoding="utf-8"))
        for removed in ("134", "135", "136"):
            self.assertNotIn(removed, tpl)
        self.assertIn("132", tpl)
        self.assertIn("133", tpl)

        spec = {
            "idx": 1,
            "frames": 294,
            "prompt": "test prompt",
        }
        wf = pipeline.build_fast_h3_workflow(
            template=tpl,
            spec=spec,
            start_image_comfy_name="ref.png",
            audio_comfy_name="slice.wav",
            audio_mode="native_lock",
            aspect_ratio="1:1 (Square)",
            megapixels=0.44,
            steps=6,
            job_id="job123",
        )
        self.assertNotIn("23", wf)
        self.assertEqual(wf["200"]["class_type"], "LoadAudio")
        self.assertEqual(wf["201"]["class_type"], "MiniMaxH3NativeAudioLock")
        self.assertEqual(wf["14"]["inputs"]["latent_image"], ["201", 1])
        self.assertEqual(wf["91"]["inputs"]["audio"], ["201", 2])

    def test_relayvsr_workflow_structure(self):
        wf = pipeline.build_relayvsr_workflow("vid.mp4", "job123")
        self.assertEqual(wf["1"]["class_type"], "LoadVideo")
        self.assertEqual(wf["2"]["class_type"], "RelayVSRModelLoader")
        self.assertEqual(wf["2"]["inputs"]["bundle"], "RelayVSR_X2")
        self.assertEqual(wf["3"]["class_type"], "RelayVSRUpscaleStreaming")
        self.assertEqual(wf["3"]["inputs"]["sr_ratio"], 2)

    def test_fastapi_routes_registered(self):
        paths = {r.path for r in web_app.app.routes}
        self.assertIn("/", paths)
        self.assertIn("/api/comfy/status", paths)
        self.assertIn("/api/comfy/loras", paths)
        self.assertIn("/api/comfy/models", paths)
        self.assertIn("/api/llm/models", paths)
        self.assertIn("/api/settings", paths)
        self.assertIn("/api/jobs", paths)
        self.assertIn("/api/jobs/{job_id}/upscale", paths)

    def test_custom_loras_and_unet_injected(self):
        tpl = json.loads(pipeline.FAST_WORKFLOW_PATH.read_text(encoding="utf-8"))
        wf = pipeline.build_fast_h3_workflow(
            template=tpl,
            spec={"idx": 1, "frames": 294, "prompt": "test"},
            start_image_comfy_name="ref.png",
            audio_comfy_name="slice.wav",
            audio_mode="native_lock",
            aspect_ratio="1:1 (Square)",
            megapixels=0.44,
            steps=6,
            job_id="job123",
            custom_loras=[
                {"on": True, "lora": "Custom_Lora_A.safetensors", "strength": 0.85},
                {"on": False, "lora": "Custom_Lora_B.safetensors", "strength": 1.2},
            ],
            unet_model="custom_h3.safetensors",
        )
        self.assertEqual(wf["6"]["inputs"]["unet_name"], "custom_h3.safetensors")
        p127 = wf["127"]["inputs"]
        self.assertEqual(p127["model"], ["122", 0])
        self.assertEqual(p127["lora_1"], {"on": True, "lora": "Custom_Lora_A.safetensors", "strength": 0.85})
        self.assertEqual(p127["lora_2"], {"on": False, "lora": "Custom_Lora_B.safetensors", "strength": 1.2})
        self.assertNotIn("lora_3", p127)

    def test_settings_config_roundtrip(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            with mock.patch.object(web_app, "CONFIG_PATH", cfg_path):
                res = web_app.save_settings(
                    {
                        "prompt_ai_mode": "openai_vlm",
                        "llm_base_url": "http://127.0.0.1:1234/v1",
                        "llm_model": "local-vlm",
                        "llm_api_key": "dummy",
                        "unet_model": "custom_h3.safetensors",
                        "custom_loras": [{"on": True, "lora": "Test.safetensors", "strength": 0.7}],
                    }
                )
                self.assertTrue(res["ok"])
                loaded = web_app.get_settings()
                self.assertEqual(loaded["prompt_ai_mode"], "openai_vlm")
                self.assertEqual(loaded["llm_model"], "local-vlm")
                self.assertNotIn("llm_api_key", loaded)
                self.assertEqual(loaded["unet_model"], "custom_h3.safetensors")
                self.assertEqual(loaded["custom_loras"][0]["lora"], "Test.safetensors")

    def test_parse_srt_and_assign_lyrics(self):
        srt = (
            "1\n00:00:01,200 --> 00:00:05,500\nMeet me near the train\n\n"
            "2\n00:00:10,000 --> 00:00:15,000\nCity lights at dawn\n"
        )
        segs = pipeline.parse_srt_segments(srt)
        self.assertEqual(len(segs), 2)
        self.assertAlmostEqual(segs[0]["start"], 1.2)
        self.assertAlmostEqual(segs[1]["end"], 15.0)
        tl = [
            {"idx": 1, "start_sec": 0.0, "dur_sec": 8.0, "frames": 192},
            {"idx": 2, "start_sec": 8.0, "dur_sec": 12.25, "frames": 294},
        ]
        pipeline.assign_lyrics_to_timeline(tl, segs)
        self.assertEqual(tl[0]["lyrics"], "Meet me near the train")
        self.assertEqual(tl[1]["lyrics"], "City lights at dawn")

    def test_prompt_preserves_reference_and_lyrics(self):
        desc = "A musician in a green jacket on a train platform."
        prompt = pipeline.generate_clip_prompt(
            idx=2,
            total=10,
            energy=0.8,
            lyric_hint="City lights at dawn",
            image_description=desc,
            preserve_nsfw=True,
            is_chained=True,
        )
        self.assertNotIn("wardrobe", prompt.lower())
        self.assertIn(desc, prompt)
        self.assertIn("REFERENCE FIDELITY", prompt)
        self.assertIn("<d>[English] City lights at dawn</d>", prompt)

    def test_vlm_and_whisper_workflows(self):
        vlm_wf = pipeline.build_vlm_describe_workflow(
            "img.png", "example-vision.safetensors", "qwen_image"
        )
        self.assertEqual(vlm_wf["3"]["class_type"], "BFSH3DescribeReferences")
        self.assertEqual(vlm_wf["4"]["class_type"], "PreviewAny")

        wh_wf = pipeline.build_whisper_workflow("song.mp3", "job123")
        self.assertEqual(wh_wf["2"]["class_type"], "TSWhisper")
        self.assertEqual(wh_wf["3"]["class_type"], "PreviewAny")

    def test_queue_and_wait_raises_prompt_lost_when_absent(self):
        from unittest import mock

        class _FakeResp:
            def __init__(self, body):
                self._body = json.dumps(body).encode("utf-8")

            def read(self):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req_or_url, timeout=30):
            url = req_or_url.full_url if hasattr(req_or_url, "full_url") else req_or_url
            if url.endswith("/prompt"):
                return _FakeResp({"prompt_id": "lost-prompt-123"})
            if "/history/" in url:
                return _FakeResp({})
            if url.endswith("/queue"):
                return _FakeResp({"queue_running": [], "queue_pending": []})
            raise AssertionError(f"Unexpected URL: {url}")

        ticks = iter([0.0, 12.0, 16.0, 20.0, 24.0])
        with (
            mock.patch.object(pipeline.urllib.request, "urlopen", side_effect=fake_urlopen),
            mock.patch.object(pipeline.time, "sleep", return_value=None),
            mock.patch.object(pipeline.time, "time", side_effect=lambda: next(ticks, 30.0)),
        ):
            with self.assertRaises(pipeline.PromptLostError):
                pipeline.queue_and_wait("http://127.0.0.1:8188", {"1": {}}, "Clip 01", lambda _: None)

    def test_split_story_beats_deterministic(self):
        self.assertEqual(pipeline.split_story_beats_deterministic("", 3), ["", "", ""])

        single_beats = pipeline.split_story_beats_deterministic("She wakes in the rain", 4)
        self.assertEqual(len(single_beats), 4)
        self.assertTrue(single_beats[0].startswith("Opening beat:"))
        self.assertTrue(single_beats[1].startswith("Rising progression:"))
        self.assertTrue(single_beats[2].startswith("Climax / peak emotional intensity:"))
        self.assertTrue(single_beats[3].startswith("Closing resolution:"))

        line_beats = pipeline.split_story_beats_deterministic("Starts quiet\nBuilds tension\nFinal stillness", 3)
        self.assertEqual(line_beats, ["Starts quiet", "Builds tension", "Final stillness"])

    def test_plan_story_beats_openai_strips_think_and_fences(self):
        from unittest import mock

        class _FakeResp:
            def __init__(self, body):
                self._body = json.dumps(body).encode("utf-8")

            def read(self):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        tl = [
            {"idx": 1, "start_sec": 0.0, "dur_sec": 10.0, "energy": 0.3, "image_index": 0, "lyrics": "Opening line"},
            {"idx": 2, "start_sec": 10.0, "dur_sec": 10.0, "energy": 0.85, "image_index": 0, "lyrics": "Chorus line"},
        ]
        reply_text = (
            "<think>Planning sequential story beats...</think>\n"
            "```json\n"
            '["Opening gaze under pale moonlight while singing softly.", '
            '"Intense emotional climax in drifting mist while singing the chorus."]\n'
            "```"
        )
        fake_payload = {"choices": [{"message": {"content": reply_text}}]}
        with mock.patch.object(pipeline.urllib.request, "urlopen", return_value=_FakeResp(fake_payload)):
            beats = pipeline.plan_story_beats_openai(
                story_prompt="Calm opening to intense climax",
                timeline=tl,
                image_descriptions=["Musician in a green jacket"],
                base_url="http://127.0.0.1:1234/v1",
                model="test-model",
            )
        self.assertEqual(len(beats), 2)
        self.assertIn("moonlight", beats[0])
        self.assertIn("climax", beats[1])

    def test_recompile_timeline_with_story_beat_preserves_nsfw_and_lyrics(self):
        tl = [
            {"idx": 1, "frames": 209, "start_sec": 0.0, "dur_sec": 8.708, "energy": 0.4, "start_source": "image", "image_index": 0},
            {"idx": 2, "frames": 209, "start_sec": 8.708, "dur_sec": 8.708, "energy": 0.9, "start_source": "prev_lastframe", "image_index": 0},
        ]
        pipeline.recompile_timeline_prompts(
            timeline=tl,
            image_descriptions=["Musician on a train platform"],
            manual_lyrics_notes="First sung phrase\nSecond chorus phrase",
            preserve_nsfw=True,
            story_prompt="Slow awakening to emotional release",
            story_beats=["Gentle awakening gaze across the water.", "Passionate release in glowing mist."],
        )
        self.assertEqual(tl[0]["story_beat"], "Gentle awakening gaze across the water.")
        self.assertEqual(tl[1]["story_beat"], "Passionate release in glowing mist.")
        self.assertIn("Story beat: Gentle awakening gaze across the water.", tl[0]["prompt"])
        self.assertIn("Story direction (Clip 2/2): Passionate release in glowing mist.", tl[1]["prompt"])
        self.assertIn("REFERENCE FIDELITY", tl[1]["prompt"])
        self.assertIn("<d>[English] Second chorus phrase</d>", tl[1]["prompt"])

    def test_character_ref_workflow_with_and_without_start_frame(self):
        tpl = json.loads(pipeline.FAST_WORKFLOW_PATH.read_text(encoding="utf-8"))
        spec = {"idx": 1, "frames": 209, "prompt": "character ref test prompt"}

        # Case 1: Character Sheet + Start Frame (R2V + AddGuide + NativeAudioLock)
        wf_guide = pipeline.build_fast_h3_workflow(
            template=tpl,
            spec=spec,
            start_image_comfy_name="scene_01.png",
            audio_comfy_name="slice_01.wav",
            audio_mode="native_lock",
            aspect_ratio="9:16 (Portrait Widescreen)",
            megapixels=0.44,
            steps=6,
            job_id="job_char_1",
            character_ref_comfy_names=["sheet.png", "closeup.png"],
            ref_image_size="max",
        )
        self.assertEqual(wf_guide["104"]["class_type"], "MiniMaxH3ReferenceToVideo")
        self.assertEqual(wf_guide["104"]["inputs"]["ref_image_size"], "max")
        self.assertEqual(wf_guide["104"]["inputs"]["ref_images.ref_image_0"], ["210", 0])
        self.assertEqual(wf_guide["104"]["inputs"]["ref_images.ref_image_1"], ["211", 0])
        self.assertEqual(wf_guide["210"]["inputs"]["image"], "sheet.png")
        self.assertEqual(wf_guide["211"]["inputs"]["image"], "closeup.png")
        self.assertEqual(wf_guide["220"]["class_type"], "MiniMaxH3AddGuide")
        self.assertEqual(wf_guide["220"]["inputs"]["frame_idx"], 0)
        self.assertEqual(wf_guide["220"]["inputs"]["image"], ["114", 0])
        self.assertEqual(wf_guide["114"]["inputs"]["image"], "scene_01.png")
        self.assertEqual(wf_guide["16"]["inputs"]["conditioning"], ["220", 0])
        self.assertEqual(wf_guide["201"]["inputs"]["av_latent"], ["104", 1])

        # Case 2: Character Sheet ONLY (Clip 1 ref_only -> pure R2V without node 114 or 220)
        wf_ref_only = pipeline.build_fast_h3_workflow(
            template=tpl,
            spec=spec,
            start_image_comfy_name=None,
            audio_comfy_name="slice_01.wav",
            audio_mode="native_lock",
            aspect_ratio="1:1 (Square)",
            megapixels=0.44,
            steps=6,
            job_id="job_char_2",
            character_ref_comfy_names=["sheet.png"],
            ref_image_size="match",
        )
        self.assertEqual(wf_ref_only["104"]["class_type"], "MiniMaxH3ReferenceToVideo")
        self.assertEqual(wf_ref_only["104"]["inputs"]["ref_image_size"], "match")
        self.assertNotIn("114", wf_ref_only)
        self.assertNotIn("220", wf_ref_only)
        self.assertEqual(wf_ref_only["16"]["inputs"]["conditioning"], ["104", 0])

    def test_plan_timeline_character_sheet_only_and_settings_roundtrip(self):
        from unittest import mock

        audio_info = {
            "duration": 26.0,
            "rms_1s": [0.3] * 12 + [0.85] * 14,
            "drops": [12.0],
            "waveform": [0.5] * 40,
        }
        tl = pipeline.plan_timeline(
            audio_info=audio_info,
            num_images=0,
            clip_seconds=12.0,
            lyrics_notes="Singing line one\nSinging chorus two",
            character_descriptions=["Musician in a green jacket and a wool hat."],
            num_char_refs=1,
            preserve_nsfw=True,
        )
        self.assertGreaterEqual(len(tl), 2)
        self.assertEqual(tl[0]["start_source"], "ref_only")
        self.assertEqual(tl[1]["start_source"], "prev_lastframe")
        self.assertIn("locked character sheet", tl[0]["prompt"])
        self.assertIn("do NOT render a static character-sheet layout", tl[0]["prompt"])
        self.assertIn("<d>[English] Singing line one</d>", tl[0]["prompt"])
        self.assertIn("REFERENCE FIDELITY", tl[0]["prompt"])

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            with mock.patch.object(web_app, "CONFIG_PATH", cfg_path):
                web_app.save_settings({"ref_image_size": "max"})
                self.assertEqual(web_app.get_settings()["ref_image_size"], "max")

    def test_motion_ref_video_workflow_and_prompt(self):
        tpl = json.loads(pipeline.FAST_WORKFLOW_PATH.read_text(encoding="utf-8"))
        prompt = pipeline.generate_clip_prompt(
            idx=1,
            total=4,
            energy=0.7,
            lyric_hint="Dancing under neon beams",
            character_description="Cyberpunk woman with teal hair",
            num_char_refs=1,
            has_start_frame=True,
            has_motion_ref=True,
        )
        self.assertIn("<Video 1>", prompt)
        self.assertIn("<Picture 1>", prompt)
        self.assertIn("<d>[English] Dancing under neon beams</d>", prompt)

        wf = pipeline.build_fast_h3_workflow(
            template=tpl,
            spec={"idx": 1, "frames": 124, "prompt": prompt},
            start_image_comfy_name="first_frame.png",
            audio_comfy_name="slice_01.wav",
            audio_mode="native_lock",
            aspect_ratio="1:1 (Square)",
            megapixels=0.44,
            steps=6,
            job_id="job_mv",
            character_ref_comfy_names=["char_sheet.png"],
            motion_ref_comfy_name="previs_motion.mp4",
        )
        self.assertEqual(wf["104"]["class_type"], "MiniMaxH3ReferenceToVideo")
        self.assertEqual(wf["230"]["class_type"], "VHS_LoadVideo")
        self.assertEqual(wf["230"]["inputs"]["video"], "previs_motion.mp4")
        self.assertEqual(wf["104"]["inputs"]["ref_videos.ref_video_0"], ["230", 0])
        self.assertEqual(wf["104"]["inputs"]["ref_images.ref_image_0"], ["210", 0])
        self.assertEqual(wf["220"]["class_type"], "MiniMaxH3AddGuide")
        self.assertEqual(wf["201"]["inputs"]["av_latent"], ["104", 1])

    def _assert_valid_graph(self, wf: dict):
        for nid, node in wf.items():
            for key, val in node.get("inputs", {}).items():
                if isinstance(val, list) and len(val) == 2 and isinstance(val[0], str):
                    self.assertIn(val[0], wf, f"Dangling reference {nid}.{key} -> {val}")

    def test_photoreal_restyle_workflow(self):
        tpl = json.loads(pipeline.FAST_WORKFLOW_PATH.read_text(encoding="utf-8"))
        wf = pipeline.build_photoreal_restyle_workflow(
            template=tpl,
            source_image_comfy_name="blender_frame.png",
            character_ref_comfy_name="char_sheet.png",
            prompt="Photorealistic 35mm cinema frame matching <Picture 1> and <Picture 2>.",
            aspect_ratio="16:9 (Widescreen)",
            megapixels=0.44,
            steps=6,
            job_id="restyle_test",
        )
        self._assert_valid_graph(wf)
        self.assertEqual(wf["104"]["class_type"], "MiniMaxH3ReferenceToVideo")
        self.assertEqual(wf["210"]["inputs"]["image"], "blender_frame.png")
        self.assertEqual(wf["211"]["inputs"]["image"], "char_sheet.png")
        self.assertEqual(wf["129"]["inputs"]["image"], ["10", 0])
        self.assertEqual(wf["131"]["inputs"]["image"], ["10", 0])
        for removed in ("133", "128", "91", "23", "24"):
            self.assertNotIn(removed, wf)

        wf_nochar = pipeline.build_photoreal_restyle_workflow(
            template=tpl,
            source_image_comfy_name="blender_frame.png",
            character_ref_comfy_name=None,
            prompt="Photorealistic 35mm frame.",
            aspect_ratio="1:1 (Square)",
            megapixels=0.44,
            steps=6,
            job_id="restyle_test2",
        )
        self._assert_valid_graph(wf_nochar)
        self.assertNotIn("211", wf_nochar)

    def _binding_graph(self, **override):
        args = dict(template=json.loads(pipeline.FAST_WORKFLOW_PATH.read_text(encoding="utf-8")),
                    spec=dict(idx=1,frames=124,prompt="reference test"),
                    character_ref_comfy_names=["a.png","b.png","c.png","d.png"],
                    audio_comfy_name="slice.wav",audio_mode="native_lock",
                    start_image_comfy_name=None,motion_ref_comfy_name="motion.mp4",
                    motion_frames_at_24=124,ref_binding_strength=1.35,
                    capabilities={"ok":True,"nodes":{pipeline.TARA_NODE:True,pipeline.BINDING_NODE:True,
                                                     "H3AdaLNLoRAFix":True,"WASH3LowVRAM":True}},
                    aspect_ratio="3:4 (Portrait Standard)",job_id="test",**guard.CLEAN)
        wf=pipeline.build_fast_h3_workflow(**{**args,**override})
        guard.check_graph(wf,pipeline.FP16_VIDEO_VAE_NAME)
        self._assert_valid_graph(wf)
        return wf

    def test_native_photo_binding_with_guides_and_missing_nodes(self):
        for args in (dict(motion_ref_comfy_name=None,start_image_comfy_name="first.png"),
                     dict(motion_ref_comfy_name=None),dict(start_video_comfy_name="tail.mp4"),
                     dict(start_image_comfy_name="start.png"),dict(motion_frames_at_24=123),
                     dict(spec=dict(idx=2,frames=124,prompt="test",end_comfy_name="end.png")),
                     dict(capabilities=None),dict(capabilities={"nodes":{pipeline.BINDING_NODE:True}}),
                     dict(capabilities={"nodes":{pipeline.TARA_NODE:True}}),dict(ref_binding_strength=1.0)):
            wf=self._binding_graph(**args)
            self.assertNotIn("224",wf)
            self.assertNotIn("225",wf)
            for n in range(4):
                self.assertEqual(wf["104"]["inputs"][f"ref_images.ref_image_{n}"],[str(210+n),0])
            self.assertEqual(wf["16"]["inputs"]["model"],["201",0])

    def test_binding_requires_tara_before_guider(self):
        wf=self._binding_graph()
        self.assertEqual(wf["224"]["class_type"],pipeline.TARA_NODE)
        self.assertEqual(wf["224"]["inputs"]["model"],["240",0])
        self.assertEqual(wf["225"]["inputs"]["model"],["224",0])
        self.assertEqual(wf["225"]["inputs"]["reference_strength"],1.35)
        self.assertEqual(wf["242"]["inputs"]["model"],["225",0])
        self.assertEqual(wf["201"]["inputs"]["model"],["242",0])
        self.assertEqual(wf["16"]["inputs"]["model"],["201",0])
        wf["225"]["inputs"]["model"]=["240",0]
        with self.assertRaisesRegex(RuntimeError,"TARA"):
            guard.check_graph(wf,pipeline.FP16_VIDEO_VAE_NAME)

    def test_five_frame_chaining_ref_binding_controlnet_and_seed_offset(self):
        tpl = json.loads(pipeline.FAST_WORKFLOW_PATH.read_text(encoding="utf-8"))
        wf = pipeline.build_fast_h3_workflow(
            template=tpl,
            spec={"idx": 2, "frames": 124, "prompt": "Test clip 2", "seed_offset": 3},
            start_image_comfy_name=None,
            start_video_comfy_name="clip_01_tail5.mp4",
            audio_comfy_name="slice_02.wav",
            audio_mode="native_lock",
            aspect_ratio="16:9 (Widescreen)",
            megapixels=0.44,
            steps=6,
            job_id="job_chain5",
            character_ref_comfy_names=["char.png"],
            ref_binding_strength=1.35,
            fun_controlnet_patch="h3_depth_patch.safetensors",
            fun_controlnet_strength=0.8,
            control_video_comfy_name="previs_depth.mp4",
        )
        self._assert_valid_graph(wf)
        self.assertEqual(wf["221"]["class_type"], "VHS_LoadVideo")
        self.assertEqual(wf["221"]["inputs"]["frame_load_cap"], 5)
        self.assertEqual(wf["221"]["inputs"]["video"], "clip_01_tail5.mp4")
        self.assertEqual(wf["220"]["class_type"], "MiniMaxH3AddGuide")
        self.assertEqual(wf["220"]["inputs"]["frame_idx"], 0)
        self.assertEqual(wf["220"]["inputs"]["image"], ["221", 0])
        self.assertNotIn("224", wf)
        self.assertNotIn("225", wf)
        self.assertEqual(wf["104"]["inputs"]["ref_images.ref_image_0"], ["210",0])
        self.assertEqual(wf["235"]["class_type"], "ModelPatchLoader")
        self.assertEqual(wf["235"]["inputs"]["name"], "h3_depth_patch.safetensors")
        self.assertEqual(wf["236"]["class_type"], "VHS_LoadVideo")
        self.assertEqual(wf["236"]["inputs"]["video"], "previs_depth.mp4")
        self.assertEqual(wf["237"]["class_type"], "MiniMaxH3FunControlNetApply")
        self.assertEqual(wf["237"]["inputs"]["model"], ["127", 0])
        self.assertEqual(wf["237"]["inputs"]["model_patch"], ["235", 0])
        self.assertEqual(wf["237"]["inputs"]["control_video"], ["236", 0])
        self.assertEqual(wf["201"]["inputs"]["model"], ["237", 0])
        self.assertEqual(wf["15"]["inputs"]["noise_seed"], 510000 + 2 * 1009 + 3 * 7919)

        # Non-R2V I2V path with 5-frame momentum chaining
        wf_i2v = pipeline.build_fast_h3_workflow(
            template=tpl,
            spec={"idx": 2, "frames": 124, "prompt": "I2V chain"},
            start_image_comfy_name=None,
            start_video_comfy_name="clip_01_tail5.mp4",
            audio_comfy_name="slice_02.wav",
            audio_mode="native_lock",
            aspect_ratio="1:1 (Square)",
            megapixels=0.44,
            steps=6,
            job_id="job_i2v_chain5",
        )
        self._assert_valid_graph(wf_i2v)
        self.assertNotIn("first_frame", wf_i2v["104"]["inputs"])
        self.assertEqual(wf_i2v["220"]["class_type"], "MiniMaxH3AddGuide")
        self.assertEqual(wf_i2v["16"]["inputs"]["conditioning"], ["220", 0])

    def test_tail_frames_extraction_and_storyboard_timeline_reroll(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            clip_mp4 = t / "clip_01.mp4"
            tail_mp4 = t / "clip_01_tail5.mp4"
            subprocess.run(
                [
                    pipeline.FFMPEG_BIN,
                    "-y",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc=size=128x128:rate=24:duration=0.5",
                    "-frames:v",
                    "12",
                    "-pix_fmt",
                    "yuv420p",
                    str(clip_mp4),
                ],
                check=True,
            )
            ok = pipeline.extract_tail_frames_video(clip_mp4, tail_mp4, num_frames=5)
            self.assertTrue(ok)
            self.assertTrue(tail_mp4.exists())
            probe = pipeline.ffprobe_info(tail_mp4)
            self.assertIsNotNone(probe)
            vstream = next(s for s in probe["streams"] if s["codec_type"] == "video")
            self.assertEqual(int(vstream["nb_frames"]), 5)

            jobs_dir = t / "jobs"
            job_id = "job_sb_1"
            jdir = jobs_dir / job_id
            (jdir / "clips").mkdir(parents=True)
            clip1_path = jdir / "clips" / "clip_01_24fps.mp4"
            clip2_path = jdir / "clips" / "clip_02_24fps.mp4"
            clip1_path.write_bytes(b"fake1")
            clip2_path.write_bytes(b"fake2")
            job_data = {
                "job_id": job_id,
                "status": "awaiting_approval",
                "phase": "storyboard",
                "timeline": [
                    {
                        "idx": 1,
                        "start_sec": 0.0,
                        "end_sec": 5.0,
                        "dur_sec": 5.0,
                        "frames": 124,
                        "energy": 0.6,
                        "start_source": "image",
                        "image_index": 0,
                        "story_beat": "Old beat 1",
                        "lyrics": "Old lyric 1",
                        "prompt": "Old prompt 1",
                    },
                    {
                        "idx": 2,
                        "start_sec": 5.0,
                        "end_sec": 10.0,
                        "dur_sec": 5.0,
                        "frames": 124,
                        "energy": 0.7,
                        "start_source": "prev_lastframe",
                        "image_index": 0,
                        "story_beat": "Beat 2",
                        "lyrics": "Lyric 2",
                        "prompt": "Prompt 2",
                    },
                ],
                "completed_clips": {
                    "1": {"clip_file": "clip_01_24fps.mp4"},
                    "2": {"clip_file": "clip_02_24fps.mp4"},
                },
                "character_descriptions": ["Black-haired singer"],
                "image_descriptions": ["Neon stage"],
                "character_refs": ["char.png"],
                "motion_ref_video": None,
                "settings": {"vibe_prompt": "Neon night", "preserve_nsfw": True},
                "logs": [],
            }
            (jdir / "job.json").write_text(json.dumps(job_data), encoding="utf-8")

            with mock.patch.object(web_app, "JOBS_DIR", jobs_dir):
                res = web_app.update_job_timeline(
                    job_id,
                    {"clips": [{"idx": 1, "story_beat": "Dramatic close-up", "lyrics": "Shining bright"}]},
                )
                self.assertTrue(res["ok"])
                c1 = res["timeline"][0]
                self.assertEqual(c1["story_beat"], "Dramatic close-up")
                self.assertIn("Dramatic close-up", c1["prompt"])
                self.assertIn("<d>[English] Shining bright</d>", c1["prompt"])

                with mock.patch.object(web_app._job_queue, "put") as mock_put:
                    sres = web_app.start_render_storyboard(job_id)
                    self.assertTrue(sres["ok"])
                    self.assertEqual(web_app._load_job(job_id)["status"], "queued")
                    mock_put.assert_called_with((job_id, "full"))

                web_app._update_job(job_id, status="completed", phase="completed")
                with mock.patch.object(web_app._job_queue, "put") as mock_put:
                    rres = web_app.reroll_single_clip(job_id, 1, {"rechain_following": True})
                    self.assertTrue(rres["ok"])
                    updated = web_app._load_job(job_id)
                    self.assertEqual(updated["timeline"][0]["seed_offset"], 1)
                    self.assertEqual(updated["completed_clips"], {})
                    self.assertFalse(clip1_path.exists())
                    self.assertFalse(clip2_path.exists())
                    mock_put.assert_called_with((job_id, "full"))

    def test_gallery_assets_favorite_rename_delete_and_static_mount(self):
        from fastapi import HTTPException
        from unittest import mock

        route_paths = {r.path for r in web_app.app.routes}
        self.assertIn("/static", route_paths)
        for route in (
            "/api/gallery/assets",
            "/api/jobs/{job_id}/favorite",
            "/api/jobs/{job_id}/rename",
            "/api/jobs/{job_id}",
        ):
            self.assertIn(route, route_paths)

        for asset in ("orbit.svg","mark.svg","horizon/01.jpg","horizon/Horizon.mp3"):
            self.assertTrue((web_app.STATIC_DIR / asset).is_file())
        self.assertTrue((web_app.STATIC_DIR / "styles.css").is_file())
        self.assertTrue((web_app.STATIC_DIR / "app.js").is_file())

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            pv_dir = t / "previs"
            st_dir = t / "stages"
            jb_dir = t / "jobs"
            pv_dir.mkdir()
            st_dir.mkdir()
            jb_dir.mkdir()

            s1 = pv_dir / "20261212_010101_aaa111"
            s1.mkdir()
            (s1 / "previs_motion.mp4").write_bytes(b"mp4")
            (s1 / "previs_first_frame.png").write_bytes(b"png")
            (s1 / "previs_depth.mp4").write_bytes(b"mp4")
            (s1 / "previs_normal.mp4").write_bytes(b"mp4")
            (s1 / "previs_scene.blend").write_bytes(b"blend")
            (s1 / "previs_cfg.json").write_text(json.dumps({"preset": "moonlit_water", "camera_move": "orbit_arc", "frames": 96}), encoding="utf-8")

            s2 = pv_dir / "20261212_010202_bbb222"
            s2.mkdir()
            (s2 / "character_sheet.png").write_bytes(b"png")

            s3 = st_dir / "20261212_010303_ccc333"
            s3.mkdir()
            (s3 / "photoreal.png").write_bytes(b"png")
            (s3 / "angle_01_wide.png").write_bytes(b"png")
            (s3 / "stage_cfg.json").write_text(json.dumps({"preset": "neon_stage"}), encoding="utf-8")

            j1 = jb_dir / "job_gal_1"
            j1.mkdir()
            (j1 / "job.json").write_text(
                json.dumps({
                    "job_id": "job_gal_1",
                    "title": "Original Song",
                    "status": "running",
                    "phase": "rendering",
                    "created_at": "2026-12-12T19:00:00",
                    "audio_duration": 65.0,
                    "completed_clips": {"1": {"thumb": "clip_01_thumb.jpg", "clean_check": guard.VERSION},
                                        "2": {"thumb": "legacy.jpg"}},
                    "settings": {"story_prompt": "Neon night story", "unet_model": "h3.safetensors"},
                }),
                encoding="utf-8",
            )

            with (
                mock.patch.object(web_app, "PREVIS_DIR", pv_dir),
                mock.patch.object(web_app, "STAGES_DIR", st_dir),
                mock.patch.object(web_app, "JOBS_DIR", jb_dir),
            ):
                gal = web_app.list_gallery_assets()
                self.assertTrue(gal["ok"])
                self.assertEqual(len(gal["previs"]), 1)
                self.assertTrue(gal["previs"][0]["depth_video_url"].endswith("/previs_depth.mp4"))
                self.assertTrue(gal["previs"][0]["normal_video_url"].endswith("/previs_normal.mp4"))
                kinds = {im["kind"] for im in gal["images"]}
                self.assertEqual(kinds, {"character_sheet", "photoreal", "stage"})

                self.assertTrue(web_app.set_job_favorite("job_gal_1", {"favorite": True})["favorite"])
                self.assertEqual(web_app.rename_job("job_gal_1", {"title": "Midnight Neon Mix"})["title"], "Midnight Neon Mix")
                jobs_summary = web_app.list_jobs()
                self.assertEqual(len(jobs_summary), 1)
                self.assertTrue(jobs_summary[0]["favorite"])
                self.assertEqual(jobs_summary[0]["title"], "Midnight Neon Mix")
                self.assertEqual(jobs_summary[0]["first_clip_thumb"], "clip_01_thumb.jpg")
                self.assertEqual(jobs_summary[0]["completed_count"], 1)

                with self.assertRaises(HTTPException) as ctx:
                    web_app.delete_job("job_gal_1")
                self.assertEqual(ctx.exception.status_code, 409)

                web_app._update_job("job_gal_1", status="completed", phase="completed")
                dres = web_app.delete_job("job_gal_1")
                self.assertTrue(dres["ok"])
                self.assertFalse(j1.exists())

    def test_turbo_fp16_changes_only_the_vae(self):
        tpl = json.loads(pipeline.FAST_WORKFLOW_PATH.read_text(encoding="utf-8"))
        def build(vae):
            return pipeline.build_fast_h3_workflow(
                template=tpl, spec={"idx": 1, "frames": 124, "prompt": "Volcanic shore"},
                start_image_comfy_name="first.png", audio_comfy_name="slice.wav",
                audio_mode="native_lock", aspect_ratio="16:9 (Widescreen)", megapixels=0.44,
                steps=4, job_id="turbo", vae_mode=vae, low_vram_mode="balanced",
                attention_accel="sol_int8", diffusion_cache="easycache", speed_preset="turbo_4step",
                free_vram_before_vae=True, adaln_lora_fix=True, torch_compile=False)
        original, fp16 = build("tiled_int8"), build("standard_fp16")
        self._assert_valid_graph(fp16)
        self.assertEqual(fp16["241"]["inputs"]["lora_name"], pipeline.TURBO_4STEP_FL2V_LORA)
        self.assertEqual(fp16["124"]["inputs"]["value"], 4)
        self.assertEqual(fp16["11"]["class_type"], "VAELoader")
        self.assertEqual(fp16["11"]["inputs"]["vae_name"], pipeline.FP16_VIDEO_VAE_NAME)
        self.assertEqual(original["11"]["class_type"], "MiniMaxH3VAELoaderTiled")
        self.assertEqual({**original, "11": fp16["11"]}, fp16)

    def test_perf_and_vram_workflow_nodes_and_capability_fallback(self):
        route_paths = {r.path for r in web_app.app.routes}
        for route in (
            "/api/comfy/capabilities",
            "/api/comfy/free",
            "/api/library/rescan",
            "/api/library/rescan/status",
        ):
            self.assertIn(route, route_paths)

        tpl = json.loads(pipeline.FAST_WORKFLOW_PATH.read_text(encoding="utf-8"))

        # Full 12GB + Ultra Speed stack with R2V
        wf_ultra = pipeline.build_fast_h3_workflow(
            template=tpl,
            spec={"idx": 1, "frames": 124, "prompt": "Fast neon performance"},
            start_image_comfy_name="first.png",
            audio_comfy_name="slice_01.wav",
            audio_mode="native_lock",
            aspect_ratio="16:9 (Widescreen)",
            megapixels=0.44,
            steps=6,
            job_id="job_perf_1",
            character_ref_comfy_names=["char.png"],
            vae_mode="tiled_int8",
            low_vram_mode="balanced",
            attention_accel="sol_int8",
            diffusion_cache="easycache",
            speed_preset="turbo_4step",
            free_vram_before_vae=True,
            adaln_lora_fix=True,
            torch_compile=True,
        )
        self._assert_valid_graph(wf_ultra)
        self.assertEqual(wf_ultra["124"]["inputs"]["value"], 4)
        self.assertEqual(wf_ultra["125"]["inputs"]["value"], 4)
        self.assertFalse(wf_ultra["126"]["inputs"]["value"])
        self.assertEqual(wf_ultra["241"]["class_type"], "LoraLoaderModelOnly")
        self.assertEqual(wf_ultra["241"]["inputs"]["lora_name"], pipeline.TURBO_4STEP_REF2V_LORA)
        self.assertEqual(wf_ultra["240"]["class_type"], "H3AdaLNLoRAFix")
        self.assertEqual(wf_ultra["240"]["inputs"]["model"], ["241", 0])
        self.assertEqual(wf_ultra["11"]["class_type"], "MiniMaxH3VAELoaderTiled")
        self.assertEqual(wf_ultra["11"]["inputs"]["vae_name"], pipeline.INT8_VIDEO_VAE_NAME)
        self.assertEqual(wf_ultra["11"]["inputs"]["tile_size"], 512)
        self.assertEqual(wf_ultra["242"]["class_type"], "WASH3LowVRAM")
        self.assertEqual(wf_ultra["242"]["inputs"]["head_chunks"], 4)
        self.assertEqual(wf_ultra["243"]["class_type"], "SolAttentionPatch")
        self.assertTrue(wf_ultra["243"]["inputs"]["int8_qk"])
        self.assertEqual(wf_ultra["244"]["class_type"], "EasyCache")
        self.assertEqual(wf_ultra["245"]["class_type"], "TorchCompileModel")
        self.assertEqual(wf_ultra["201"]["inputs"]["model"], ["245", 0])
        self.assertEqual(wf_ultra["246"]["class_type"], "TS_FreeVRAM")
        self.assertEqual(wf_ultra["246"]["inputs"]["model"], ["245", 0])
        self.assertEqual(wf_ultra["10"]["inputs"]["samples"], ["246", 0])

        # Spectrum cache + ultra low VRAM + FL2V turbo LoRA (no R2V refs)
        wf_spec = pipeline.build_fast_h3_workflow(
            template=tpl,
            spec={"idx": 1, "frames": 124, "prompt": "Spectrum test"},
            start_image_comfy_name="first.png",
            audio_comfy_name="slice_01.wav",
            audio_mode="native_lock",
            aspect_ratio="1:1 (Square)",
            megapixels=0.44,
            steps=6,
            job_id="job_spec_1",
            vae_mode="tiled_fp16",
            low_vram_mode="ultra",
            diffusion_cache="spectrum",
            speed_preset="turbo_4step",
            free_vram_before_vae=True,
        )
        self._assert_valid_graph(wf_spec)
        self.assertEqual(wf_spec["241"]["inputs"]["lora_name"], pipeline.TURBO_4STEP_FL2V_LORA)
        self.assertEqual(wf_spec["11"]["inputs"]["vae_name"], pipeline.FP16_VIDEO_VAE_NAME)
        self.assertEqual(wf_spec["242"]["inputs"]["head_chunks"], 8)
        self.assertEqual(wf_spec["244"]["class_type"], "SpectrumApplyMiniMaxH3")
        self.assertEqual(wf_spec["244"]["inputs"]["history_storage"], "system_ram")

        # Graceful capability fallback when custom nodes are absent on remote server
        empty_caps = {"ok": True, "nodes": {}, "vaes": {"int8_video_vae": False}, "turbo_loras": {}}
        wf_fb = pipeline.build_fast_h3_workflow(
            template=tpl,
            spec={"idx": 1, "frames": 124, "prompt": "Fallback test"},
            start_image_comfy_name="first.png",
            audio_comfy_name="slice_01.wav",
            audio_mode="native_lock",
            aspect_ratio="1:1 (Square)",
            megapixels=0.44,
            steps=6,
            job_id="job_fb_1",
            vae_mode="tiled_int8",
            low_vram_mode="balanced",
            attention_accel="sol_int8",
            diffusion_cache="easycache",
            free_vram_before_vae=True,
            adaln_lora_fix=True,
            capabilities=empty_caps,
        )
        self._assert_valid_graph(wf_fb)
        self.assertEqual(wf_fb["11"]["class_type"], "VAELoader")
        for nid in ("240", "241", "242", "243", "244", "245", "246"):
            self.assertNotIn(nid, wf_fb)

        # RIFE_VFI_Opt & RelayVSR chunk_len
        wf_rife = pipeline.build_rife_postproc_workflow("clip_01.mp4", "job_r1", 1, use_rife_opt=True)
        self._assert_valid_graph(wf_rife)
        self.assertEqual(wf_rife["2"]["class_type"], "RIFE_VFI_Opt")
        wf_vsr = pipeline.build_relayvsr_workflow("asm.mp4", "job_v1", chunk_len=16)
        self._assert_valid_graph(wf_vsr)
        self.assertEqual(wf_vsr["3"]["inputs"]["chunk_len"], 16)


if __name__ == "__main__":
    unittest.main()
