"""עריכת סרטון: בוחרים קטעים (התחלה-סוף) מסרטון ארוך, והם מחוברים לסרטון אחד עם הסאונד.

הסרטון נלקח מהגלריה של הטלפון (בלי מגבלת ה-20MB של טלגרם), או נשלח בטלגרם אם הוא קטן.
התוצאה נשמרת בטלפון ב-Movies/mybot, ונשלחת בטלגרם אם היא עד 50MB.
"""

import os
import re
import shutil
import subprocess
import time
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

import video

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".3gp", ".webm", ".m4v"}
LIST_LIMIT = 10     # כמה סרטונים אחרונים מציעים לבחירה
MAX_SEGMENTS = 20
SHORT_SIDE = 1080   # סרטון גדול יותר מוקטן ל-1080p (4K בטלפון לוקח הרבה זמן)
MAX_FPS = 30
# איפה מחפשים סרטונים בטלפון (בתוך ~/storage/shared)
SCAN_DIRS = ("DCIM", "Movies", "Download", "Pictures", "Telegram", "WhatsApp",
             "Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Video")


class Cancelled(Exception):
    """המשתמש עצר את העיבוד."""


class BadSegments(ValueError):
    """הקטעים שנכתבו לא תקינים - ההודעה מוכנה להצגה למשתמש."""


# ---------- הטלפון ----------

def storage_root() -> Path:
    """התיקייה המשותפת של הטלפון ב-Termux (קיימת רק אחרי termux-setup-storage)."""
    return Path(os.environ.get("BOT_MEDIA_ROOT") or Path.home() / "storage" / "shared")


def output_dir() -> Path:
    return storage_root() / "Movies" / "mybot"


def storage_ready() -> bool:
    try:
        return storage_root().is_dir() and os.access(storage_root(), os.R_OK)
    except OSError:
        return False


def recent_videos(limit: int = LIST_LIMIT) -> list[Path]:
    """הסרטונים האחרונים בטלפון (החדש ראשון). לא כולל סרטונים שהבוט עצמו יצר."""
    root, out = storage_root(), output_dir()
    found: dict[Path, float] = {}
    for name in SCAN_DIRS:
        base = root / name
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            depth = len(Path(dirpath).relative_to(base).parts)
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and depth < 4
                           and Path(dirpath, d) != out]
            for f in filenames:
                p = Path(dirpath, f)
                if p.suffix.lower() in VIDEO_EXT and not f.startswith("."):
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    if st.st_size > 0:
                        found[p.resolve()] = st.st_mtime
    return sorted(found, key=lambda p: -found[p])[:limit]


def media_scan(path: Path) -> None:
    """שהסרטון יופיע מיד בגלריה (אם Termux:API מותקן - אחרת הגלריה תמצא אותו לבד בהמשך)."""
    if shutil.which("termux-media-scan"):
        subprocess.run(["termux-media-scan", str(path)], capture_output=True, timeout=30)


# ---------- זמנים וקטעים ----------

def fmt(seconds: float) -> str:
    """שניות -> 'm:ss' או 'h:mm:ss'."""
    s = int(round(seconds))
    h, m, s = s // 3600, s // 60 % 60, s % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def parse_time(text: str) -> float:
    """'75', '1:15', '1:02:03', '1:15.5' -> שניות."""
    text = text.strip()
    if not re.fullmatch(r"\d+(:\d{1,2}){0,2}(\.\d+)?", text):
        raise ValueError(text)
    parts = text.split(":")
    if any(float(p) >= 60 for p in parts[1:]):
        raise ValueError(text)
    value = 0.0
    for p in parts:
        value = value * 60 + float(p)
    return value


def parse_segments(text: str, duration: float) -> list[tuple[float, float]]:
    """'0:00-0:10, 9:50-10:10' (או קטע בכל שורה) -> [(התחלה, סוף), ...] לפי הסדר שנכתב."""
    chunks = [c.strip() for c in re.split(r"[;,\n]+", text) if c.strip()]
    if not chunks:
        raise BadSegments("לא מצאתי קטעים.")
    if len(chunks) > MAX_SEGMENTS:
        raise BadSegments(f"אפשר עד {MAX_SEGMENTS} קטעים.")
    segments = []
    for i, chunk in enumerate(chunks, 1):
        ends = re.split(r"\s*(?:-|–|—|עד)\s*", chunk)
        try:
            if len(ends) != 2:
                raise ValueError(chunk)
            start, end = parse_time(ends[0]), parse_time(ends[1])
        except ValueError:
            raise BadSegments(f"לא הבנתי את קטע {i}: '{chunk}'. כותבים התחלה-סוף, למשל 1:20-1:35.") from None
        if end <= start:
            raise BadSegments(f"בקטע {i} ({chunk}) הסוף צריך להיות אחרי ההתחלה.")
        if duration and start >= duration:
            raise BadSegments(f"קטע {i} ({chunk}) מתחיל אחרי סוף הסרטון (אורך הסרטון: {fmt(duration)}).")
        if duration:
            end = min(end, duration)  # '19:30-20:00' בסרטון של 19:58 -> עד הסוף
        segments.append((start, end))
    return segments


def total(segments: list[tuple[float, float]]) -> float:
    return sum(e - s for s, e in segments)


# ---------- תמונות קטנות לבחירה ----------

