"""החלפת פנים בסרטון - מפרקים לפריימים עם ffmpeg, מחליפים בכל פריים, ומרכיבים בחזרה עם הסאונד."""

import json
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image

import faceswap as fs

MAX_SECONDS = 15  # ברירת מחדל: סרטון ארוך יותר נחתך
LENGTH_CHOICES = (15, 30, 60)  # המשתמש בוחר כמה מהסרטון להחליף

# fast: מהיר (10 פריימים לשנייה, עד 720p, בלי חידוד)
# quality: איכותי (עד 30 פריימים לשנייה, עד 1080p, עם מודל החידוד שנבחר ב-/enhance)
MODES = {
    "fast": {"fps": 10, "short_side": 720, "enhance": False},
    "quality": {"fps": 30, "short_side": 1080, "enhance": True},
}

KPS_SMOOTH = 0.6   # כמה לסמוך על המיקום החדש של הפנים (פחות = פחות רעידות, אבל יותר "גרירה")
STATS_SMOOTH = 0.2  # כמה מהר צבע העור מתעדכן בין פריימים (נמוך = בלי הבהובים)
HOLD_FRAMES = 3    # כמה פריימים להמשיך עם המיקום האחרון אם הפנים לא זוהו לרגע
GLASSES_CHECKS = 5  # בכמה פריימים לאורך הסרטון לבדוק אם יש משקפיים


class FfmpegMissing(Exception):
    """ffmpeg לא מותקן."""


class NoFaceInVideo(Exception):
    """לא נמצאו פנים באף פריים."""


class Cancelled(Exception):
    """המשתמש עצר את העיבוד."""


