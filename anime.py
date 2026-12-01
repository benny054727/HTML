"""הפיכת תמונה/סרטון לאנימה עם AnimeGANv3 (רץ בטלפון, מודלים קטנים ~4-7MB).

רישיון AnimeGANv3: שימוש לא מסחרי בלבד.
"""

import subprocess
import time
from io import BytesIO
from pathlib import Path

import numpy as np
import onnxruntime as ort
from PIL import Image, ImageOps
from scipy import ndimage

import faceswap as fs

MODELS_DIR = Path(__file__).parent / "models"

# שם קצר -> (שם לתצוגה, קובץ מודל, האם לתקן צבע עור)
STYLES = {
    "hayao": ("Hayao - בסגנון מיאזאקי", "AnimeGANv3_Hayao_36.onnx", False),
    "shinkai": ("Shinkai - בסגנון 'השם שלך'", "AnimeGANv3_Shinkai_37.onnx", False),
    "ghibli": ("Ghibli - דמות מצוירת (הכי אנימה)", "AnimeGANv3_large_Ghibli_c1_e299.onnx", True),
}
PHOTO_SIZE = 720   # הצלע הקצרה של תמונה (גדול = יפה יותר, איטי יותר)
VIDEO_SIZE = 512   # בסרטון: קטן יותר, כדי שיהיה מהיר
VIDEO_FPS = 10
MAX_SECONDS = 15
SKIN_FIX = 0.8     # כמה להחזיר את צבע העור המקורי (Ghibli מבהיר עור)
STATS_SMOOTH = 0.2  # בסרטון: צבע העור מתעדכן לאט בין פריימים (בלי הבהובים)


class Cancelled(Exception):
    """המשתמש עצר."""


def _to8(x: int) -> int:
    """המודל צריך מידות שמתחלקות ב-8 (ולפחות 256)."""
    return 256 if x < 256 else x - x % 8


def _resize(img: Image.Image, short: int) -> Image.Image:
    sc = short / min(img.size)
    return img.resize((_to8(round(img.width * sc)), _to8(round(img.height * sc))), Image.LANCZOS)


