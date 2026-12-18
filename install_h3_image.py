"""Run on the ComfyUI host. Reuses the H3 video text encoder already installed."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess


REVISION = "bacff39403ac8e4a4cb6e34d5a130455b3da3bf2"
FILES = {
    "diffusion_models/minimax_h3_image_pruned_w4a8.safetensors": (
        12549794530, "517cc19b85348386f4df7c806dce80d839d0899e7cdaa3e1dbb09de964381dbb"),
    "vae/minimax_h3_image_vae_fp16.safetensors": (
        1168505312, "d80e9c2e5cfc9844869961ff5a58c9a9e52182df6bfb30b26018dd7f348721af"),
}


def install(root):
    if not all((root/folder).is_dir() for folder in ("diffusion_models","vae")):
        raise SystemExit("Pass the ComfyUI models directory containing diffusion_models and vae.")
    for name, (size, sha) in FILES.items():
        dest = root/name
        temp = dest.with_suffix(".part")
        if not dest.exists():
            have = temp.stat().st_size if temp.exists() else 0
            if shutil.disk_usage(dest.parent).free < size-have+1024**3:
                raise SystemExit(f"Insufficient free space in {dest.parent}.")
            if have < size:
                print("Downloading",name,flush=True)
                subprocess.run(["curl","--fail","--location","--retry","4","--continue-at","-",
                                "--output",str(temp),"--proto","=https",
                                f"https://huggingface.co/Comfy-Org/MiniMax-H3-Image/resolve/{REVISION}/{name}"],
                               check=True)
        path = dest if dest.exists() else temp
        with path.open("rb") as stream:
            if path.stat().st_size != size or hashlib.file_digest(stream, "sha256").hexdigest() != sha:
                raise SystemExit(f"Checksum mismatch for {path}. Inspect this file before retrying.")
        if path == temp:
            # Publish only verified files. Do not replace an existing checkpoint.
            if os.name == "nt":
                temp.rename(dest)  # Windows rename fails if dest exists.
            else:
                dest.hardlink_to(temp)
                temp.unlink()
        print("Verified", name, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", type=Path, help="ComfyUI models directory")
    install(parser.parse_args().models)