def _run(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    except FileNotFoundError:
        raise FfmpegMissing() from None


def probe(path: Path) -> dict:
    """מידע על הסרטון: רוחב, גובה (אחרי סיבוב), fps, אורך, האם יש סאונד."""
    info = json.loads(_run(["ffprobe", "-v", "error", "-print_format", "json",
                            "-show_streams", "-show_format", str(path)]))
    video = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    if video is None:
        raise ValueError("no video stream")
    w, h = int(video["width"]), int(video["height"])
    # סרטונים מהטלפון שמורים לפעמים "על הצד" עם הוראת סיבוב
    rotation = 0
    for sd in video.get("side_data_list", []):
        rotation = int(sd.get("rotation", rotation))
    rotation = int(video.get("tags", {}).get("rotate", rotation))
    if abs(rotation) % 180 == 90:
        w, h = h, w
    num, den = (video.get("avg_frame_rate") or video.get("r_frame_rate") or "30/1").split("/")
    fps = float(num) / float(den) if float(den) else 30.0
    duration = float(info.get("format", {}).get("duration") or video.get("duration") or 0)
    has_audio = any(s["codec_type"] == "audio" for s in info["streams"])
    return {"width": w, "height": h, "fps": fps or 30.0, "duration": duration, "has_audio": has_audio}


def _out_size(w: int, h: int, short_side: int) -> tuple[int, int]:
    scale = min(1.0, short_side / min(w, h))
    return max(2, int(w * scale) // 2 * 2), max(2, int(h * scale) // 2 * 2)


PICK_LIMIT = 10  # כמה אנשים לכל היותר מציעים לבחירה
CLUSTER_SIM = 0.35  # בסריקה: מאיזה דמיון (טביעת פנים) שתי פנים נחשבות אותו אדם
TRACK_SIM = 0.3     # בהחלפה: מאיזה דמיון הפנים בפריים הן של האדם שנבחר
NEAR_SIM = 0.15     # ...ואם הן בדיוק במקום שבו הוא היה רגע קודם (למשל פנים מהצד) - מספיק דמיון נמוך יותר


def scan(swapper: fs.FaceSwapper, in_path: Path, mode: str = "fast", glasses: str = "auto",
         max_seconds: int = MAX_SECONDS) -> dict:
    """עובר על כל הסרטון (עד max_seconds) בפריים אחד לשנייה, ומקבץ את הפנים לאנשים לפי טביעת פנים.

    כך כל אדם נספר פעם אחת - גם אם הוא זז, יצא וחזר, או נכנס רק באמצע הסרטון.
    מחזיר {"img", "largest" (הפריים הראשון עם פנים), "people" (לפי סדר ההופעה), "group" (הפריים עם
    הכי הרבה פנים), "remove_glasses", "total"}. כל אדם: {"emb", "n", "first", "img", "face"}.
    """
    cfg = MODES[mode]
    info = probe(in_path)
    fps = min(cfg["fps"], info["fps"])
    w, h = _out_size(info["width"], info["height"], cfg["short_side"])
    seconds = min(info["duration"] or max_seconds, max_seconds)
    total = max(1, int(round(seconds * fps)))

    decoder = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-t", str(max_seconds), "-i", str(in_path),
         "-vf", f"fps=1,scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    first = group = None
    people: list[dict] = []
    remove_glasses = glasses == "always"
    checked = 0
    second = -1
    try:
        while True:
            raw = decoder.stdout.read(w * h * 3)
            if len(raw) < w * h * 3:
                break
            second += 1
            img = Image.frombytes("RGB", (w, h), raw)
            faces = swapper.detect(np.asarray(img))
            if not faces:
                continue
            if first is None:
                first = (img, faces)
            if group is None or len(faces) > len(group[1]):
                group = (img, faces)
            if not remove_glasses and checked < GLASSES_CHECKS:
                checked += 1
                remove_glasses = swapper.has_glasses(img, faces[0])
            _cluster(swapper, img, faces[:PICK_LIMIT * 2], people, second)
    finally:
        if decoder.poll() is None:
            decoder.kill()
            decoder.wait()
    if first is None:
        raise NoFaceInVideo()
    people = sorted(people, key=lambda p: -p["n"])[:PICK_LIMIT]  # אם יש יותר מדי - הכי נוכחים
    people.sort(key=lambda p: (p["first"], _center(p["face"])[0]))
    img, faces = first
    return {"img": img, "largest": faces[:1], "total": total, "remove_glasses": remove_glasses,
            "people": people, "group": (group[0], group[1][:PICK_LIMIT]), "size": (w, h)}


def _cluster(swapper, img, faces, people, second) -> None:
    """משייך כל פנים בפריים לאדם שכבר נמצא (הכי דומה), או פותח אדם חדש. שתי פנים באותו פריים = שני אנשים."""
    taken = set()
    for f in faces:
        e = swapper.embedding(img, f[1])
        best, best_sim = None, CLUSTER_SIM
        for i, p in enumerate(people):
            sim = float(e @ p["emb"])
            if i not in taken and sim >= best_sim:
                best, best_sim = i, sim
        if best is None:
            people.append({"sum": e.copy(), "emb": e, "n": 1, "first": second, "img": img, "face": f,
                           "seconds": [second]})
            taken.add(len(people) - 1)
            continue
        p = people[best]
        taken.add(best)
        p["sum"] = p["sum"] + e
        p["emb"] = p["sum"] / np.linalg.norm(p["sum"])
        p["n"] += 1
        p["seconds"].append(second)
        if f[0][2] - f[0][0] > p["face"][0][2] - p["face"][0][0]:  # שומרים את ההופעה הכי גדולה (לתמונה ולתצוגה)
            p["img"], p["face"] = img, f


def preview(swapper: fs.FaceSwapper, src: fs.Source, sc: dict, chosen=None, mode: str = "fast",
            enhance: str | None = None, color: float = 0.6) -> tuple[bytes, float]:
    """תצוגה מקדימה. chosen: None (הפנים הגדולות), "all" (כולם), או אדם מ-sc["people"].

    מחזיר (JPEG, כמה שניות לקח)."""
    import time
    from io import BytesIO

    if chosen is None:
        img, faces = sc["img"], sc["largest"]
    elif chosen == "all":
        img, faces = sc["group"]
    else:
        img, faces = chosen["img"], [chosen["face"]]
    enhance = enhance if MODES[mode]["enhance"] else None
    started = time.monotonic()
    result, _ = swapper.swap_image(src, img, faces, enhance, color, redetect=False,
                                   remove_glasses=sc["remove_glasses"])
    took = time.monotonic() - started
    out = BytesIO()
    Image.fromarray(result.clip(0, 255).astype(np.uint8)).save(out, "JPEG", quality=92)
    return out.getvalue(), took


def numbered(sc: dict) -> bytes:
    """תמונה אחת עם הפנים של כל אדם שנמצא בסרטון, ממוספרות (1, 2, 3...) - בשביל כפתורי הבחירה."""
    from io import BytesIO
    from PIL import ImageDraw, ImageFont

    # קרוב לריבוע (טלגרם מציג כך הכי גדול): פרצופים קטנים, ומספר גדול ומודגש בפס מתחת לכל פרצוף,
    # עם מסגרת צהובה שמחברת כל פרצוף למספר שלו
    people, size, gap, band, border = sc["people"], 200, 16, 84, 5
    n = len(people)
    cols = 1 if n == 1 else 2 if n <= 4 else 3 if n <= 6 else 4
    rows = (n + cols - 1) // cols
    cw, ch = size + 2 * border, size + band + 2 * border
    sheet = Image.new("RGB", (cols * (cw + gap) + gap, rows * (ch + gap) + gap), (40, 40, 40))
    d = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype(str(Path(__file__).parent / "fonts" / "Rubik.ttf"), 72)
        try:
            font.set_variation_by_name("Bold")
        except Exception:  # גופן בלי משקלים - נשאר רגיל
            pass
    except OSError:
        font = ImageFont.load_default()
    for i, p in enumerate(people):
        b = p["face"][0]
        cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        iw, ih = p["img"].size
        half = min(max(b[2] - b[0], b[3] - b[1]) * 0.8, iw / 2, ih / 2)  # קצת שוליים סביב הפנים
        cx, cy = min(max(cx, half), iw - half), min(max(cy, half), ih - half)  # בלי פסים שחורים בקצה
        thumb = p["img"].crop((int(cx - half), int(cy - half), int(cx + half), int(cy + half))).resize((size, size))
        x, y = gap + (i % cols) * (cw + gap), gap + (i // cols) * (ch + gap)
        d.rectangle([x, y, x + cw - 1, y + ch - 1], fill=(255, 215, 0))
        sheet.paste(thumb, (x + border, y + border))
        d.text((x + cw // 2, y + border + size + band // 2), str(i + 1), font=font, fill=(0, 0, 0), anchor="mm")
    buf = BytesIO()
    sheet.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def swap_video(swapper: fs.FaceSwapper, src: fs.Source, in_path: Path, out_path: Path,
               mode: str = "fast", enhance: str | None = None, color: float = 0.6,
               progress=None, cancel=None, remove_glasses: bool = True, chosen=None,
               max_seconds: int = MAX_SECONDS, people: list | None = None,
               sources: list | None = None) -> dict:
    """מחליף את הפנים הגדולות בכל פריים. progress(done, total) נקרא מדי פעם.

    chosen: None = הפנים הגדולות. "all" = כל הפנים בכל פריים (גם מי שנכנס באמצע).
    אדם מהסריקה = רק הוא, לפי טביעת הפנים שלו - לאורך כל הסרטון, גם אם הוא זז, יוצא וחוזר או עובר ליד
    אחרים. people (כל האנשים מהסריקה) עוזר לא להתבלבל: פנים שדומות יותר למישהו אחר לא יוחלפו.

    cancel: threading.Event - אם הוא מופעל, העיבוד נעצר (Cancelled) והקובץ החלקי נמחק.
    """
    cfg = MODES[mode]
    info = probe(in_path)
    fps = min(cfg["fps"], info["fps"])
    w, h = _out_size(info["width"], info["height"], cfg["short_side"])
    seconds = min(info["duration"] or max_seconds, max_seconds)
    total = max(1, int(round(seconds * fps)))
    enhance = enhance if cfg["enhance"] else None

    decoder = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-t", str(max_seconds), "-i", str(in_path),
         "-vf", f"fps={fps},scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    encoder = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
         "-t", str(max_seconds), "-i", str(in_path),
         "-map", "0:v:0", "-map", "1:a:0?",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart", str(out_path)],
        stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    frame_bytes = w * h * 3
    done = swapped = 0
    kps_s = None      # מיקום הפנים אחרי החלקה
    stats_s = None    # צבע העור בתוצאה אחרי החלקה
    body_s = None     # צבע העור של האדם בסרטון (מצב "כמו הגוף") אחרי החלקה
    missing = 0
    tracks = None if chosen is None else []  # אנשים שעוקבים אחריהם כרגע
    picked = [chosen] if isinstance(chosen, dict) else chosen if isinstance(chosen, list) else []
    others = [p["emb"] for p in (people or []) if not any(p is c for c in picked)]
    try:
        while True:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            raw = decoder.stdout.read(frame_bytes)
            if len(raw) < frame_bytes:
                break
            img = Image.frombytes("RGB", (w, h), raw)
            faces = swapper.detect(np.asarray(img))
            if tracks is not None:  # אדם שנבחר / כולם: מעקב
                if chosen == "all":
                    _follow_all(faces[:PICK_LIMIT], tracks)
                else:  # אדם אחד, או כמה אנשים שכל אחד מקבל פנים משלו (sources)
                    _follow_people(swapper, img, faces, tracks, picked, others, sources)
                frame = _swap_tracked(swapper, src, img, tracks, enhance, color, remove_glasses)
                if frame is None:
                    frame = raw
                else:
                    swapped += 1
                encoder.stdin.write(frame)
                done += 1
                if progress:
                    progress(done, total)
                continue
            if faces:
                bbox, kps, score = faces[0]
                # אם הפנים קפצו רחוק (תנועה מהירה / סצנה חדשה) - לא מחליקים
                if kps_s is not None:
                    eye_d = np.linalg.norm(kps[1] - kps[0])
                    if np.abs(kps - kps_s).max() < eye_d * 0.5:
                        kps = KPS_SMOOTH * kps + (1 - KPS_SMOOTH) * kps_s
                kps_s, missing = kps, 0
            elif kps_s is not None and missing < HOLD_FRAMES:
                missing += 1
            else:
                kps_s, stats_s, body_s = None, None, None

            if kps_s is not None:
                face = [(None, kps_s, 1.0)]
                result, _ = swapper.swap_image(src, img, face, enhance, 0, redetect=False,
                                               remove_glasses=remove_glasses)
                if color == fs.BODY:
                    body_s = _smooth(fs._skin_stats(np.asarray(img), kps_s), body_s)
                if color == fs.BODY or color > 0:
                    stats = fs._skin_stats(result, kps_s)
                    if stats is not None:
                        stats_s = _smooth(stats, stats_s)
                        want, strength = (body_s, 1.0) if color == fs.BODY else (src.stats, color)
                        result = fs._color_transfer(result, kps_s, want, strength, stats_s)
                frame = result.clip(0, 255).astype(np.uint8).tobytes()
                swapped += 1
            else:
                frame = raw
            encoder.stdin.write(frame)
            done += 1
            if progress:
                progress(done, total)
        encoder.stdin.close()
        err = encoder.stderr.read().decode(errors="replace")
        if encoder.wait() != 0:
            raise RuntimeError(f"ffmpeg encode failed: {err[-500:]}")
    except BaseException:
        out_path.unlink(missing_ok=True)  # לא משאירים קובץ חלקי
        raise
    finally:
        for proc in (decoder, encoder):
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    if done == 0:
        raise ValueError("no frames decoded")
    if swapped == 0:
        out_path.unlink(missing_ok=True)
        raise NoFaceInVideo()
    return {"frames": done, "swapped": swapped, "fps": fps, "size": (w, h),
            "trimmed": info["duration"] > max_seconds + 0.5}


def _smooth(stats, prev):
    """ממוצע נע של צבע עור (לאורך הסרטון) - שהצבע לא יהבהב בין פריימים."""
    if stats is None:
        return prev
    if prev is None:
        return stats
    return tuple(STATS_SMOOTH * a + (1 - STATS_SMOOTH) * b for a, b in zip(stats, prev))


# ---------- מעקב אחרי פנים שנבחרו ----------

def _center(face) -> np.ndarray:
    b = face[0]
    return np.array([(b[0] + b[2]) / 2, (b[1] + b[3]) / 2])


def _new_track(face) -> dict:
    return {"c": _center(face), "s": face[0][2] - face[0][0], "kps_s": face[1], "stats": None, "body": None,
            "miss": 0}


def _radius(tr) -> float:
    return tr["s"] * (0.6 + 0.3 * min(tr["miss"], 6))  # כשהפנים "נעלמות" לרגע - מחפשים רחוק יותר


def _follow(tr, face) -> None:
    """מעדכן מעקב לפנים שנמצאו בפריים הזה (עם החלקה נגד רעידות)."""
    bbox, kps, _ = face
    eye_d = np.linalg.norm(kps[1] - kps[0])
    if np.abs(kps - tr["kps_s"]).max() < eye_d * 0.5:
        kps = KPS_SMOOTH * kps + (1 - KPS_SMOOTH) * tr["kps_s"]
    tr.update(kps_s=kps, c=_center(face), s=bbox[2] - bbox[0], miss=0)


def _follow_all(faces, tracks) -> None:
    """כולם: כל פנים ממשיכות את המעקב הכי קרוב אליהן; פנים חדשות (מישהו נכנס) פותחות מעקב חדש."""
    used = set()
    for tr in tracks:
        best, best_d = None, _radius(tr)
        for i, f in enumerate(faces):
            d = np.linalg.norm(_center(f) - tr["c"])
            if i not in used and d < best_d:
                best, best_d = i, d
        if best is None:
            tr["miss"] += 1
        else:
            used.add(best)
            _follow(tr, faces[best])
    tracks.extend(_new_track(f) for i, f in enumerate(faces) if i not in used)


def _follow_people(swapper, img, faces, tracks, persons, others, sources=None) -> None:
    """לכל אדם שנבחר: בכל פריים מחפשים את הפנים שלו לפי טביעת הפנים - לא לפי המקום.

    פנים שדומות יותר למישהו אחר (גם לאדם אחר שנבחר) לא נחשבות שלו - כך שני אנשים לא מתחלפים ביניהם.
    sources: פנים מקור לכל אדם (באותו סדר), או None = כולם מקבלים את אותן פנים.
    """
    embs = [swapper.embedding(img, f[1]) for f in faces]
    for k, person in enumerate(persons):
        rivals = others + [p["emb"] for j, p in enumerate(persons) if j != k]
        tr = next((t for t in tracks if t.get("who", 0) == k), None)
        best, best_sim = None, -1.0
        for f, e in zip(faces, embs):
            sim = float(e @ person["emb"])
            if any(float(e @ o) > sim for o in rivals):  # דומות יותר למישהו אחר מהסרטון
                continue
            near = tr is not None and np.linalg.norm(_center(f) - tr["c"]) < _radius(tr)
            if (sim >= TRACK_SIM or (near and sim >= NEAR_SIM)) and sim > best_sim:
                best, best_sim = f, sim
        if best is None:
            if tr is not None:
                tr["miss"] += 1
        elif tr is None:
            tr = _new_track(best)
            if len(persons) > 1:
                tr["who"] = k
            if sources:
                tr["src"] = sources[k]
            tracks.append(tr)
        else:
            _follow(tr, best)


def _swap_tracked(swapper, src, img, tracks, enhance, color, remove_glasses) -> bytes | None:
    """מחליף את הפנים של כל מי שעוקבים אחריו (גם כמה פריימים אחרי שנעלם לרגע).

    מעקב עם "src" מקבל את הפנים שלו; השאר - את src.
    """
    tracks[:] = [tr for tr in tracks if tr["miss"] <= HOLD_FRAMES]
    if not tracks:
        return None
    # אותו אדם סומן פעמיים (שני מספרים): מעקב "מחכה" שיושב על פנים שמעקב אחר תפס עכשיו - לא מחליפים פעמיים
    found = [tr for tr in tracks if tr["miss"] == 0 and "who" in tr]
    tracks[:] = [tr for tr in tracks if tr["miss"] == 0 or "who" not in tr or
                 not any(o.get("src") is tr.get("src") and np.linalg.norm(o["c"] - tr["c"]) < _radius(tr)
                         for o in found)]
    groups: dict[int, list] = {}
    for tr in tracks:
        groups.setdefault(id(tr.get("src", src)), []).append(tr)
    frame = np.asarray(img)
    cur = img
    for active in groups.values():
        source = active[0].get("src", src)
        result, _ = swapper.swap_image(source, cur, [(None, tr["kps_s"], 1.0) for tr in active], enhance, 0,
                                       redetect=False, remove_glasses=remove_glasses)
        if color == fs.BODY or color > 0:
            for tr in active:
                if color == fs.BODY:
                    tr["body"] = _smooth(fs._skin_stats(frame, tr["kps_s"]), tr["body"])
                stats = fs._skin_stats(result, tr["kps_s"])
                if stats is not None:
                    tr["stats"] = _smooth(stats, tr["stats"])
                    want, strength = (tr["body"], 1.0) if color == fs.BODY else (source.stats, color)
                    result = fs._color_transfer(result, tr["kps_s"], want, strength, tr["stats"])
        result = result.clip(0, 255).astype(np.uint8)
        cur = Image.fromarray(result)
    return result.tobytes()


# ---------- כמה אנשים שנבחרו (אולי עם פנים שונות): תצוגה מקדימה ----------

def preview_groups(swapper: fs.FaceSwapper, groups: list, sc: dict, in_path: Path,
                   mode: str = "fast", enhance: str | None = None, color: float = 0.6) -> tuple[bytes, float]:
    """תצוגה מקדימה כשנבחרו כמה מספרים: groups = [(פנים מקור, [אנשים מהסריקה]), ...].

    מחפשים פריים שבו מופיע לפחות אחד מכל קבוצה (וכמה שיותר מהנבחרים). אם אין כזה -
    כל קבוצה בפריים שלה, זה ליד זה. מחזיר (JPEG, כמה שניות לקח פריים אחד).
    """
    import time
    from io import BytesIO

    enhance = enhance if MODES[mode]["enhance"] else None
    remove_glasses = sc["remove_glasses"]
    persons = [p for _, ps in groups for p in ps]
    sources = [src for src, ps in groups for _ in ps]
    gid = [i for i, (_, ps) in enumerate(groups) for _ in ps]
    seen: dict[int, list] = {}  # שנייה -> [אילו קבוצות, כמה נבחרים]
    for k, p in enumerate(persons):
        for sec in set(p["seconds"]):
            entry = seen.setdefault(sec, [set(), 0])
            entry[0].add(gid[k])
            entry[1] += 1
    best = max(seen, key=lambda sec: (len(seen[sec][0]), seen[sec][1], -sec)) if seen else None
    tracks: list = []
    img = None
    if best is not None and len(seen[best][0]) == len(groups):
        img = _frame_at(in_path, best, sc["size"])
    if img is not None:
        others = [p["emb"] for p in sc["people"] if not any(p is c for c in persons)]
        _follow_people(swapper, img, swapper.detect(np.asarray(img)), tracks, persons, others, sources)
    started = time.monotonic()
    if {gid[t.get("who", 0)] for t in tracks} == set(range(len(groups))):  # כל הקבוצות באותו פריים
        out_img = Image.frombytes("RGB", img.size,
                                  _swap_tracked(swapper, None, img, tracks, enhance, color, remove_glasses))
        took = time.monotonic() - started
    else:  # לא מופיעים יחד - כל קבוצה בפריים שלה (האדם שנראה הכי הרבה)
        parts = []
        for source, members in groups:
            person = max(members, key=lambda p: p["n"])
            result, _ = swapper.swap_image(source, person["img"], [person["face"]], enhance, color,
                                           redetect=False, remove_glasses=remove_glasses)
            parts.append(Image.fromarray(result.clip(0, 255).astype(np.uint8)))
        took = time.monotonic() - started
        height = min(480, *(im.height for im in parts))
        parts = [im.resize((max(1, im.width * height // im.height), height)) for im in parts]
        out_img = Image.new("RGB", (sum(im.width for im in parts) + 8 * (len(parts) - 1), height), (40, 40, 40))
        x = 0
        for im in parts:
            out_img.paste(im, (x, 0))
            x += im.width + 8
    out = BytesIO()
    out_img.save(out, "JPEG", quality=92)
    return out.getvalue(), took


def _frame_at(in_path: Path, second: int, size: tuple[int, int]) -> Image.Image | None:
    """פריים אחד מהסרטון, באותו גודל כמו בסריקה (הסריקה לוקחת פריים אחד לשנייה)."""
    w, h = size
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(in_path), "-vf", f"fps=1,select=eq(n\\,{second}),scale={w}:{h}",
         "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True).stdout
    if len(raw) < w * h * 3:
        return None
    return Image.frombytes("RGB", (w, h), raw[:w * h * 3])