class Anime:
    def __init__(self, models_dir: Path = MODELS_DIR):
        self.dir = models_dir
        self.opts = ort.SessionOptions()
        self.opts.log_severity_level = 3
        self._style, self._sess = None, None   # רק מודל סגנון אחד בזיכרון
        self._det = None                       # זיהוי פנים - רק בשביל תיקון צבע העור

    def available(self, style: str) -> bool:
        return (self.dir / STYLES[style][1]).is_file()

    def _session(self, style: str):
        if self._style != style:
            path = self.dir / STYLES[style][1]
            if not path.is_file():
                raise FileNotFoundError(STYLES[style][1])
            self._sess, self._style = ort.InferenceSession(str(path), self.opts, providers=["CPUExecutionProvider"]), style
        return self._sess

    def _detect(self, arr: np.ndarray):
        """מחזיר את 5 נקודות הפנים הגדולות, או None. משתמש רק במודל זיהוי הפנים של הבוט."""
        if self._det is None:
            path = self.dir / "det_10g.onnx"
            if not path.is_file():
                return None
            self._det = _Detector(ort.InferenceSession(str(path), self.opts, providers=["CPUExecutionProvider"]))
        faces = self._det.detect(arr)
        return faces[0][1] if faces else None

    def _run(self, style: str, img: Image.Image) -> Image.Image:
        s = self._session(style)
        x = (np.asarray(img, np.float32) / 127.5 - 1.0)[None]
        y = s.run(None, {s.get_inputs()[0].name: x})[0][0]
        return Image.fromarray(((y + 1.0) * 127.5).clip(0, 255).astype(np.uint8))

    def stylize(self, img: Image.Image, style: str, short: int = PHOTO_SIZE, state: dict | None = None) -> Image.Image:
        """תמונה -> אנימה. state: בסרטון, שומר את צבע העור בין פריימים (להחלקה)."""
        img = _resize(img.convert("RGB"), short)
        out = self._run(style, img)
        if STYLES[style][2] and SKIN_FIX > 0:
            out = self._skin_fix(np.asarray(img), out, state)
        return out

    def _skin_fix(self, orig: np.ndarray, out: Image.Image, state: dict | None) -> Image.Image:
        """מחזיר לעור את הגוון המקורי - רק בפיקסלים שנראים כמו עור (הרקע לא משתנה)."""
        kps = self._detect(orig)
        if kps is None:
            return out  # אין פנים - אין ממה ללמוד את צבע העור
        src = fs._skin_stats(orig, kps)
        arr = np.asarray(out, np.float64)
        res = fs._skin_stats(arr, kps)  # אותן מידות -> אותו מיקום פנים
        if src is None or res is None:
            return out
        if state is not None:  # בסרטון: מחליקים לאורך זמן
            if "src" in state:
                src = tuple(STATS_SMOOTH * a + (1 - STATS_SMOOTH) * b for a, b in zip(src, state["src"]))
                res = tuple(STATS_SMOOTH * a + (1 - STATS_SMOOTH) * b for a, b in zip(res, state["res"]))
            state["src"], state["res"] = src, res
        (mu_s, sd_s), (mu_r, sd_r) = src, res
        lab = fs._rgb2lab(arr)
        # כמה כל פיקסל "דומה לעור" של הפנים באנימה (0..1)
        z = ((lab - mu_r) / (2.0 * sd_r + 4.0)) ** 2
        skin = ndimage.gaussian_filter(np.exp(-0.5 * z.sum(-1)), 2)[..., None]
        moved = (lab - mu_r) / (sd_r + 1e-6) * sd_s + mu_s
        fixed = fs._lab2rgb(lab + SKIN_FIX * (moved - lab))
        return Image.fromarray((skin * fixed + (1 - skin) * arr).clip(0, 255).astype(np.uint8))

    # ---------- תמונה ----------
    def photo(self, data: bytes, style: str) -> bytes:
        img = ImageOps.exif_transpose(Image.open(BytesIO(data))).convert("RGB")
        out = BytesIO()
        self.stylize(img, style).save(out, "JPEG", quality=93)
        return out.getvalue()

    # ---------- סרטון ----------
    def video(self, in_path: Path, out_path: Path, style: str, progress=None, cancel=None) -> dict:
        import video as vid  # probe / ffmpeg של החלפת הפנים

        info = vid.probe(in_path)
        fps = min(VIDEO_FPS, info["fps"])
        sc = VIDEO_SIZE / min(info["width"], info["height"])
        w, h = _to8(round(info["width"] * sc)), _to8(round(info["height"] * sc))
        total = max(1, int(round(min(info["duration"] or MAX_SECONDS, MAX_SECONDS) * fps)))
        self._session(style)  # טוען את המודל לפני שמתחילים (שגיאה מהירה אם חסר)

        decoder = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-t", str(MAX_SECONDS), "-i", str(in_path),
             "-vf", f"fps={fps},scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        encoder = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-y",
             "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
             "-t", str(MAX_SECONDS), "-i", str(in_path),
             "-map", "0:v:0", "-map", "1:a:0?",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart", str(out_path)],
            stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        state: dict = {}
        done = 0
        started = time.monotonic()
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                raw = decoder.stdout.read(w * h * 3)
                if len(raw) < w * h * 3:
                    break
                frame = Image.frombytes("RGB", (w, h), raw)
                encoder.stdin.write(np.asarray(self.stylize(frame, style, VIDEO_SIZE, state)).tobytes())
                done += 1
                if progress:
                    progress(done, total)
            encoder.stdin.close()
            err = encoder.stderr.read().decode(errors="replace")
            if encoder.wait() != 0:
                raise RuntimeError(f"ffmpeg encode failed: {err[-300:]}")
        except BaseException:
            out_path.unlink(missing_ok=True)
            raise
        finally:
            for p in (decoder, encoder):
                if p.poll() is None:
                    p.kill()
                    p.wait()
        if done == 0:
            raise ValueError("no frames decoded")
        return {"frames": done, "seconds": time.monotonic() - started,
                "trimmed": info["duration"] > MAX_SECONDS + 0.5}


class _Detector:
    """רק זיהוי הפנים מ-faceswap (בלי לטעון את כל מודלי ההחלפה, שהם ~3GB)."""

    detect = fs.FaceSwapper.detect
    _nms = staticmethod(fs.FaceSwapper._nms)

    def __init__(self, session):
        self.det = session
        self.det_in = session.get_inputs()[0].name
