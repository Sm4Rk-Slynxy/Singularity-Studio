"""Isolate the vocal stem locally with the TorchAudio Hybrid Demucs checkpoint."""
from pathlib import Path
from studio_paths import DATA
import hashlib
import json
import os
import sys
import wave

import numpy as np

from voice_worker import select_device

MODEL = DATA/"voice_data/models/separation/hdemucs_high_trained.pt"
SHA256 = "a004b2790d73ffeaa535db458a1a79b539dfdbafbccc31f275d07e632ebd7816"
RATE = 44100
WINDOW = 8*RATE
OVERLAP = RATE


def split(folder, predict, device):
    """Crossfade adjacent predictions, keeping the input and both outputs sample aligned."""
    with wave.open(str(folder/"source.wav"),"rb") as src, \
            wave.open(str(folder/"voices.wav"),"wb") as voices, \
            wave.open(str(folder/"background.wav"),"wb") as background:
        if (src.getframerate(),src.getsampwidth(),src.getnchannels()) != (RATE,2,2):
            raise ValueError("Expected 44.1 kHz stereo PCM.")
        size = src.getnframes()
        for out in (voices,background):
            out.setparams((2,2,RATE,0,"NONE",""))
        hop = WINDOW-OVERLAP
        count = 1 + (max(0,size-WINDOW)+hop-1)//hop
        fade = np.linspace(0,1,OVERLAP,dtype=np.float32)[:,None]
        tail = None
        for index in range(count):
            (folder/"progress.json").write_text(json.dumps(
                dict(current=index+1,total=count,device=device)))
            src.setpos(index*hop)
            samples = np.frombuffer(src.readframes(WINDOW),dtype="<i2").reshape(-1,2).astype(np.float32)/32768
            n = len(samples)
            padded = np.pad(samples,((0,WINDOW-n),(0,0))) if n<WINDOW else samples
            vocal = predict(padded)[:n].copy()
            if vocal.shape!=samples.shape or not np.isfinite(vocal).all():
                raise RuntimeError("Invalid audio returned by the separator.")
            if tail is not None:
                vocal[:OVERLAP] = tail*(1-fade)+vocal[:OVERLAP]*fade
            end = n if index==count-1 else hop
            tail = vocal[end:].copy()
            for out,data in ((voices,vocal[:end]),(background,samples[:end]-vocal[:end])):
                out.writeframesraw(np.clip(np.rint(data*32768),-32768,32767).astype("<i2").tobytes())
        if voices.tell()!=size or background.tell()!=size:
            raise RuntimeError("The audio lengths changed during separation.")


def main():
    import torch
    from torchaudio.models import hdemucs_high

    folder = Path(sys.argv[1])
    device = select_device(sys.argv[2],torch)
    label = "CPU" if device=="cpu" else "GPU"
    torch.set_num_threads(min(8,max(1,(os.cpu_count() or 4)//2)))
    with MODEL.open("rb") as f:
        digest=hashlib.sha256()
        for block in iter(lambda:f.read(4*1024*1024),b""):
            digest.update(block)
        if digest.hexdigest()!=SHA256:
            raise RuntimeError("The Hybrid Demucs checkpoint failed verification.")
    model = hdemucs_high(sources=["drums","bass","other","vocals"])
    model.load_state_dict(torch.load(MODEL,map_location="cpu",weights_only=True))
    model.eval().to(device)

    @torch.inference_mode()
    def predict(data):
        x=torch.from_numpy(data.T.copy()).to(device)
        center=x.mean()
        scale=x.std().clamp(min=1e-5)
        stem=model(((x-center)/scale).unsqueeze(0))[0,3]
        return (stem*scale+center).T.cpu().numpy()

    split(folder,predict,label)
    (folder/"device.txt").write_text(label)


if __name__=="__main__":
    main()
