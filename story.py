"""סיפור בסרטון: כמה תמונות, לכל אחת שורת כיתוב -> סרטון אנכי עם זום איטי, מעברים ומוזיקה (רשות)."""

import re
import subprocess
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps, features

W, H = 720, 1280          # אנכי 9:16
BAR_H = 320               # פס הכיתוב השחור בתחתית (רבע מהגובה)
IMG_H = H - BAR_H         # אזור התמונה מעליו
FPS = 25
SECONDS = 5               # כמה זמן כל תמונה
FADE = 0.5                # מעבר בין תמונות (שניות)
MAX_PHOTOS = 20
ZOOM_SRC = 1.25           # התמונה מוכנה גדולה יותר, כדי שהזום לא יאבד חדות
FONT = Path(__file__).parent / "fonts" / "Rubik.ttf"
FONT_SIZE = 46
MAX_LINES = 4


class Cancelled(Exception):
    """המשתמש עצר."""


# ---------- עברית מימין לשמאל ----------
# אם ל-Pillow יש raqm - הוא מסדר עברית לבד. אחרת (למשל ב-Termux) מסדרים בעצמנו.

HAS_RAQM = features.check("raqm")
_LTR_WORD = r"[A-Za-z0-9](?:[A-Za-z0-9:.,/'@#%+\-]*[A-Za-z0-9])?"
_LTR_RUN = re.compile(_LTR_WORD + r"(?:[ ,.!?:;'\-]+" + _LTR_WORD + r")*")  # כמה מילים באנגלית ברצף נשארות יחד
_MIRROR = str.maketrans("()[]{}<>", ")(][}{><")


def visual_rtl(text: str) -> str:
    """הופך שורה בעברית לסדר "ויזואלי" (משמאל לימין), ומשאיר מילים באנגלית ומספרים כמו שהם."""
    units, pos = [], 0
    for m in _LTR_RUN.finditer(text):
        units.extend(ch.translate(_MIRROR) for ch in text[pos:m.start()])
        units.append(m.group(0))  # מילה באנגלית / מספר - נשאר בסדר הרגיל
        pos = m.end()
    units.extend(ch.translate(_MIRROR) for ch in text[pos:])
    return "".join(reversed(units))


def _font(size: int = FONT_SIZE, basic: bool = False) -> ImageFont.FreeTypeFont:
    layout = ImageFont.Layout.BASIC if (basic or not HAS_RAQM) else ImageFont.Layout.RAQM
    f = ImageFont.truetype(str(FONT), size, layout_engine=layout)
    try:
        f.set_variation_by_name("Bold")
    except Exception:
        pass
    return f


def _wrap(text: str, font, max_w: int, draw) -> list[str]:
    """מפרק טקסט לשורות שנכנסות ברוחב (לפי מילים)."""
    lines, cur = [], ""
    for word in text.split():
        test = f"{cur} {word}".strip()
        if draw.textlength(test, font=font) <= max_w or not cur:
            cur = test
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    if len(lines) > MAX_LINES:
        lines = lines[:MAX_LINES]
        lines[-1] = lines[-1].rstrip(".,") + "..."
    return lines


