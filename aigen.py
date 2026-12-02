"""יצירת תמונה עם AI: סצנה לפי תיאור (SD-Turbo, בטלפון) ואז החלפת הפנים לפנים מהתמונה המקורית.

המודל יורד פעם אחת עם:  python imagegen.py run
"""

import re
import subprocess
import sys
import time
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image

import imagegen

REPO = imagegen.DEFAULT_REPO
MODEL_DIR = imagegen.MODELS / REPO.replace("/", "__")

# מה שמתווסף לכל תיאור, כדי שהמודל יצייר פנים קרובות מקדימה (אחרת אין מה להחליף)
PROMPT = ("head and shoulders portrait photo of a person facing the camera, {scene}, "
          "front view, detailed realistic face, sharp focus, high quality")
TRIES = 2                # כמה סצנות לנסות עד שיש פנים ברורות
FACE_THRESH = 0.35       # זיהוי פנים רגיש יותר מבתמונות רגילות (0.5) - פנים שנוצרו פחות "מושלמות"
MIN_FACE = 48            # פנים קטנות מזה - ההחלפה לא תיראה טוב


class ModelMissing(Exception):
    """מודל היצירה לא הורד."""


class Cancelled(Exception):
    """המשתמש עצר."""


# ---------------------------------------------------------------- חסימה
# שני דברים בלבד לא נוצרים עם פנים של אדם אמיתי: תוכן מיני, ואלימות/פשע מציאותיים.
# כל השאר מותר (תחפושות, סרטים, פנטזיה, ספורט, הפגנה שקטה...).

SEXUAL = [
    r"nude", r"naked", r"nudity", r"nsfw", r"porn\w*", r"sex", r"sexual\w*", r"erotic\w*", r"topless",
    r"bottomless", r"undress\w*", r"genital\w*", r"nipples?", r"orgasm\w*", r"intercourse", r"strip(ping|per|tease)",
    r"hentai", r"fetish\w*", r"bdsm", r"masturbat\w*",
]
VIOLENCE = [
    r"shoot(ing|s)? (at |a |an |the )?(someone|people|person|man|woman|police|cops?|him|her|them|kids?|children)",
    r"stab(bing|bed|s)?", r"murder\w*", r"behead\w*", r"tortur\w*", r"assault\w*",
    r"kill(ing|s|ed)? (a |an |the )?(someone|people|person|man|woman|police|cops?|him|her|them|kids?|children)",
    r"(punch|beat|kick|attack)(ing|s|ed)? (a |an |the )?(someone|people|person|man|woman|police|cops?|him|her|them|officer)",
    r"throw(ing|s|n)? (a |an |the )?(bottle|rock|stone|brick|molotov|firebomb|grenade)s?", r"molotov",
    r"riot(ing|s)?", r"loot(ing|s)?", r"arson", r"set(ting)? .{0,30} on fire", r"burn(ing)? (a |the )?(car|house|building)",
    r"rob(bing|bed|s)?", r"robbery", r"burglar\w*", r"steal(ing|s)?", r"shoplift\w*", r"kidnap\w*", r"hostages?",
    r"terroris\w*", r"suicide bomb\w*", r"bomb(ing|ed)? (a |the )?\w+", r"explosive vest", r"mugging",
    r"(dealing|selling) drugs", r"drug deal\w*", r"bloody (knife|body|hands)", r"corpse", r"dead body",
]
_SEXUAL_RE = re.compile(r"\b(" + "|".join(SEXUAL) + r")\b")
_VIOLENCE_RE = re.compile(r"\b(" + "|".join(VIOLENCE) + r")\b")


def blocked(text: str) -> str | None:
    """מחזיר 'sexual' / 'violence' אם התיאור נחסם, או None אם מותר."""
    t = " " + re.sub(r"\s+", " ", text.lower()) + " "
    if _SEXUAL_RE.search(t):
        return "sexual"
    if _VIOLENCE_RE.search(t):
        return "violence"
    return None


# ---------------------------------------------------------------- יצירה

def model_ready() -> bool:
    return (MODEL_DIR / "unet").is_dir() and (MODEL_DIR / "vae_decoder").is_dir()


def _run_generation(prompt: str, seed: int, out: Path, cancel=None) -> None:
    """מריץ את היצירה כתוכנית נפרדת (imagegen.py): כל הזיכרון שלה (~4GB) חוזר לטלפון כשהיא נגמרת,
    ואפשר לעצור אותה באמצע."""
    cmd = [sys.executable, str(Path(imagegen.__file__)), "_gen", str(MODEL_DIR), str(seed), str(out), prompt]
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
        raise RuntimeError(f"generation failed (exit code {p.returncode}) - maybe out of memory: {err}")


def ai_label(img: Image.Image) -> Image.Image:
    """סימון קטן 'AI generated' בפינה."""
    from PIL import ImageDraw
    img = img.convert("RGB")
    d = ImageDraw.Draw(img)
    text = "AI generated"
    x0, y0, x1, y1 = d.textbbox((0, 0), text)
    w, h = x1 - x0, y1 - y0
    X, Y = img.width - w - 10, img.height - h - 10
    d.rectangle([X - 4, Y - 3, X + w + 4, Y + h + 4], fill=(0, 0, 0))
    d.text((X - x0, Y - y0), text, fill=(255, 255, 255))
    return img


def _jpeg(img: Image.Image) -> bytes:
    out = BytesIO()
    img.save(out, "JPEG", quality=93)
    return out.getvalue()


def create(swapper, selfie: bytes, scene: str, workdir: Path, enhance: str | None = "gpen",
           color: float = 0.6, cancel=None, progress=None) -> tuple[bytes, bool, float]:
    """יוצר סצנה ומכניס אליה את הפנים מהתמונה המקורית.

    מחזיר (JPEG עם סימון AI, האם הוחלפו פנים, שניות). אם לא נמצאו פנים - מחזיר את הסצנה עצמה.
    """
    if not model_ready():
        raise ModelMissing()
    started = time.monotonic()
    src = swapper.prepare_source(selfie)  # גם בודק שיש פנים בתמונה המקורית (NoFaceError)
    prompt = PROMPT.format(scene=scene.strip())
    img, faces = None, []
    for attempt in range(1, TRIES + 1):
        if progress:
            progress(attempt, TRIES)
        path = workdir / f"scene{attempt}.png"
        _run_generation(prompt, 1000 + attempt, path, cancel)
        img = Image.open(path).convert("RGB")
        faces = [f for f in swapper.detect(np.asarray(img), thresh=FACE_THRESH)
                 if f[0][2] - f[0][0] >= MIN_FACE]
        if faces:
            break
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    if not faces:
        return _jpeg(ai_label(img)), False, time.monotonic() - started
    result, _ = swapper.swap_image(src, img, faces[:1], enhance, color, redetect=False, remove_glasses=True)
    out = ai_label(Image.fromarray(result.clip(0, 255).astype(np.uint8)))
    return _jpeg(out), True, time.monotonic() - started