def thumbnail(path: Path, at: float, size: int = 240) -> Image.Image:
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{at:.2f}", "-i", str(path), "-frames:v", "1",
         "-vf", f"scale={size}:{size}:force_original_aspect_ratio=increase,crop={size}:{size}",
         "-f", "image2pipe", "-vcodec", "mjpeg", "-"], capture_output=True, timeout=60).stdout
    try:
        return Image.open(BytesIO(raw)).convert("RGB")
    except Exception:
        return Image.new("RGB", (size, size), (70, 70, 70))


def sheet(paths: list[Path], durations: list[float], size: int = 240, gap: int = 10) -> bytes:
    """תמונה אחת עם תמונה קטנה ממוספרת מכל סרטון."""
    cols = len(paths) if len(paths) <= 5 else (len(paths) + 1) // 2
    rows = (len(paths) + cols - 1) // cols
    out = Image.new("RGB", (cols * (size + gap) + gap, rows * (size + gap) + gap), (40, 40, 40))
    d = ImageDraw.Draw(out)
    try:
        font = ImageFont.truetype(str(Path(__file__).parent / "fonts" / "Rubik.ttf"), 40)
        small = ImageFont.truetype(str(Path(__file__).parent / "fonts" / "Rubik.ttf"), 26)
    except OSError:
        font = small = ImageFont.load_default()
    for i, (p, dur) in enumerate(zip(paths, durations)):
        x, y = gap + (i % cols) * (size + gap), gap + (i // cols) * (size + gap)
        out.paste(thumbnail(p, min(1.0, dur / 2) if dur else 0), (x, y))
        d.ellipse([x + 6, y + 6, x + 62, y + 62], fill=(255, 215, 0), outline=(0, 0, 0), width=2)
        d.text((x + 34, y + 34), str(i + 1), font=font, fill=(0, 0, 0), anchor="mm")
        label = fmt(dur) if dur else "?"
        box = d.textbbox((0, 0), label, font=small)
        d.rectangle([x + size - box[2] - 16, y + size - 40, x + size - 4, y + size - 4], fill=(0, 0, 0))
        d.text((x + size - 10, y + size - 22), label, font=small, fill=(255, 255, 255), anchor="rm")
    buf = BytesIO()
    out.save(buf, "JPEG", quality=88)
    return buf.getvalue()


# ---------- חיתוך וחיבור ----------

def cut(in_path: Path, segments: list[tuple[float, float]], out_path: Path, info: dict | None = None,
        progress=None, cancel=None) -> None:
    """חותך את הקטעים ומחבר אותם לסרטון אחד (לפי הסדר), עם הסאונד.

    כל קטע נקרא ישירות מהמקום שלו בסרטון (בלי לעבור על כל הסרטון), ומקודד מחדש - כך החיתוך מדויק.
    progress(שניות שנעשו, סה"כ שניות) נקרא מדי פעם. cancel: threading.Event לעצירה.
    """
    info = info or video.probe(in_path)
    w, h = video._out_size(info["width"], info["height"], SHORT_SIDE)
    fps = min(MAX_FPS, round(info["fps"]) or MAX_FPS)
    n = len(segments)
    cmd = ["ffmpeg", "-v", "error", "-y", "-nostats", "-progress", "pipe:1"]
    for s, e in segments:
        cmd += ["-ss", f"{s:.3f}", "-t", f"{e - s:.3f}", "-i", str(in_path)]
    parts, pads = [], ""
    for i, (s, e) in enumerate(segments):
        parts.append(f"[{i}:v:0]scale={w}:{h},setsar=1,fps={fps},format=yuv420p[v{i}]")
        if info["has_audio"]:
            parts.append(f"[{i}:a:0]aresample=48000,aformat=channel_layouts=stereo[a{i}]")
            pads += f"[v{i}][a{i}]"
        else:
            pads += f"[v{i}]"
    parts.append(f"{pads}concat=n={n}:v=1:a={1 if info['has_audio'] else 0}[v]" + ("[a]" if info["has_audio"] else ""))
    cmd += ["-filter_complex", ";".join(parts), "-map", "[v]"]
    if info["has_audio"]:
        cmd += ["-map", "[a]", "-c:a", "aac", "-b:a", "128k"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-movflags", "+faststart", str(out_path)]

    want = total(segments)
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except FileNotFoundError:
        raise video.FfmpegMissing() from None
    try:
        last = 0.0
        for line in proc.stdout:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            if line.startswith("out_time_us=") and progress:
                try:
                    done = int(line.split("=", 1)[1]) / 1e6
                except ValueError:
                    continue
                if done - last >= 1:
                    last = done
                    progress(min(done, want), want)
        err = proc.stderr.read()
        if proc.wait() != 0:
            raise RuntimeError(f"ffmpeg failed: {err[-500:]}")
        if cancel is not None and cancel.is_set():
            raise Cancelled()
    except BaseException:
        out_path.unlink(missing_ok=True)  # לא משאירים קובץ חלקי
        raise
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def out_path(prefix: str = "edit") -> Path:
    """קובץ חדש ב-Movies/mybot (שני סרטונים באותה שנייה לא דורסים זה את זה)."""
    folder = output_dir()
    base = time.strftime(f"{prefix}_%Y%m%d_%H%M%S")
    path, n = folder / f"{base}.mp4", 1
    while path.exists():
        n += 1
        path = folder / f"{base}_{n}.mp4"
    return path
