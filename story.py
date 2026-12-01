"""סיפור בסרטון: כמה תמונות, לכל אחת שורת כיתוב -> סרטון אנכי עם זום איטי, מעברים ומוזיקה (רשות)."""

import re
import subprocess
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps, features

W, H = 720, 1280          # אנכי 9:16
FPS = 25
SECONDS = 5               # כמה זמן כל תמונה
FADE = 0.5                # מעבר בין תמונות (שניות)
MAX_PHOTOS = 20
ZOOM_SRC = 1.25           # התמונה מוכנה גדולה יותר, כדי שהזום יהיה חלק
FONT = Path(__file__).parent / "fonts" / "Rubik.ttf"
FONT_SIZE = 46
MAX_LINES = 4


class Cancelled(Exception):
    """המשתמש עצר."""


# ---------- עברית מימין לשמאל ----------
# אם ל-Pillow יש raqm - הוא מסדר עברית לבד. אחרת (למשל ב-Termux) מסדרים בעצמנו.

HAS_RAQM = features.check("raqm")
_LTR_RUN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9:.,/'@#%+\-]*[A-Za-z0-9])?")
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


def caption_overlay(text: str, basic: bool = False) -> Image.Image:
    """שכבה שקופה בגודל הסרטון, עם הכיתוב בתחתית על רקע כהה."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    text = " ".join(text.split())
    if not text:
        return img
    font = _font(basic=basic)
    d = ImageDraw.Draw(img)
    lines = _wrap(text, font, W - 120, d)
    rtl = any("֐" <= c <= "׿" for c in text)
    line_h = int(FONT_SIZE * 1.35)
    box_h = line_h * len(lines) + 40
    top = H - 170 - box_h
    d.rounded_rectangle([30, top, W - 30, top + box_h], radius=24, fill=(0, 0, 0, 150))
    for i, line in enumerate(lines):
        y = top + 20 + i * line_h
        if rtl and (basic or not HAS_RAQM):
            d.text((W // 2, y), visual_rtl(line), font=font, fill="white", anchor="ma")
        elif rtl:
            d.text((W // 2, y), line, font=font, fill="white", anchor="ma", direction="rtl")
        else:
            d.text((W // 2, y), line, font=font, fill="white", anchor="ma")
    return img


# ---------- תמונה -> שקופית אנכית ----------

def slide(data: bytes) -> Image.Image:
    """התמונה במרכז, והרקע מאחוריה - אותה תמונה מטושטשת (בלי פסים שחורים)."""
    sw, sh = int(W * ZOOM_SRC), int(H * ZOOM_SRC)
    img = ImageOps.exif_transpose(Image.open(BytesIO(data))).convert("RGB")
    bg = ImageOps.fit(img, (sw, sh)).filter(ImageFilter.GaussianBlur(40))
    bg = Image.blend(bg, Image.new("RGB", bg.size, (0, 0, 0)), 0.45)
    fg = ImageOps.contain(img, (sw, sh), Image.LANCZOS)
    bg.paste(fg, ((sw - fg.width) // 2, (sh - fg.height) // 2))
    return bg


# ---------- הסרטון ----------

def make_story(items: list[tuple[bytes, str]], out: Path, workdir: Path, music: Path | None = None,
               seconds: float = SECONDS, progress=None, cancel=None) -> float:
    """items: [(תמונה, כיתוב), ...]. מחזיר את אורך הסרטון בשניות."""
    if not items:
        raise ValueError("no photos")
    items = items[:MAX_PHOTOS]
    n = len(items)
    frames = int(seconds * FPS)
    total = n * seconds - (n - 1) * FADE

    args = ["ffmpeg", "-v", "error", "-y"]
    for i, (data, text) in enumerate(items):
        slide(data).save(workdir / f"slide{i}.jpg", quality=92)
        caption_overlay(text).save(workdir / f"cap{i}.png")
        args += ["-i", str(workdir / f"slide{i}.jpg"),
                 "-loop", "1", "-framerate", str(FPS), "-t", str(seconds), "-i", str(workdir / f"cap{i}.png")]
    if music:
        args += ["-stream_loop", "-1", "-i", str(music)]

    parts = []
    for i in range(n):
        zoom_in = i % 2 == 0  # מתחלפים: זום פנימה / החוצה
        z = "min(1+0.0008*on,1.1)" if zoom_in else "max(1.1-0.0008*on,1)"
        parts.append(
            f"[{2 * i}:v]zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={FPS},"
            f"setsar=1[z{i}];"
            f"[z{i}][{2 * i + 1}:v]overlay=0:0,format=yuv420p,trim=duration={seconds},setpts=PTS-STARTPTS[v{i}]")
    last = "v0"
    for i in range(1, n):
        parts.append(f"[{last}][v{i}]xfade=transition=fade:duration={FADE}:offset={i * (seconds - FADE):.3f}[x{i}]")
        last = f"x{i}"
    parts.append(f"[{last}]fade=t=in:st=0:d=0.4,fade=t=out:st={max(total - 0.6, 0):.3f}:d=0.6[vout]")
    if music:
        parts.append(f"[{2 * n}:a]atrim=duration={total:.3f},afade=t=out:st={max(total - 1.5, 0):.3f}:d=1.5[aout]")
    args += ["-filter_complex", ";".join(parts), "-map", "[vout]"]
    if music:
        args += ["-map", "[aout]", "-c:a", "aac", "-b:a", "128k"]
    args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-r", str(FPS),
             "-t", f"{total:.3f}", "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", str(out)]

    try:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except FileNotFoundError:
        raise RuntimeError("ffmpeg is not installed (pkg install ffmpeg)") from None
    try:
        for line in proc.stdout:  # ffmpeg מדווח כמה זמן מהסרטון כבר נוצר
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            if line.startswith("out_time_us=") and progress:
                try:
                    progress(min(int(line.split("=")[1]) / 1e6 / total, 1.0))
                except ValueError:
                    pass
        err = proc.stderr.read()
        if proc.wait() != 0:
            raise RuntimeError(f"ffmpeg failed: {err[-400:]}")
    except BaseException:
        if proc.poll() is None:
            proc.kill()
        proc.wait()  # בלי זה נשאר תהליך "זומבי"
        out.unlink(missing_ok=True)
        raise
    return total
