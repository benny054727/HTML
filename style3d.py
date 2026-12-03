"""תמונה -> אותה תמונה בסגנון 3D (SD-Turbo img2img, בטלפון): אותו אדם, רקע, מסגור וגודל.

מודל SD-Turbo (python imagegen.py run). בפעם הראשונה מוריד עוד חלק קטן שלו (vae_encoder, ~100MB).
"""

import subprocess
import sys
import time
from io import BytesIO
from pathlib import Path

from PIL import Image

import aigen
import imagegen

DEFAULT_STRENGTH = 0.45   # כמה לצייר מחדש: נמוך = דומה יותר לתמונה, גבוה = יותר 3D
MIN_STRENGTH, MAX_STRENGTH, STEP = 0.25, 0.75, 0.1


class Cancelled(Exception):
    """המשתמש עצר."""


def model_ready() -> bool:
    return aigen.model_ready()


def needs_download() -> bool:
    """האם בפעם הזאת יורד עוד חלק של המודל (רק בפעם הראשונה)."""
    return not (aigen.MODEL_DIR / "vae_encoder").is_dir()


def clamp(strength: float) -> float:
    return round(min(max(strength, MIN_STRENGTH), MAX_STRENGTH), 2)


def make(photo: bytes, workdir: Path, strength: float = DEFAULT_STRENGTH, cancel=None) -> tuple[bytes, float]:
    """מחזיר (JPEG בסגנון 3D עם סימון AI, שניות). רץ כתוכנית נפרדת - כל הזיכרון חוזר לטלפון בסוף."""
    if not model_ready():
        raise aigen.ModelMissing()
    started = time.monotonic()
    src, out = workdir / "in.jpg", workdir / "out3d.png"
    src.write_bytes(photo)
    cmd = [sys.executable, str(Path(imagegen.__file__)), "_3d", str(aigen.MODEL_DIR), str(src), str(out),
           str(clamp(strength))]
    p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    while p.poll() is None:
        try:
            p.wait(0.5)
        except subprocess.TimeoutExpired:
            pass
        if cancel is not None and cancel.is_set() and p.poll() is None:
            p.terminate()
            p.wait()
            raise Cancelled()
    if p.returncode != 0 or not out.exists():
        err = p.stderr.read().decode(errors="replace")[-300:]
        raise RuntimeError(f"3d failed (exit code {p.returncode}) - maybe out of memory: {err}")
    img = aigen.ai_label(Image.open(out).convert("RGB"))
    buf = BytesIO()
    img.save(buf, "JPEG", quality=93)
    return buf.getvalue(), time.monotonic() - started
