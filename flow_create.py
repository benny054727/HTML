"""יצירה וסגנון: יצירה עם AI, תמונה ל-3D, הפיכה לאנימה."""

import asyncio
import shutil
import tempfile
import threading
import time
from pathlib import Path

from telegram import InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from common import (
    BACK_HOME_KB, CANCEL_KB, STOP_KB, TG_DOWNLOAD_LIMIT, TG_UPLOAD_LIMIT, _Stopped, _active_cancels, _color,
    _download, _enhance, _flush, _load_swapper, _swap_lock, after_result_kb, btn, log,
)

_anime = None  # הפיכה לאנימה - נטען רק כשצריך


# ---------- יצירה עם AI ----------

AI_PROMPT_TEXT = (
    "✅ קיבלתי.\n\n2️⃣ עכשיו כתוב מה אתה רוצה בתמונה (בעברית או באנגלית). למשל:\n"
    "• על חוף הים בשקיעה\n"
    "• on a beach at sunset\n"
    "• as an astronaut on the moon\n"
    "• in a suit at a wedding\n"
    "• as a superhero, comic book style"
)


AI_AGAIN_KB = InlineKeyboardMarkup([[btn("🔁 תיאור אחר", "ai:again"), btn("🏠 תפריט ראשי", "home")]])


async def on_ai_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE, scene: str) -> None:
    msg = update.message
    import aigen  # נטען רק כשצריך
    import translate

    if len(scene) > 300:
        await msg.reply_text("✏️ התיאור ארוך מדי. נסה תיאור קצר יותר (עד 300 תווים):", reply_markup=CANCEL_KB)
        return
    if translate.has_hebrew(scene):  # מודל היצירה מבין רק אנגלית - מתרגמים כאן בטלפון
        if not translate.model_ready():
            await msg.reply_text(
                "✏️ מודל התרגום עוד לא הורד, אז בינתיים צריך לכתוב באנגלית. נסה שוב:\n\n"
                "(להורדה ב-Termux, פקודה אחת בכל פעם:\n./stop.sh\npython translate.py get\n./run.sh --background)",
                reply_markup=CANCEL_KB)
            return
        status = await msg.reply_text("🔤 מתרגם לאנגלית...")
        try:
            english = await asyncio.to_thread(translate.translate, scene)
        except Exception:
            log.exception("תרגום נכשל")
            await status.edit_text("😕 התרגום נכשל. נסה שוב, או כתוב את התיאור באנגלית:", reply_markup=CANCEL_KB)
            return
        await status.edit_text(f"🔤 תרגמתי: {english}")
        scene = english
    if aigen.blocked(scene):
        await msg.reply_text("😕 את התיאור הזה אני לא יוצר עם פנים של אדם אמיתי. נסה תיאור אחר:",
                             reply_markup=CANCEL_KB)
        return

    source = context.user_data.get("source")
    context.user_data.clear()
    enhance = None if _enhance(context) == "off" else _enhance(context)
    color = _color(context) / 100
    cancel = threading.Event()
    context.chat_data["video_cancel"] = cancel  # כפתור 'עצור' עובד גם כאן
    _active_cancels.add(cancel)
    workdir = Path(tempfile.mkdtemp(prefix="swapvideo_"))  # אותה קידומת - מתנקה אוטומטית בהפעלה
    status = await msg.reply_text("⏳ ממתין...", reply_markup=STOP_KB)
    try:
        if _swap_lock.locked():
            await status.edit_text("⏳ ממתין שעבודה קודמת תסתיים...", reply_markup=STOP_KB)
        async with _swap_lock:
            if cancel.is_set():
                raise _Stopped()
            swapper = await asyncio.to_thread(_load_swapper)
            loop = asyncio.get_running_loop()

            def progress(attempt: int, tries: int) -> None:
                text = ("🎨 יוצר את התמונה... (בערך דקה)" if attempt == 1 else
                        f"🎨 לא יצאו פנים ברורות, מנסה שוב ({attempt}/{tries})...")
                asyncio.run_coroutine_threadsafe(status.edit_text(text, reply_markup=STOP_KB), loop)

            image, swapped, secs = await asyncio.to_thread(
                aigen.create, swapper, source, scene, workdir, enhance, color, cancel, progress)
        await status.delete()
        if swapped:
            caption = f"✅ הנה! ({secs:.0f} שניות)"
        else:
            caption = ("😕 בתמונה שנוצרה אין פנים ברורות, אז לא הוחלפו פנים.\n"
                       "זו התמונה שנוצרה. נסה תיאור שבו האדם קרוב יותר, למשל close-up.")
        await msg.reply_photo(image, caption=caption, reply_markup=AI_AGAIN_KB)
    except Exception as e:
        name = type(e).__name__
        if name in ("Cancelled", "_Stopped"):
            await status.edit_text("⛔ נעצר.", reply_markup=AI_AGAIN_KB)
        elif name == "ModelMissing":
            await status.edit_text(
                "❌ מודל היצירה עוד לא הורד. ב-Termux, פקודה אחת בכל פעם:\n"
                "./stop.sh\npython imagegen.py run\n./run.sh --background",
                reply_markup=BACK_HOME_KB)
        elif name == "NoFaceError":
            await status.edit_text("😕 לא מצאתי פנים בתמונה ששלחת. נסה תמונה אחרת.",
                                   reply_markup=after_result_kb("ai"))
        elif isinstance(e, FileNotFoundError):
            await status.edit_text(f"❌ חסרים קבצי המודלים: {e}\n\nב-Termux הרץ: python download_models.py",
                                   reply_markup=BACK_HOME_KB)
        else:
            log.exception("יצירה עם AI נכשלה")
            await status.edit_text("❌ משהו השתבש ביצירה (אולי חסר זיכרון). נסה שוב.", reply_markup=AI_AGAIN_KB)
    finally:
        _active_cancels.discard(cancel)
        if context.chat_data.get("video_cancel") is cancel:
            context.chat_data.pop("video_cancel", None)
        shutil.rmtree(workdir, ignore_errors=True)


