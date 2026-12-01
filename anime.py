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
FACE_CROP = 1.8    # הפנים נחתכות ומומרות בנפרד: גודל החיתוך ביחס לפנים (המודלים אומנו על פנים מקרוב)
FACE_SIZE = 512    # גודל ההמרה של הפנים (בסרטון: VIDEO_FACE_SIZE)
VIDEO_FACE_SIZE = 384
MIN_FACE = 40      # פנים קטנות מזה - לא חותכים (אין מספיק פרטים)
MAX_FACES = 3
BOX_SMOOTH = 0.5   # בסרטון: מיקום החיתוך מוחלק בין פריימים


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

    def stylize(self, img: Image.Image, style: str, short: int = PHOTO_SIZE, state: dict | None = None,
                face_size: int = FACE_SIZE) -> Image.Image:
        """תמונה -> אנימה. state: בסרטון, שומר מידע בין פריימים (להחלקה)."""
        img = _resize(img.convert("RGB"), short)
        out = self._run(style, img)
        if STYLES[style][2] and SKIN_FIX > 0:
            out = self._skin_fix(np.asarray(img), out, None if state is None else state.setdefault("bg", {}))
        return self._faces(img, out, style, state, face_size)

    def _faces(self, img: Image.Image, out: Image.Image, style: str, state: dict | None, face_size: int) -> Image.Image:
        """ממיר כל פנים בנפרד (חיתוך מקרוב, כמו שהמודל אומן) ומדביק חזרה באליפסה רכה."""
        arr = np.asarray(img)
        if self._detect(arr) is None:
            return out
        faces = [f for f in self._det.detect(arr) if f[0][2] - f[0][0] >= MIN_FACE][:MAX_FACES]
        res = np.asarray(out, np.float32).copy()
        W, H = img.size
        for i, (bbox, _, _) in enumerate(faces):
            side = max(bbox[2] - bbox[0], bbox[3] - bbox[1]) * FACE_CROP
            cx, cy = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2 - side * 0.05
            box = np.array([cx, cy, side])
            if state is not None:  # בסרטון: מחליקים את מיקום החיתוך (רק לפנים הראשונות)
                prev = state.get("box") if i == 0 else None
                if prev is not None and abs(prev[0] - cx) < side * 0.3 and abs(prev[1] - cy) < side * 0.3:
                    box = BOX_SMOOTH * box + (1 - BOX_SMOOTH) * prev
                if i == 0:
                    state["box"] = box
            cx, cy, side = box
            side = min(side, W, H)  # החיתוך חייב להיכנס בתמונה
            x0 = int(round(min(max(cx - side / 2, 0), W - side)))
            y0 = int(round(min(max(cy - side / 2, 0), H - side)))
            n = int(round(side))
            crop = img.crop((x0, y0, x0 + n, y0 + n)).resize((face_size, face_size), Image.LANCZOS)
            sty = self._run(style, crop)
            if STYLES[style][2] and SKIN_FIX > 0:
                sty = self._skin_fix(np.asarray(crop), sty, None)
            sty = np.asarray(sty.resize((n, n), Image.LANCZOS), np.float32)
            bg = res[y0:y0 + n, x0:x0 + n]
            # מסכה: אליפסה רכה (בלי "ריבוע" סביב הראש)
            yy, xx = np.mgrid[:n, :n]
            r = np.sqrt(((xx - n / 2) / (n * 0.46)) ** 2 + ((yy - n / 2) / (n * 0.5)) ** 2)
            mask = np.clip((1.0 - r) / 0.25, 0, 1)[..., None]
            # מתאימים את הגוון של הפנים המומרות לרקע סביבן, כדי שהמעבר לא יבלוט
            ring = ((r > 0.75) & (r < 1.0))
            if ring.sum() > 50:
                sty = sty + (bg[ring].mean(0) - sty[ring].mean(0)) * 0.7
            res[y0:y0 + n, x0:x0 + n] = mask * sty + (1 - mask) * bg
        return Image.fromarray(res.clip(0, 255).astype(np.uint8))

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
                encoder.stdin.write(np.asarray(self.stylize(frame, style, VIDEO_SIZE, state, VIDEO_FACE_SIZE)).tobytes())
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
