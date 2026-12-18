"""Install the pinned Lure model files only. No third-party code is downloaded."""
import hashlib
from pathlib import Path
from studio_paths import DATA
import shutil
import subprocess
import sys

ROOT = DATA/"voice_data"/"models"
REVISION = "9e6bc57acde4e3c9f3ccfe46697d8d5abafacbc8"
URL = "https://huggingface.co/Tesslate/Lure-TTS-0.6B/resolve/"+REVISION+"/"
WEIGHTS = {
    "model.safetensors": "c622a133b4da4641d4313c6277ed610abb9f24b7a6b7537bda3a9ed004b9a858",
    "speech_tokenizer/model.safetensors": "836b7b357f5ea43e889936a3709af68dfe3751881acefe4ecf0dbd30ba571258",
}
FILES = ["config.json", "generation_config.json", "merges.txt", "preprocessor_config.json",
         "tokenizer_config.json", "vocab.json", "speech_tokenizer/config.json",
         "speech_tokenizer/configuration.json", "speech_tokenizer/preprocessor_config.json"]


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def install():
    for name in [*WEIGHTS, *FILES]:
        dest = ROOT/"Lure-TTS-0.6B"/name
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists() and (name not in WEIGHTS or digest(dest) == WEIGHTS[name]):
            continue
        temp = dest.with_suffix(dest.suffix+".part")
        base = ROOT/"Qwen3-TTS-12Hz-0.6B-Base"/name
        print("Preparing", name, flush=True)
        if name.startswith("speech_tokenizer/") and name in WEIGHTS and base.exists() and digest(base)==WEIGHTS[name]:
            shutil.copyfile(base, temp)
        else:
            subprocess.run(["curl", "--fail", "--silent", "--show-error", "--location",
                            "--proto", "=https", "--retry", "3", "--connect-timeout", "30",
                            "--output", str(temp), URL+name], check=True)
        if not temp.stat().st_size or (name in WEIGHTS and digest(temp) != WEIGHTS[name]):
            raise RuntimeError(f"Verification failed for {name}")
        temp.replace(dest)
    print("Lure-TTS-0.6B ready")


def presets():
    """Create reusable synthetic reference clips from the built-in English voices."""
    import os
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    import torch
    import soundfile as sf
    from qwen_tts import Qwen3TTSModel
    from voice_worker import select_device

    out = ROOT.parent/"roleplay"
    out.mkdir(exist_ok=True)
    names = [name for name in ("Ryan","Serena","Aiden","Vivian")
             if not (out/(name+".wav")).exists()]
    if not names:
        return
    device = select_device("auto", torch)
    dtype = torch.float32 if device=="cpu" else (
        torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16)
    model = Qwen3TTSModel.from_pretrained(str(ROOT/"Qwen3-TTS-12Hz-0.6B-CustomVoice"),
        device_map=device, dtype=dtype, attn_implementation="sdpa", local_files_only=True)
    line = "We have a little time before the train arrives. Let's take a walk down to the river."
    with torch.inference_mode():
        for name in names:
            waves, sr = model.generate_custom_voice(text=line, speaker=name, language="English",
                                                    max_new_tokens=160)
            seconds = len(waves[0])/sr
            print(name, seconds, flush=True)
            if not 3 <= seconds <= 12:
                raise RuntimeError("Unexpected preset duration. Retry with --presets.")
            (out/(name+".txt")).write_text(line, encoding="utf-8")
            sf.write(str(out/(name+".wav")), waves[0], sr, subtype="PCM_16")


if __name__ == "__main__":
    if "--presets" in sys.argv:
        presets()
    else:
        install()
