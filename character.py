"""דמות AI: יוצר דיוקן ריאליסטי של אדם שלא קיים, לפי תיאור (הכל בטלפון).

שלבים:
1. Realistic Vision (4 צעדים) יוצר תמונה לאורך, כמו צילום, 512x768 (אם עוד לא הורד: Dreamshaper, הישן)
2. Real-ESRGAN מגדיל פי 2 (1024x1536), אם המודל הורד
3. GPEN מחדד את הפנים (עיניים, עור, שיער), אם המודל הורד

המודל יורד פעם אחת (~2GB) עם:  python imagegen.py char
"""

import re
import subprocess
import sys
import time
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image

import aigen
import imagegen

ROOT = imagegen.MODELS / imagegen.CHAR_REPO.replace("/", "__")          # ריאליסטי (כמו צילום)
OLD_ROOT = imagegen.MODELS / imagegen.CHAR_OLD_REPO.replace("/", "__")  # הראשון (יותר ציורי)
WIDTH, HEIGHT = 512, 768
# ברירת מחדל: צילום רחוק - רואים את כל הגוף, את מה שסביב ואת הפעולה
PROMPT_FULL = ("RAW candid photo, {scene}, full body shot, wide shot, entire person visible from head to feet, "
               "natural light, sharp focus, detailed face, natural skin texture, DSLR, film grain, fully clothed")
# דיוקן מקרוב - רק כשמבקשים (portrait / close-up / face...)
PROMPT_CLOSE = ("RAW photo, {scene}, portrait photograph, natural skin texture with pores, detailed eyes, "
                "sharp focus, soft natural light, shallow depth of field, 85mm lens, DSLR, film grain, fully clothed")
HEBREW_CLOSE = re.compile(r"דיוקן|מקרוב|תקריב|פנים")
CLOSE_WORDS = re.compile(r"\b(portraits?|close[- ]?ups?|up close|closely|headshots?|faces?|selfies?)\b", re.I)
UPSCALER = "real_esrgan_x2.onnx"
DETAIL = 0.3  # כמה מהתמונה המקורית (מוגדלת רגיל) מחזירים אחרי ההגדלה - שהבגדים והרקע לא ייראו "מרוחים"
TILE, PAD = 256, 32  # ההגדלה נעשית בחלקים קטנים - חוסך זיכרון
MAX_FACES = 3


class Cancelled(Exception):
    """המשתמש עצר."""


def _ready(root: Path) -> bool:
    return (root / "unet").is_dir() and (root / "vae_decoder").is_dir()


def pick_root() -> Path:
    """המודל הריאליסטי אם הורד, אחרת הישן."""
    return ROOT if _ready(ROOT) or not _ready(OLD_ROOT) else OLD_ROOT


def model_ready(root: Path | None = None) -> bool:
    return _ready(root or pick_root())


def _generate(root: Path, prompt: str, seed: int, out: Path, cancel=None) -> None:
    """רץ כתוכנית נפרדת: כל הזיכרון של היצירה חוזר לטלפון כשהיא נגמרת, ואפשר לעצור באמצע."""
    cmd = [sys.executable, str(Path(imagegen.__file__)), "_gen2", str(root), str(seed), str(out), str(WIDTH),
           str(HEIGHT), prompt]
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
        raise RuntimeError(f"character generation failed (exit code {p.returncode}) - maybe out of memory: {err}")


def prompt_for(scene: str) -> str:
    """צילום רחוק, או דיוקן אם ביקשו מקרוב."""
    template = PROMPT_CLOSE if CLOSE_WORDS.search(scene) else PROMPT_FULL
    return template.format(scene=scene.strip())


def upscale(img: Image.Image, model_path: Path, cancel=None) -> Image.Image:
    """הגדלה פי 2 עם Real-ESRGAN, בחלקים של 256 (עם שוליים, כדי שלא יראו תפרים)."""
    import onnxruntime as ort
    sess = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
    name = sess.get_inputs()[0].name
    src = np.asarray(img.convert("RGB"), np.float32) / 255.0
    h, w, _ = src.shape
    padded = np.pad(src, ((PAD, PAD), (PAD, PAD), (0, 0)), mode="reflect")
    out = np.zeros((h * 2, w * 2, 3), np.float32)
    for y in range(0, h, TILE):
        for x in range(0, w, TILE):
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            th, tw = min(TILE, h - y), min(TILE, w - x)
            tile = padded[y:y + th + 2 * PAD, x:x + tw + 2 * PAD].transpose(2, 0, 1)[None]
            res = sess.run(None, {name: tile})[0][0].transpose(1, 2, 0)
            out[y * 2:(y + th) * 2, x * 2:(x + tw) * 2] = res[2 * PAD:2 * (PAD + th), 2 * PAD:2 * (PAD + tw)]
    plain = np.asarray(img.convert("RGB").resize((w * 2, h * 2), Image.LANCZOS), np.float32) / 255.0
    out = (1 - DETAIL) * out + DETAIL * plain
    return Image.fromarray((out.clip(0, 1) * 255).round().astype(np.uint8))


def enhance_faces(swapper, img: Image.Image) -> Image.Image:
    """מחדד את הפנים הגדולות בתמונה עם GPEN (אם המודל הורד)."""
    model = swapper.enhancer("gpen")
    if model is None:
        return img
    arr = np.asarray(img, np.float32)
    faces = sorted(swapper.detect(np.asarray(img)), key=lambda f: -(f[0][2] - f[0][0]))[:MAX_FACES]
    for _, kps, _ in faces:
        arr = swapper._enhance_one(arr, kps, model)
    return Image.fromarray(arr.clip(0, 255).astype(np.uint8))


def load_swapper_if_possible():
    """בשביל הטרמינל: מודלי הפנים (לחידוד), או None אם לא הורדו."""
    try:
        import faceswap
        return faceswap.FaceSwapper()
    except Exception:
        return None


def make(swapper, scene: str, workdir: Path, seed: int, cancel=None, root: Path | None = None) -> tuple[bytes, float]:
    """מחזיר (JPEG עם סימון AI, שניות). swapper=None: בלי חידוד פנים (אם אין מודלי פנים)."""
    root = root or pick_root()
    if not model_ready(root):
        raise aigen.ModelMissing()
    started = time.monotonic()
    raw = workdir / f"char_{seed}.png"
    _generate(root, prompt_for(scene), seed, raw, cancel)
    img = Image.open(raw).convert("RGB")
    models_dir = swapper._models_dir if swapper is not None else Path(__file__).parent / "models"
    if (models_dir / UPSCALER).is_file():
        img = upscale(img, models_dir / UPSCALER, cancel)
    if swapper is not None:
        img = enhance_faces(swapper, img)
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    buf = BytesIO()
    aigen.ai_label(img).save(buf, "JPEG", quality=93)
    return buf.getvalue(), time.monotonic() - started
