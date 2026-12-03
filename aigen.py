"""כלים משותפים ליצירה עם AI (תמונה ל-3D, דמות AI): חסימת תיאורים, סימון 'AI generated', המודל של 3D.

מודל ה-3D (SD-Turbo) יורד פעם אחת עם:  python imagegen.py run
"""

import re

from PIL import Image

import imagegen

REPO = imagegen.DEFAULT_REPO
MODEL_DIR = imagegen.MODELS / REPO.replace("/", "__")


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


# ---------------------------------------------------------------- מודל ה-3D וסימון

def model_ready() -> bool:
    return (MODEL_DIR / "unet").is_dir() and (MODEL_DIR / "vae_decoder").is_dir()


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
