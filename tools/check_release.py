"""Check staged Git blobs, or check an extracted distribution with --folder."""
import argparse
import hashlib
import re
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
DEMO = {
    "static/horizon/01.jpg": "4a24b1e2f7e769072a4db72dd61329b012f61ca00726e46d10bb827d7ad7b4cf",
    "static/horizon/02.jpg": "37590fba6a504065edd6b8e12512b003304d6138c593ad2c4c0d1b5f26f7c5d7",
    "static/horizon/03.jpg": "c022dd19f247dd384bd3352a205295690c0113adc472b86ae87fe1effbd6b7eb",
    "static/horizon/04.jpg": "c2da71e6d1f63eebd0ab09f14beaefb4af7d557e2100842a722b0cdd50aff26b",
    "static/horizon/Horizon.mp3": "febf57a88f1a5b6c8c30f42b863502ea39998aa189cd072bac4b4934ee076e92"
}
CHECKS = {
    "private network address": r"\b(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01]))(?:\.\d{1,3}){2}\b",
    "local path": r"(?<!\w)[A-Z]:[\\/]|/(?:Users|home)/[\w.-]+/",
    "key block": r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----",
    "token": r"\b(?:gh[pousr]_|github_pat_|hf_|sk-|xox[baprs]-|AKIA|ASIA)[a-zA-Z0-9._-]{16,}",
    "URL credentials": r"https?://[^\s/@]+:[^\s/@]+@",
    "email address": r"[\w.+-]+@[\w.-]+\.[a-z]{2,}",
    "assigned credential": r"""(?:api[_-]?key|password|access_token|client_secret)["']?\s*[:=]\s*["'][^"'\r\n]{14,}["']""",
}


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", action="store_true", help="check all distribution files without Git")
    args = parser.parse_args()
    if args.folder:
        files = {p.relative_to(ROOT).as_posix(): p for p in ROOT.rglob("*")
                 if ".git" not in p.relative_to(ROOT).parts and (p.is_file() or p.is_symlink())}
        if any(p.is_symlink() or not p.resolve().is_relative_to(ROOT) for p in files.values()):
            sys.exit("Unapproved file link")
        def read(name):
            return files[name].read_bytes()
    else:
        files = {}
        for entry in git("ls-files", "--stage", "-z").split(b"\0"):
            if not entry:
                continue
            meta, path = entry.split(b"\t", 1)
            mode, obj, stage = meta.split()
            if mode not in (b"100644", b"100755") or stage != b"0":
                sys.exit("Unapproved Git entry or unresolved merge")
            files[path.decode()] = obj.decode()
        def read(name):
            return git("cat-file", "blob", files[name])
    if ".gitignore" not in files:
        sys.exit("Missing release allowlist")
    allowed = {line[2:] for line in read(".gitignore").decode().splitlines()
               if line.startswith("!/") and not line.endswith("/")}
    if allowed != set(files):
        sys.exit(f"Review files missing from the release or allowlist: {sorted(allowed ^ set(files))}")
    failed = False
    for name in sorted(files):
        data = read(name)
        if name in DEMO:
            if hashlib.sha256(data).hexdigest() != DEMO[name]:
                print(name, "unapproved demo media")
                failed = True
            continue
        if b"\0" in data:
            sys.exit(f"Unexpected binary file: {name}")
        for number, line in enumerate(data.decode("utf-8").splitlines(), 1):
            for kind, pattern in CHECKS.items():
                if kind == "email address" and name.startswith("vendor/") and name.endswith("LICENSE"):
                    continue
                if re.search(pattern, line, re.I):
                    print(f"{name}:{number} {kind}")
                    failed = True
    if failed:
        sys.exit("Review findings before publication.")
    print(f"Release checks passed for {len(files)} files. Review the content and Git history separately.")


if __name__ == "__main__":
    main()
