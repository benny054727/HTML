"""סיפור בהודעות: שני אנשים, הודעות טקסט ותמונות -> סרטון אנכי של מסכי צ'אט בהירים.

בכל מסך ההודעות מופיעות אחת אחרי השנייה (עם "מקליד..." לפני כל הודעה).
הודעה עם תמונה: מופיעה בבועה, ואז התמונה מוצגת בגדול על כל המסך, וחוזרים לצ'אט.
העיצוב הוא שלנו (לא העתק של אפליקציה אמיתית) - זה סיפור, לא צילום מסך של שיחה אמיתית.
"""

import re
import subprocess
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageOps

from story import HAS_RAQM, _font, visual_rtl

W, H, FPS = 720, 1280, 25
MAX_PER_SCREEN = 15     # הכי הרבה הודעות במסך אחד
MAX_SCREENS = 20        # הכי הרבה מסכים בסרטון (כולל מסכי התמונות הגדולות)
MAX_TEXT = 300          # תווים בהודעה
NAME_MAX = 20

# צבעים (בהיר)
BG = (242, 243, 245)
HEADER_BG = (255, 255, 255)
LINE = (224, 226, 230)
TEXT = (28, 30, 33)
BUBBLE = [(214, 236, 255), (255, 255, 255)]   # צד 0 (ימין), צד 1 (שמאל)
NAME_COLOR = [(30, 115, 190), (142, 68, 173)]
AVATAR = [(52, 152, 219), (155, 89, 182)]

HEADER_H = 120
TOP, BOTTOM = HEADER_H + 24, H - 40           # אזור ההודעות
MARGIN = 24
BUBBLE_MAX = int(W * 0.72)
PAD_X, PAD_Y = 22, 14
FONT_SIZE, LINE_H = 34, 46
NAME_SIZE, NAME_H = 24, 34
GAP_SAME, GAP_OTHER = 12, 26
RADIUS = 26
PHOTO_MAX_W, PHOTO_MAX_H = 440, 520
TEXT_LINES = 12

# זמנים (שניות)
INTRO = 0.8
TYPING = 0.7
POP = 0.25
FULL_FADE, FULL_HOLD = 0.4, 2.6
SCREEN_END, SCREEN_FADE = 1.3, 0.4
OUTRO = 2.0


class Cancelled(Exception):
    """המשתמש עצר."""


# ---------- טקסט ----------

_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿️‍⃣\U000E0000-\U000E007F]")


def clean_text(text: str) -> str:
    """בלי אימוג'י (אין להם צורה בגופן), ובלי רווחים כפולים."""
    text = _EMOJI.sub("", text or "")
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def _is_rtl(text: str) -> bool:
    return any("֐" <= c <= "׿" for c in text)


def _draw_text(d: ImageDraw.ImageDraw, xy, text: str, font, fill, anchor: str) -> None:
    if _is_rtl(text):
        if HAS_RAQM:
            d.text(xy, text, font=font, fill=fill, anchor=anchor, direction="rtl")
        else:
            d.text(xy, visual_rtl(text), font=font, fill=fill, anchor=anchor)
    else:
        d.text(xy, text, font=font, fill=fill, anchor=anchor)


def _wrap(text: str, font, max_w: int, d, max_lines: int = TEXT_LINES) -> list[str]:
    lines = []
    for para in text.split("\n"):
        cur = ""
        for word in para.split():
            while d.textlength(word, font=font) > max_w:  # מילה ארוכה מדי - חותכים אותה
                cut = len(word)
                while cut > 1 and d.textlength(word[:cut], font=font) > max_w:
                    cut -= 1
                if cur:
                    lines.append(cur)
                    cur = ""
                lines.append(word[:cut])
                word = word[cut:]
            test = f"{cur} {word}".strip()
            if not cur or d.textlength(test, font=font) <= max_w:
                cur = test
            else:
                lines.append(cur)
                cur = word
        if cur:
            lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip(".,") + "..."
    return lines


# ---------- בועות ----------

_measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
_thumbs: dict = {}


