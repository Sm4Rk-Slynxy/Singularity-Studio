import io
import json
import subprocess
import queue
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
import numpy as np
import app
import director
import voice
import voice_worker


def audio(seconds=4,silent=False):
    buf=io.BytesIO()
    with wave.open(buf,"wb") as out:
        out.setparams((1,2,24000,0,"NONE",""))
        tone=np.sin(np.arange(seconds*24000)*.08)*(0 if silent else 5000)
        out.writeframes(tone.astype("<i2").tobytes())
    return buf.getvalue()


class VoiceTests(unittest.TestCase):
    def setUp(self):
        self.client=TestClient(app.app)

    def test_script_sections(self):
        split=voice_worker.split_script
        first="A short line. "*18
        script=first+"We begin a new sentence with a few more words. "*25
        self.assertTrue(split(script)[0][0].endswith("."))
        for text in (script,"What a day!\n\n"*300,"文字。"*900,"a"*10000,"Stars ⭐ shine. "*500):
            sections=split(text.strip())
            self.assertGreater(len(sections),1)
            self.assertEqual("".join("".join(s.split()) for s,_ in sections),"".join(text.split()))
            start=0
            for part,end in sections:
                self.assertEqual(text[start:end].strip(),part)
                self.assertTrue(0<len(part)<=voice_worker.SECTION_LIMIT)
                start=end
            self.assertEqual(start,len(text.strip()))

    def test_device_policy(self):
        torch=Mock()
        select=voice_worker.select_device
        self.assertEqual(select("cpu",torch),"cpu")
        torch.cuda.is_available.assert_not_called()
        torch.cuda.is_available.return_value=False
        with self.assertRaisesRegex(RuntimeError,"CUDA"):
            select("gpu",torch)
        self.assertEqual(select("auto",torch),"cpu")
        torch.cuda.is_available.return_value=True
        torch.cuda.mem_get_info.return_value=(1024**3,12*1024**3)
        self.assertEqual(select("auto",torch),"cpu")
        self.assertEqual(select("gpu",torch),"cuda:0")
        torch.cuda.mem_get_info.return_value=(5*1024**3,12*1024**3)
        self.assertEqual(select("auto",torch),"cuda:0")

    @patch.object(voice_worker,"role_voices",return_value=["Ryan","Serena"])
    def test_roleplay(self,_):
        task=dict(text="[Ryan] [Panicked] Wait! [gasp] Where? [Serena] [laugh] In the car.",
                  direction="Quietly.",engine="roleplay",speaker="Ryan")
        parts=voice_worker.plan(task,False)
        self.assertEqual(len(parts),2)
        self.assertEqual(parts[0][0],"Wait! (gasp) Where?")
        self.assertIn("Panic",parts[0][3])
        self.assertEqual(parts[1],("(laugh) In the car.",len(task["text"]),"Serena","Quietly."))
        with self.assertRaisesRegex(ValueError,"character tags"):
            voice_worker.plan(task,True)
        for text in ["[unknown] Hello","Hi [sad]","[panicked","[angry]"]:
            with self.assertRaises(ValueError):
                voice_worker.plan(dict(task,text=text),True)
        parts=voice_worker.plan(dict(task,text="[sad] "+"yes "*52+"[nervous laugh] Here. "*50),True)
        self.assertEqual(sum(p[0].count("(nervous laugh)") for p in parts),50)
        self.assertTrue(all(p[2] is None and "sadness" in p[3] for p in parts))

    @patch.object(voice,"interpreter",return_value=Path("python"))
    @patch.object(voice,"ready",return_value=True)
    def test_long_clone_and_roleplay_api(self,*_):
        def run(args,**kwargs):
            task=json.loads(kwargs["input"])
            self.assertEqual(len(task["text"]),10000)
            folder=Path(args[-1])
            self.assertTrue((folder/"reference.wav").exists())
            (folder/"device.txt").write_text("GPU")
            (folder/"sections.json").write_text("[[10000,4]]")
            (folder/"voice.wav").write_bytes(audio())
            return subprocess.CompletedProcess(args,0)
        data=dict(text="Hello. "*1428+"Last",permitted=True,device="gpu",transcript="Test.")
        def post(**overrides):
            return self.client.post("/api/voice/generate",files={"reference":("ref.wav",audio())},
                                    data={**data,**overrides})
        with patch.object(voice,"prepare_reference",side_effect=lambda f,d,r:(d/"reference.wav").write_bytes(audio())), \
                patch.object(voice.subprocess,"run",side_effect=run):
            for engine in ("roleplay","qwen"):
                self.assertEqual(post(engine=engine).status_code,200)
                self.assertEqual(post(engine=engine,permitted=False).status_code,400)
            self.assertEqual(post(engine="roleplay",transcript="").status_code,400)
            self.assertEqual(post(engine="roleplay",language="French").status_code,400)
            self.assertEqual(post(engine="roleplay",text="[bad] What?").status_code,400)

    def test_long_take(self):
        for clone in (False,True):
            with self.subTest(clone=clone),tempfile.TemporaryDirectory() as tmp:
                folder=Path(tmp)
                if clone:
                    (folder/"reference.wav").write_bytes(audio())
                task=dict(text="Here comes the sun. "*55,language="English",speaker="Ryan",transcript="Good.")
                model=Mock()
                fn=model.generate_voice_clone if clone else model.generate_custom_voice
                fn.return_value=([np.full(24000,.1)],24000)
                voice_worker.synthesize(model,task,folder,"GPU")
                timings=json.loads((folder/"sections.json").read_text())
                self.assertGreater(len(timings),1)
                self.assertEqual(fn.call_count,len(timings))
                self.assertEqual(" ".join(c.kwargs["text"] for c in fn.call_args_list),task["text"].strip())
                if clone:
                    model.create_voice_clone_prompt.assert_called_once()
                    for call in fn.call_args_list:
                        self.assertIs(call.kwargs["voice_clone_prompt"],model.create_voice_clone_prompt.return_value)
                with wave.open(str(folder/"voice.wav")) as wav:
                    seconds=wav.getnframes()/wav.getframerate()
                    self.assertAlmostEqual(seconds,len(timings)+.08*(len(timings)-1))
                    self.assertAlmostEqual(timings[-1][1],seconds)

    @patch.object(voice,"interpreter",return_value=Path("python"))
    @patch.object(voice,"ready",return_value=True)
    def test_long_script_api(self,*_):
        post=lambda text,device:self.client.post("/api/voice/generate",data=dict(text=text,device=device))
        self.assertEqual(self.client.get("/api/voice/status").json()["script_limit"],10000)
        self.assertEqual(post("a"*10001,"gpu").status_code,422)
        self.assertEqual(post("Hello","invalid").status_code,400)
        attempts=[]
        def run(args,**kwargs):
            task=json.loads(kwargs["input"])
            attempts.append(task["device"])
            self.assertEqual(len(task["text"]),10000)
            self.assertGreater(kwargs["timeout"],900)
            folder=Path(args[-1])
            (folder/"progress.json").write_text('{"current":1,"device":"GPU","total":32}')
            self.assertEqual(voice.status()["progress"]["current"],1)
            if task["device"]!="cpu":
                return subprocess.CompletedProcess(args,1,stderr=b"CUDA out of memory")
            (folder/"device.txt").write_text("CPU")
            (folder/"sections.json").write_text("[[10000,4]]")
            (folder/"voice.wav").write_bytes(audio())
            return subprocess.CompletedProcess(args,0)
        with patch.object(voice.subprocess,"run",side_effect=run):
            script="One\r\n"*2499+"Last"
            self.assertEqual(post(script,"gpu").status_code,503)
            self.assertEqual(attempts,["gpu"])
            result=post(script,"auto")
            self.assertEqual(attempts,["gpu","auto","cpu"])
            self.assertEqual(result.headers["X-Voice-Device"],"CPU")
            self.assertEqual(result.headers["X-Voice-Sections"],"[[10000,4]]")
            self.assertEqual(result.content,audio())
            self.assertFalse(voice.status()["busy"])
            self.assertIsNone(voice.status()["progress"])

    def test_validate_reference_before_inference(self):
        with patch.object(voice,"interpreter",return_value=Path("python")),patch.object(voice,"ready",return_value=True):
            for data,permitted in [(audio(),False),(audio(1),True),(audio(3,True),True),(b"bad",True)]:
                result=self.client.post("/api/voice/generate",files={"reference":("ref.wav",data)},
                                        data={"text":"Hello","permitted":permitted})
                self.assertEqual(result.status_code,400,result.text[:150])
                self.assertFalse(voice.status()["busy"])

    def test_voice_plan(self):
        for mode in ("dialogue","narration"):
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as tmp, \
                    patch.object(app,"JOBS_DIR",Path(tmp)),patch.object(app,"_job_queue",queue.Queue()):
                opts=director.Options(speech=mode,speech_language="French")
                files=dict(audio=("mix.wav",audio()),images=("one.jpg",(app.STATIC_DIR/"horizon/01.jpg").read_bytes()))
                if mode=="dialogue":
                    files["vocal_stem"]=("speech.wav",audio())
                result=self.client.post("/api/jobs",files=files,data=dict(
                    direction=opts.model_dump_json(),plan_only=True,prompt_ai_mode="off",
                    lyrics_notes="1\n00:00:00,200 --> 00:00:02,100\nBonjour le monde."))
                self.assertEqual(result.status_code,200,result.text[:120])
                key=result.json()["job_id"]
                app._run_job_pipeline(key,"plan_only")
                job=app._load_job(key)
                self.assertEqual(job["status"],"awaiting_approval")
                self.assertEqual(bool(job["vocal_guide"]),mode=="dialogue")
                shot=job["timeline"][0]
                self.assertEqual(shot["lyrics"],"Bonjour le monde.")
                self.assertNotIn("sings/lip-syncs",shot["prompt"])
                if mode=="dialogue":
                    self.assertIn("<d>[French] Bonjour le monde.</d>",shot["prompt"])
                else:
                    self.assertIn("off camera",shot["prompt"])
                    self.assertNotIn("<d>",shot["prompt"])
