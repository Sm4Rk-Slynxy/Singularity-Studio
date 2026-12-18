"""Private runtime files belong outside the distribution."""
import os
from pathlib import Path

DATA = Path(os.getenv("STUDIO_DATA_DIR") or Path.home()/".singularity-studio").expanduser().resolve()
if DATA.is_relative_to(Path(__file__).resolve().parent):
    raise RuntimeError("Choose STUDIO_DATA_DIR outside the source tree.")
DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