def caption_bar(text: str, basic: bool = False) -> Image.Image:
    """פס שחור בתחתית הסרטון, עם הכיתוב בלבן במרכזו (לא מכסה את התמונה)."""
    img = Image.new("RGB", (W, BAR_H), (0, 0, 0))
    text = " ".join(text.split())
    if not text:
        return img
    font = _font(basic=basic)
    d = ImageDraw.Draw(img)
    lines = _wrap(text, font, W - 80, d)
    rtl = any("\u0590" <= c <= "\u05ff" for c in text)
    line_h = int(FONT_SIZE * 1.35)
    top = (BAR_H - line_h * len(lines)) // 2 + 4  # ממורכז אנכית בפס
    for i, line in enumerate(lines):
        y = top + i * line_h
        if rtl and (basic or not HAS_RAQM):
            d.text((W // 2, y), visual_rtl(line), font=font, fill="white", anchor="ma")
        elif rtl:
            d.text((W // 2, y), line, font=font, fill="white", anchor="ma", direction="rtl")
        else:
            d.text((W // 2, y), line, font=font, fill="white", anchor="ma")
    return img


# ---------- תמונה -> שקופית אנכית ----------

def slide(data: bytes) -> Image.Image:
    """התמונה במרכז אזור התמונה, והרקע מאחוריה - אותה תמונה מטושטשת (בלי פסים שחורים)."""
    sw, sh = int(W * ZOOM_SRC), int(IMG_H * ZOOM_SRC)
    img = ImageOps.exif_transpose(Image.open(BytesIO(data))).convert("RGB")
    bg = ImageOps.fit(img, (sw, sh)).filter(ImageFilter.GaussianBlur(40))
    bg = Image.blend(bg, Image.new("RGB", bg.size, (0, 0, 0)), 0.45)
    fg = ImageOps.contain(img, (sw, sh), Image.LANCZOS)
    bg.paste(fg, ((sw - fg.width) // 2, (sh - fg.height) // 2))
    return bg


# ---------- הסרטון ----------
# כל פריים מצויר כאן ב-Python: הזום זז בשברי פיקסל, אז התנועה חלקה (ה-zoompan של ffmpeg קופץ בפיקסלים שלמים
# וזה נראה כמו רעידות). ffmpeg רק מקודד את הפריימים ומוסיף מוזיקה.

ZOOM = 0.08  # כמה זום לאורך כל תמונה (8%)


def _frame(src: Image.Image, t: float, zoom_in: bool) -> Image.Image:
    """פריים אחד של "זום איטי": t בין 0 ל-1 לאורך התמונה."""
    t = t * t * (3 - 2 * t)  # התחלה וסוף רכים
    z = 1 + ZOOM * (t if zoom_in else 1 - t)
    sw, sh = src.size
    cw, ch = sw / ZOOM_SRC / z * ZOOM_SRC, sh / ZOOM_SRC / z * ZOOM_SRC  # גודל האזור שרואים (בפיקסלי המקור)
    x0, y0 = (sw - cw) / 2, (sh - ch) / 2
    # מיפוי אפיני מפריים היעד (W x H) לאזור במקור - עם שברי פיקסל
    return src.transform((W, IMG_H), Image.AFFINE, (cw / W, 0, x0, 0, ch / IMG_H, y0), resample=Image.BILINEAR)


def make_story(items: list[tuple[bytes, str]], out: Path, workdir: Path, music: Path | None = None,
               seconds: float = SECONDS, progress=None, cancel=None) -> float:
    """items: [(תמונה, כיתוב), ...]. מחזיר את אורך הסרטון בשניות."""
    if not items:
        raise ValueError("no photos")
    items = items[:MAX_PHOTOS]
    n = len(items)
    per = int(round(seconds * FPS))        # פריימים לכל תמונה
    fade = int(round(FADE * FPS))          # פריימים של מעבר
    total_frames = n * per - (n - 1) * fade
    total = total_frames / FPS

    srcs = [slide(data) for data, _ in items]
    bars = [caption_bar(text) for _, text in items]

    def render(i: int, k: int) -> Image.Image:
        """פריים k (0..per-1) של תמונה i: התמונה למעלה (עם זום), ופס הכיתוב קבוע למטה."""
        frame = Image.new("RGB", (W, H))
        frame.paste(_frame(srcs[i], k / max(per - 1, 1), zoom_in=(i % 2 == 0)), (0, 0))
        frame.paste(bars[i], (0, IMG_H))
        return frame

    args = ["ffmpeg", "-v", "error", "-y",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-"]
    if music:
        args += ["-stream_loop", "-1", "-i", str(music)]
    vf = f"fade=t=in:st=0:d=0.4,fade=t=out:st={max(total - 0.6, 0):.3f}:d=0.6"
    args += ["-vf", vf, "-map", "0:v"]
    if music:
        args += ["-map", "1:a", "-af", f"atrim=duration={total:.3f},afade=t=out:st={max(total - 1.5, 0):.3f}:d=1.5",
                 "-c:a", "aac", "-b:a", "128k"]
    args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
             "-t", f"{total:.3f}", "-movflags", "+faststart", str(out)]

    try:
        proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    except FileNotFoundError:
        raise RuntimeError("ffmpeg is not installed (pkg install ffmpeg)") from None
    done = 0
    try:
        for i in range(n):
            start = fade if i > 0 else 0  # הפריימים הראשונים כבר צוירו בתוך המעבר מהתמונה הקודמת
            end = per - fade if i < n - 1 else per
            for k in range(start, per):
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                if k < end:
                    frame = render(i, k)
                else:  # מעבר רך: מערבבים עם תחילת התמונה הבאה
                    a = (k - end + 1) / (fade + 1)
                    frame = Image.blend(render(i, k), render(i + 1, k - end), a)
                proc.stdin.write(frame.tobytes())
                done += 1
                if progress and done % 10 == 0:
                    progress(done / total_frames)
        proc.stdin.close()
        err = proc.stderr.read().decode(errors="replace")
        if proc.wait() != 0:
            raise RuntimeError(f"ffmpeg failed: {err[-400:]}")
    except BaseException:
        if proc.poll() is None:
            proc.kill()
        proc.wait()  # בלי זה נשאר תהליך "זומבי"
        out.unlink(missing_ok=True)
        raise
    return total