# ---------- תמונה ל-3D ----------


def result_3d_kb(strength: float) -> InlineKeyboardMarkup:
    import style3d
    row = []
    if strength > style3d.MIN_STRENGTH:
        row.append(btn("🔽 פחות 3D (יותר דומה)", "3d:less"))
    if strength < style3d.MAX_STRENGTH:
        row.append(btn("🔼 יותר 3D", "3d:more"))
    return InlineKeyboardMarkup([row, [btn("🧸 תמונה אחרת", "go:3d"), btn("🏠 תפריט ראשי", "home")]])


async def run_3d(update: Update, context: ContextTypes.DEFAULT_TYPE, photo: bytes, strength: float) -> None:
    import aigen
    import style3d

    chat = update.effective_chat
    context.chat_data["last_3d"] = {"photo": photo, "strength": strength}  # בשביל 'פחות/יותר 3D'
    cancel = threading.Event()
    context.chat_data["video_cancel"] = cancel  # כפתור 'עצור' עובד גם כאן
    _active_cancels.add(cancel)
    workdir = Path(tempfile.mkdtemp(prefix="swapvideo_"))  # אותה קידומת - מתנקה אוטומטית בהפעלה
    status = await chat.send_message("⏳ ממתין...", reply_markup=STOP_KB)
    try:
        if _swap_lock.locked():
            await status.edit_text("⏳ ממתין שעבודה קודמת תסתיים...", reply_markup=STOP_KB)
        async with _swap_lock:
            if cancel.is_set():
                raise _Stopped()
            if not style3d.model_ready():
                raise aigen.ModelMissing()
            text = (f"🧸 מצייר ב-3D (עוצמה {int(strength * 100)}%)... בערך 3-6 דקות")
            if style3d.needs_download():
                text = "⬇️ פעם ראשונה: מוריד עוד חלק קטן של המודל (~100MB), ואז מצייר..."
            await status.edit_text(text, reply_markup=STOP_KB)
            image, secs = await asyncio.to_thread(style3d.make, photo, workdir, strength, cancel)
        await status.delete()
        await chat.send_photo(image, caption=f"🧸 הנה! (עוצמה {int(strength * 100)}%, {secs:.0f} שניות)",
                              reply_markup=result_3d_kb(strength))
    except Exception as e:
        name = type(e).__name__
        if name in ("Cancelled", "_Stopped"):
            await status.edit_text("⛔ נעצר.", reply_markup=result_3d_kb(strength))
        elif isinstance(e, aigen.ModelMissing):
            await status.edit_text(
                "❌ מודל היצירה עוד לא הורד. ב-Termux, פקודה אחת בכל פעם:\n"
                "./stop.sh\npython imagegen.py run\n./run.sh --background",
                reply_markup=BACK_HOME_KB)
        else:
            log.exception("תמונה ל-3D נכשלה")
            await status.edit_text("❌ משהו השתבש (אולי חסר זיכרון או אינטרנט בפעם הראשונה). נסה שוב.",
                                   reply_markup=result_3d_kb(strength))
    finally:
        _active_cancels.discard(cancel)
        if context.chat_data.get("video_cancel") is cancel:
            context.chat_data.pop("video_cancel", None)
        shutil.rmtree(workdir, ignore_errors=True)


# ---------- הפיכה לאנימה ----------


def _load_anime():
    global _anime
    if _anime is None:
        import anime
        _anime = anime.Anime()
    return _anime


def anime_result_kb(style: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[btn("🔁 עוד אחד", f"anime:{style}"), btn("🌸 סגנון אחר", "go:anime")],
                                 [btn("🏠 תפריט ראשי", "home")]])


