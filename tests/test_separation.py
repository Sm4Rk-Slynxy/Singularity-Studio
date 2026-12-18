import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import wave

import numpy as np
from fastapi.testclient import TestClient
import app
import separation_worker as worker
import voice


def wav(samples):
    buf=io.BytesIO()
    with wave.open(buf,"wb") as out:
        out.setparams((2,2,worker.RATE,0,"NONE",""))
        out.writeframes(samples.astype("<i2").tobytes())
    return buf.getvalue()


class TestSeparation(unittest.TestCase):
    def test_aligned_chunks_and_short_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            for frames in (22050,worker.WINDOW,worker.WINDOW+1,worker.RATE*17+13):
                samples=np.random.default_rng(5).integers(-12000,12000,(frames,2),dtype=np.int16)
                (folder/"source.wav").write_bytes(wav(samples))
                worker.split(folder,lambda audio:audio*.25,"CPU")
                stems=[]
                for name in ("voices.wav","background.wav"):
                    with wave.open(str(folder/name)) as f:
                        self.assertEqual(f.getnframes(),frames)
                        stems.append(np.frombuffer(f.readframes(frames),dtype="<i2").reshape(-1,2))
                self.assertLessEqual(np.max(np.abs(stems[0]+stems[1]-samples)),1)
                progress=json.loads((folder/"progress.json").read_text())
                self.assertEqual(progress["current"],progress["total"])

    def test_video_without_audio_and_range_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            from fastapi import HTTPException, UploadFile
            folder=Path(tmp)
            with self.assertRaises(HTTPException) as rejected:
                voice.decode_media(UploadFile(io.BytesIO(b"invalid")),folder,0,1)
            self.assertEqual(rejected.exception.status_code,400)
        client=TestClient(app.app)
        for data in [dict(start=-1),dict(duration=1801)]:
            result=client.post("/api/voice/separate",files={"media":("a.wav",b"no")},data=data)
            self.assertEqual(result.status_code,422)

    def test_response_and_cleanup(self):
        data=wav(np.zeros((44100,2),np.int16))
        used=[]
        def run(args,**kwargs):
            folder=Path(args[-2])
            used.append((folder,args[-1]))
            if args[-1]=="auto":
                return subprocess.CompletedProcess(args,1,stderr=b"CUDA out of memory")
            for name in ("voices.wav","background.wav"):
                (folder/name).write_bytes(data)
            (folder/"device.txt").write_text("CPU")
            return subprocess.CompletedProcess(args,0)
        with patch.object(voice,"interpreter",return_value=Path("python")), \
                patch.object(worker,"MODEL",Path(__file__)),patch.object(voice,"decode_media"), \
                patch.object(voice.subprocess,"run",side_effect=run):
            result=TestClient(app.app).post("/api/voice/separate",files={"media":("a.mp4",b"test")})
        self.assertEqual([m for p,m in used],["auto","cpu"])
        self.assertEqual(result.headers["X-Voice-Device"],"CPU")
        self.assertEqual(int(result.headers["X-Stem-Bytes"]),len(data))
        self.assertEqual(result.content,data+data)
        self.assertFalse(used[0][0].exists())
        self.assertFalse(voice.status()["busy"])
