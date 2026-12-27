"""Download the person matting model for the "Person Cutout" effect.

    .venv\\Scripts\\python.exe tools\\get_matting_model.py

Robust Video Matting (Lin et al.) is GPL-3.0 licensed and therefore not part of Lumina: the file goes to
%APPDATA%\\Lumina\\models, where both the source version and Lumina.exe look for it. On a PC without Python
copy the file into that folder by hand.
"""

import hashlib
import os
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lumina.ai.matting import MODEL_NAME, model_folder  # noqa: E402

URL = f"https://github.com/PeterL1n/RobustVideoMatting/releases/download/v1.0.0/{MODEL_NAME}"
SHA256 = "6a0d5ce6cc17702613be548559879b4521ed424cfe14ddc48d1acaa44d616f64"


def main() -> int:
    target = model_folder() / MODEL_NAME
    if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == SHA256:
        print(f"Already installed: {target}")
        return 0
    print(f"Downloading {URL}")
    with urllib.request.urlopen(URL, timeout=60) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != SHA256:
        print("Checksum mismatch, file not saved.")
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_suffix(".part")
    part.write_bytes(data)
    os.replace(part, target)
    print(f"Saved {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