async def show_anime_styles(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    import anime
    context.user_data.clear()
    rows = [[btn(label, f"anime:{key}")] for key, (label, _, _) in anime.STYLES.items()]
    await update.effective_chat.send_message(
        "🌸 הפוך לאנימה - בחר סגנון:\n(הכל רץ כאן בטלפון)",
        reply_markup=InlineKeyboardMarkup(rows + [[btn("❌ ביטול", "cancel")]]))


def _anime_missing_text(name: str) -> str:
    return (f"❌ מודל האנימה חסר ({name}). ב-Termux, פקודה אחת בכל פעם:\n"
            "./stop.sh\npython download_models.py\n./run.sh --background")


async def anime_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    style = context.user_data["style"]
    data = await _download(update)
    status = await msg.reply_text("🌸 הופך לאנימה...")
    await msg.chat.send_action("upload_photo")
    try:
        async with _swap_lock:  # אחד בכל פעם, כדי לא להעמיס על הטלפון
            conv = await asyncio.to_thread(_load_anime)
            result = await asyncio.to_thread(conv.photo, data, style)
    except FileNotFoundError as e:
        await status.edit_text(_anime_missing_text(str(e)), reply_markup=BACK_HOME_KB)
        return
    except Exception:
        log.exception("המרה לאנימה נכשלה")
        await status.edit_text("❌ משהו השתבש. נסה תמונה אחרת.", reply_markup=anime_result_kb(style))
        return
    await status.delete()
    await msg.reply_photo(result, caption="🌸 הנה!", reply_markup=anime_result_kb(style))


async def anime_video(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    style = context.user_data["style"]
    media = msg.video or msg.video_note or msg.animation or msg.document
    if media.file_size and media.file_size > TG_DOWNLOAD_LIMIT:
        await msg.reply_text(f"😕 הסרטון גדול מדי ({media.file_size / 1024 / 1024:.0f}MB). "
                             "טלגרם מאפשר לבוט לקבל עד 20MB. שלח סרטון קצר יותר.", reply_markup=CANCEL_KB)
        return
    import anime

    cancel = threading.Event()
    context.chat_data["video_cancel"] = cancel  # כפתור 'עצור' עובד גם כאן
    _active_cancels.add(cancel)
    workdir = Path(tempfile.mkdtemp(prefix="swapvideo_"))  # אותה קידומת - מתנקה אוטומטית בהפעלה
    in_path, out_path = workdir / "in.mp4", workdir / "out.mp4"
    status = await msg.reply_text("📥 מוריד את הסרטון...", reply_markup=STOP_KB)
    try:
        await (await media.get_file()).download_to_drive(in_path)
        if _swap_lock.locked():
            await status.edit_text("⏳ ממתין שעבודה קודמת תסתיים...", reply_markup=STOP_KB)
        async with _swap_lock:
            if cancel.is_set():
                raise _Stopped()
            conv = await asyncio.to_thread(_load_anime)
            loop = asyncio.get_running_loop()
            started, last = time.monotonic(), [0.0, -1]
            pending = []

            def progress(done: int, total: int) -> None:
                now = time.monotonic()
                pct = min(99, done * 100 // total)
                if cancel.is_set() or now - last[0] < 5 or pct == last[1]:
                    return
                last[0], last[1] = now, pct
                left = (now - started) / done * max(0, total - done)
                text = f"🌸 הופך לאנימה... {pct}%\n({done}/{total} פריימים, נשארו בערך {left / 60:.0f} דק')"
                pending.append(asyncio.run_coroutine_threadsafe(status.edit_text(text, reply_markup=STOP_KB), loop))

            try:
                info = await asyncio.to_thread(conv.video, in_path, out_path, style, progress, cancel)
            except Exception:
                await _flush(pending)
                raise
            except BaseException:
                cancel.set()
                for f in pending:
                    f.cancel()
                raise
            await _flush(pending)
        if out_path.stat().st_size > TG_UPLOAD_LIMIT:
            await status.edit_text("😕 הסרטון שיצא גדול מ-50MB. נסה סרטון קצר יותר.",
                                   reply_markup=anime_result_kb(style))
            return
        await status.edit_text("📤 שולח...")
        caption = f"🌸 הנה! ({info['frames']} פריימים, {info['seconds'] / 60:.1f} דק')"
        if info["trimmed"]:
            caption += f"\n✂️ הסרטון נחתך ל-{anime.MAX_SECONDS} השניות הראשונות."
        with out_path.open("rb") as f:
            await msg.reply_video(f, caption=caption, supports_streaming=True, read_timeout=300,
                                  write_timeout=300, reply_markup=anime_result_kb(style))
        await status.delete()
    except FileNotFoundError as e:
        await status.edit_text(_anime_missing_text(str(e)), reply_markup=BACK_HOME_KB)
    except Exception as e:
        name = type(e).__name__
        if name in ("Cancelled", "_Stopped"):
            await status.edit_text("⛔ נעצר.", reply_markup=anime_result_kb(style))
        elif name == "FfmpegMissing":
            await status.edit_text("❌ חסר ffmpeg. ב-Termux: pkg install ffmpeg", reply_markup=BACK_HOME_KB)
        else:
            log.exception("המרת סרטון לאנימה נכשלה")
            await status.edit_text("❌ משהו השתבש בעיבוד הסרטון. נסה שוב.", reply_markup=anime_result_kb(style))
    finally:
        _active_cancels.discard(cancel)
        if context.chat_data.get("video_cancel") is cancel:
            context.chat_data.pop("video_cancel", None)
        shutil.rmtree(workdir, ignore_errors=True)