def _thumb(data: bytes) -> Image.Image:
    key = (len(data), hash(data[:4096]), hash(data[-4096:]))
    if key not in _thumbs:
        if len(_thumbs) > 40:
            _thumbs.clear()
        img = ImageOps.exif_transpose(Image.open(BytesIO(data))).convert("RGB")
        img.thumbnail((PHOTO_MAX_W, PHOTO_MAX_H), Image.LANCZOS)
        _thumbs[key] = img
    return _thumbs[key]


def _rounded(img: Image.Image, r: int) -> Image.Image:
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, img.width - 1, img.height - 1], r, fill=255)
    out = img.convert("RGBA")
    out.putalpha(mask)
    return out


def _bubble(msg: dict, names: list[str], show_name: bool) -> Image.Image:
    """בועה אחת (RGBA), כולל השם מעליה אם צריך. בלי מיקום - רק הגודל."""
    side = msg["side"]
    font = _font(FONT_SIZE)
    text = msg.get("text") or ""
    lines = _wrap(text, font, BUBBLE_MAX - 2 * PAD_X, _measure) if text else []
    text_w = max((int(_measure.textlength(l, font=font)) for l in lines), default=0)
    photo = _thumb(msg["photo"]) if msg.get("photo") else None

    inner_w = max(text_w, photo.width if photo else 0)
    bw = (inner_w + 2 * PAD_X) if not photo else max(photo.width + 16, text_w + 2 * PAD_X)
    bw = max(bw, 80)
    bh = (photo.height + 16 if photo else 0) + (len(lines) * LINE_H + (PAD_Y * 2 if not photo else PAD_Y)
                                                 if lines else (0 if photo else 2 * PAD_Y))
    label_h = NAME_H if show_name else 0
    sh = 8  # מקום לצל
    img = Image.new("RGBA", (bw + 2 * sh, bh + label_h + 2 * sh), (0, 0, 0, 0))

    # צל רך
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle([sh, label_h + sh + 2, sh + bw, label_h + sh + bh + 2], RADIUS,
                                             fill=(0, 0, 0, 30))
    img = Image.alpha_composite(img, shadow.filter(ImageFilter.GaussianBlur(4)))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([sh, label_h + sh, sh + bw, label_h + sh + bh], RADIUS, fill=BUBBLE[side] + (255,),
                        outline=LINE + (255,) if side == 1 else None)

    if show_name:
        nf = _font(NAME_SIZE)
        if side == 0:
            _draw_text(d, (sh + bw - 6, sh + label_h - 8), names[0], nf, NAME_COLOR[0], "rd")
        else:
            _draw_text(d, (sh + 6, sh + label_h - 8), names[1], nf, NAME_COLOR[1], "ld")

    y = label_h + sh
    if photo:
        p = _rounded(photo, RADIUS - 8)
        img.alpha_composite(p, (sh + (bw - photo.width) // 2, y + 8))
        y += photo.height + 16
    else:
        y += PAD_Y
    for i, line in enumerate(lines):
        ly = y + i * LINE_H + 4
        if _is_rtl(line):
            _draw_text(d, (sh + bw - PAD_X, ly), line, font, TEXT, "ra")
        else:
            _draw_text(d, (sh + PAD_X, ly), line, font, TEXT, "la")
    return img


def _typing_bubble(side: int, phase: float) -> Image.Image:
    sh, bw, bh = 8, 110, 62
    img = Image.new("RGBA", (bw + 2 * sh, bh + 2 * sh), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([sh, sh, sh + bw, sh + bh], RADIUS, fill=BUBBLE[side] + (255,),
                        outline=LINE + (255,) if side == 1 else None)
    for i in range(3):
        on = (int(phase * 3) % 3) == i
        c = (90, 95, 105) if on else (175, 180, 188)
        cx, cy = sh + 30 + i * 25, sh + bh // 2 - (4 if on else 0)
        d.ellipse([cx - 7, cy - 7, cx + 7, cy + 7], fill=c)
    return img


# ---------- פריסה למסכים ----------

def layout(messages: list[dict], names: list[str]) -> list[list[tuple]]:
    """מחלק את ההודעות למסכים. כל מסך: [(אינדקס הודעה, בועה, x, y), ...]"""
    screens, cur, y, prev_side = [], [], TOP, None
    for i, msg in enumerate(messages):
        for attempt in range(2):
            show_name = not cur or prev_side != msg["side"]
            b = _bubble(msg, names, show_name)
            gap = 0 if not cur else (GAP_SAME if prev_side == msg["side"] else GAP_OTHER)
            full = cur and (len(cur) >= MAX_PER_SCREEN or y + gap + b.height > BOTTOM or msg.get("new_screen"))
            if full and attempt == 0:
                screens.append(cur)
                cur, y, prev_side = [], TOP, None
                continue
            break
        y += gap
        x = W - MARGIN - b.width + 8 if msg["side"] == 0 else MARGIN - 8
        cur.append((i, b, x, y))
        y += b.height - 16  # הצל לא תופס מקום
        prev_side = msg["side"]
    if cur:
        screens.append(cur)
    return screens


def count_screens(messages: list[dict], names: list[str]) -> int:
    """מסכי צ'אט + מסך גדול לכל תמונה."""
    if not messages:
        return 0
    return len(layout(messages, names)) + sum(1 for m in messages if m.get("photo"))


# ---------- ציור מסך ----------

def _header(names: list[str]) -> Image.Image:
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, HEADER_H], fill=HEADER_BG)
    d.line([0, HEADER_H, W, HEADER_H], fill=LINE, width=2)
    # שני עיגולים עם האות הראשונה, ובאמצע השמות
    af = _font(34)
    for side, cx in ((0, W - 70), (1, 70)):
        d.ellipse([cx - 36, HEADER_H // 2 - 36, cx + 36, HEADER_H // 2 + 36], fill=AVATAR[side])
        letter = names[side][:1] or "?"
        _draw_text(d, (cx, HEADER_H // 2), letter, af, (255, 255, 255), "mm")
    title = f"{names[0]}  ·  {names[1]}"
    _draw_text(d, (W // 2, HEADER_H // 2), title, _font(34), TEXT, "mm")
    return img


def _screen(empty: Image.Image, items: list[tuple], k: int) -> Image.Image:
    img = empty.copy()
    for _, b, x, y in items[:k]:
        img.paste(b, (x, y), b)
    return img


def fullscreen(data: bytes, name: str, side: int) -> Image.Image:
    """התמונה בגדול: על רקע מטושטש של עצמה, עם שם השולח למעלה."""
    img = ImageOps.exif_transpose(Image.open(BytesIO(data))).convert("RGB")
    bg = ImageOps.fit(img, (W, H)).filter(ImageFilter.GaussianBlur(40))
    bg = Image.blend(bg, Image.new("RGB", bg.size, (0, 0, 0)), 0.4)
    fg = ImageOps.contain(img, (W, H - 160), Image.LANCZOS)
    bg.paste(fg, ((W - fg.width) // 2, 120 + (H - 160 - fg.height) // 2))
    d = ImageDraw.Draw(bg)
    f = _font(30)
    tw = int(d.textlength(name, font=f))
    d.rounded_rectangle([W // 2 - tw // 2 - 24, 40, W // 2 + tw // 2 + 24, 96], 28, fill=AVATAR[side])
    _draw_text(d, (W // 2, 68), name, f, (255, 255, 255), "mm")
    return bg


def _with_alpha(b: Image.Image, a: float) -> Image.Image:
    out = b.copy()
    out.putalpha(b.getchannel("A").point(lambda v: int(v * a)))
    return out


def _hold_seconds(msg: dict) -> float:
    if msg.get("photo"):
        return 1.2 + min(len(msg.get("text") or ""), 120) / 40
    return min(max(1.0 + len(msg.get("text") or "") / 18, 1.6), 4.5)


# ---------- הסרטון ----------

def _timeline(messages, names):
    """רשימת "קטעים" - כל אחד: (סוג, נתונים, מספר פריימים). כך יודעים מראש כמה פריימים יש (בשביל ההתקדמות)."""
    f = lambda s: max(1, int(round(s * FPS)))
    screens = layout(messages, names)
    segs = []
    for si, items in enumerate(screens):
        if si == 0:
            segs.append(("hold_k", (si, 0), f(INTRO)))
        for k, (i, b, x, y) in enumerate(items):
            msg = messages[i]
            segs.append(("typing", (si, k), f(TYPING)))
            segs.append(("pop", (si, k), f(POP)))
            segs.append(("hold_k", (si, k + 1), f(_hold_seconds(msg))))
            if msg.get("photo"):
                segs.append(("to_full", (si, k + 1, i), f(FULL_FADE)))
                segs.append(("full", i, f(FULL_HOLD)))
                segs.append(("from_full", (si, k + 1, i), f(FULL_FADE)))
                segs.append(("hold_k", (si, k + 1), f(0.5)))
        if si < len(screens) - 1:
            segs.append(("hold_k", (si, len(items)), f(SCREEN_END)))
            segs.append(("next_screen", si, f(SCREEN_FADE)))
        else:
            segs.append(("hold_k", (si, len(items)), f(OUTRO)))
    return screens, segs


def make_video(messages: list[dict], names: list[str], out: Path, music: Path | None = None,
               progress=None, cancel=None) -> float:
    """messages: [{"side": 0/1, "text": str, "photo": bytes או None, "new_screen": bool}, ...]
    מחזיר את אורך הסרטון בשניות."""
    if not messages:
        raise ValueError("no messages")
    screens, segs = _timeline(messages, names)
    total_frames = sum(n for _, _, n in segs)
    total = total_frames / FPS
    empty = _header(names)
    fulls: dict = {}

    def full(i):
        if i not in fulls:
            m = messages[i]
            fulls[i] = fullscreen(m["photo"], names[m["side"]], m["side"])
        return fulls[i]

    args = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
            "-r", str(FPS), "-i", "-"]
    if music:
        args += ["-stream_loop", "-1", "-i", str(music)]
    args += ["-vf", f"fade=t=in:st=0:d=0.4,fade=t=out:st={max(total - 0.6, 0):.3f}:d=0.6", "-map", "0:v"]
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

    def write(frame: Image.Image, times: int = 1) -> None:
        nonlocal done
        raw = frame.tobytes()
        for _ in range(times):
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            proc.stdin.write(raw)
            done += 1
            if progress and done % 10 == 0:
                progress(done / total_frames)

    try:
        for kind, data, n in segs:
            if kind == "hold_k":
                si, k = data
                write(_screen(empty, screens[si], k), n)
            elif kind == "typing":
                si, k = data
                base = _screen(empty, screens[si], k)
                i, b, x, y = screens[si][k]
                side = messages[i]["side"]
                label = NAME_H if (k == 0 or messages[screens[si][k - 1][0]]["side"] != side) else 0
                for j in range(n):
                    t = _typing_bubble(side, j / FPS * 2.5)
                    tx = W - MARGIN - t.width + 8 if side == 0 else MARGIN - 8
                    fr = base.copy()
                    fr.paste(t, (tx, y + label), t)
                    write(fr)
            elif kind == "pop":
                si, k = data
                base = _screen(empty, screens[si], k)
                i, b, x, y = screens[si][k]
                for j in range(n):
                    a = (j + 1) / n
                    fr = base.copy()
                    bb = _with_alpha(b, a)
                    fr.paste(bb, (x, y + int((1 - a) * 30)), bb)
                    write(fr)
            elif kind in ("to_full", "from_full"):
                si, k, i = data
                chat, big = _screen(empty, screens[si], k), full(i)
                for j in range(n):
                    a = (j + 1) / (n + 1)
                    write(Image.blend(chat, big, a if kind == "to_full" else 1 - a))
            elif kind == "full":
                write(full(data), n)
            elif kind == "next_screen":
                last = _screen(empty, screens[data], len(screens[data]))
                for j in range(n):
                    write(Image.blend(last, empty, (j + 1) / (n + 1)))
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


def preview(messages: list[dict], names: list[str]) -> list[Image.Image]:
    """המסכים המלאים (בשביל בדיקה)."""
    empty = _header(names)
    return [_screen(empty, items, len(items)) for items in layout(messages, names)]
