"""✂️ עריכת סרטון: בוחרים סרטון (מהטלפון או בטלגרם), כותבים קטעים, ומקבלים סרטון מחובר."""

import asyncio
import shutil
import tempfile
import threading
import time
from pathlib import Path

from telegram import InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from common import (
    BACK_HOME_KB, CANCEL_KB, STOP_KB, TG_DOWNLOAD_LIMIT, TG_UPLOAD_LIMIT, _active_cancels, _drop_video_job,
    _swap_lock, after_result_kb, btn, log,
)

EDIT_STEPS = ("edit_pick", "edit_segments", "edit_confirm")

PICK_KB = InlineKeyboardMarkup([[btn("📂 בחר סרטון מהטלפון", "edit:list")], [btn("❌ ביטול", "cancel")]])
CONFIRM_KB = InlineKeyboardMarkup([[btn("✅ צור את הסרטון", "edit:go"), btn("✏️ שנה קטעים", "edit:redo")],
                                   [btn("❌ ביטול", "cancel")]])
SWAP_CONFIRM_KB = InlineKeyboardMarkup([[btn("✅ חתוך וחפש פנים", "edit:go"), btn("✏️ שנה קטעים", "edit:redo")],
                                        [btn("❌ ביטול", "cancel")]])

STORAGE_HELP = (
    "📂 לבוט עוד אין גישה לגלריה של הטלפון.\n\n"
    "ב-Termux הרץ פעם אחת:\n"
    "termux-setup-storage\n"
    "ואשר את ההרשאה בחלון שנפתח. אחר כך לחץ שוב על '📂 בחר סרטון מהטלפון'.\n\n"
    "(או שלח כאן סרטון קטן, עד 20MB)"
)


def _segments_text(duration: float, swap: bool = False) -> str:
    import editor
    from flow_swap import CS_MAX
    return (f"🎬 אורך הסרטון: {editor.fmt(duration)}\n\n"
            "✍️ כתוב את הקטעים שתרצה, התחלה-סוף, מופרדים בפסיק (או קטע בכל שורה). למשל:\n"
            "0:00-0:10, 9:50-10:10, 19:30-20:00\n\n"
            "הקטעים יחוברו לפי הסדר שכתבת."
            + (f"\n⏱️ בהחלפת פנים: עד {editor.fmt(CS_MAX)} ביחד." if swap else ""))


def _drop_workdir(context) -> None:
    workdir = context.chat_data.pop("edit_workdir", None)
    if workdir:
        shutil.rmtree(workdir, ignore_errors=True)


async def start_edit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    _drop_video_job(context)
    _drop_workdir(context)
    context.user_data.clear()
    context.user_data["step"] = "edit_pick"
    await update.effective_chat.send_message(
        "✂️ עריכת סרטון\n\n"
        "בוחרים סרטון, כותבים אילו קטעים לקחת ממנו, ומקבלים סרטון אחד מחובר (עם הסאונד).\n\n"
        "1️⃣ בחר סרטון מהטלפון, או שלח כאן סרטון (עד 20MB).", reply_markup=PICK_KB)


async def on_edit_button(update: Update, context: ContextTypes.DEFAULT_TYPE, action: str) -> None:
    query, ud = update.callback_query, context.user_data
    step = ud.get("step")
    if action == "list" and step == "edit_pick":
        await query.answer()
        await _show_list(update, context)
    elif action.startswith("f:") and step == "edit_pick" and ud.get("edit_files"):
        files = ud["edit_files"]
        n = action[2:]
        if not n.isdigit() or not 1 <= int(n) <= len(files):
            await query.answer("הבחירה הזו כבר לא בתוקף")
            return
        await query.answer(f"סרטון {n}")
        try:
            await query.edit_message_reply_markup(None)
        except BadRequest:
            pass
        await _use_video(update, context, Path(files[int(n) - 1]))
    elif action == "redo" and step == "edit_confirm":
        await query.answer()
        ud["step"] = "edit_segments"
        await update.effective_chat.send_message(_segments_text(ud["edit_dur"], bool(ud.get("swap_sources"))),
                                                reply_markup=CANCEL_KB)
    elif action == "go" and step == "edit_confirm":
        await query.answer()
        try:
            await query.edit_message_reply_markup(None)
        except BadRequest:
            pass
        job = {k: ud[k] for k in ("edit_src", "edit_info", "edit_segments")}
        sources = ud.get("swap_sources")
        ud.clear()
        if sources:  # ✂️🎭 חיתוך + החלפת פנים
            from flow_swap import cut_and_scan
            await cut_and_scan(update, context, dict(job, swap_sources=sources))
        else:
            await _run(update, context, job)
    else:
        await query.answer("הבחירה הזו כבר לא בתוקף")


async def _show_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    import editor
    import video
    chat = update.effective_chat
    if not editor.storage_ready():
        await chat.send_message(STORAGE_HELP, reply_markup=PICK_KB)
        return
    status = await chat.send_message("📂 מחפש סרטונים בטלפון...")
    files = await asyncio.to_thread(editor.recent_videos)
    if not files:
        await status.edit_text("😕 לא מצאתי סרטונים בטלפון (DCIM, Movies, Download...). אפשר לשלוח סרטון כאן.",
                               reply_markup=PICK_KB)
        return

    def info_of(p):
        try:
            return video.probe(p)["duration"]
        except Exception:
            return 0.0
    durations = [await asyncio.to_thread(info_of, p) for p in files]
    picture = await asyncio.to_thread(editor.sheet, files, durations)
    lines = []
    for i, (p, dur) in enumerate(zip(files, durations), 1):
        st = p.stat()
        when = time.strftime("%d.%m %H:%M", time.localtime(st.st_mtime))
        lines.append(f"{i}. {editor.fmt(dur) if dur else '?'} · {when} · {st.st_size / 1024 / 1024:.0f}MB")
    context.user_data["edit_files"] = [str(p) for p in files]
    nums = [btn(str(i), f"edit:f:{i}") for i in range(1, len(files) + 1)]
    rows = [nums[i:i + 5] for i in range(0, len(nums), 5)] + [[btn("❌ ביטול", "cancel")]]
    await status.delete()
    await chat.send_photo(picture, caption="📂 הסרטונים האחרונים בטלפון:\n\n" + "\n".join(lines) +
                          "\n\nאיזה סרטון לערוך?", reply_markup=InlineKeyboardMarkup(rows))


async def edit_video_received(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """סרטון שנשלח בטלגרם (עד 20MB)."""
    msg = update.message
    media = msg.video or msg.video_note or msg.animation or msg.document
    if media.file_size and media.file_size > TG_DOWNLOAD_LIMIT:
        await msg.reply_text(
            f"😕 הסרטון גדול מדי לטלגרם ({media.file_size / 1024 / 1024:.0f}MB, עד 20MB).\n"
            "בחר אותו ישירות מהטלפון:", reply_markup=PICK_KB)
        return
    _drop_workdir(context)
    workdir = Path(tempfile.mkdtemp(prefix="swapvideo_"))
    context.chat_data["edit_workdir"] = str(workdir)
    status = await msg.reply_text("📥 מוריד את הסרטון...")
    path = workdir / "in.mp4"
    await (await media.get_file()).download_to_drive(path)
    await status.delete()
    await _use_video(update, context, path)


async def _use_video(update: Update, context: ContextTypes.DEFAULT_TYPE, path: Path) -> None:
    import video
    chat, ud = update.effective_chat, context.user_data
    try:
        info = await asyncio.to_thread(video.probe, path)
    except video.FfmpegMissing:
        await chat.send_message("❌ חסר ffmpeg. ב-Termux הרץ: pkg install ffmpeg", reply_markup=BACK_HOME_KB)
        return
    except Exception:
        log.exception("לא הצלחתי לקרוא סרטון לעריכה")
        await chat.send_message("😕 לא הצלחתי לקרוא את הסרטון הזה. נסה סרטון אחר.", reply_markup=PICK_KB)
        return
    if not info["duration"]:
        await chat.send_message("😕 לא הצלחתי לדעת מה אורך הסרטון. נסה סרטון אחר.", reply_markup=PICK_KB)
        return
    ud.update(step="edit_segments", edit_src=str(path), edit_info=info, edit_dur=info["duration"])
    ud.pop("edit_files", None)
    await chat.send_message(_segments_text(info["duration"], bool(ud.get("swap_sources"))), reply_markup=CANCEL_KB)


async def on_edit_text(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    """הקטעים שנכתבו -> סיכום ואישור."""
    import editor
    ud = context.user_data
    try:
        segments = editor.parse_segments(text, ud["edit_dur"])
    except editor.BadSegments as e:
        await update.message.reply_text(f"😕 {e}\n\nנסה שוב, למשל: 0:00-0:10, 9:50-10:10", reply_markup=CANCEL_KB)
        return
    swap = bool(ud.get("swap_sources"))
    if swap:
        from flow_swap import CS_MAX
        if editor.total(segments) > CS_MAX + 0.5:
            await update.message.reply_text(
                f"😕 סך כל הקטעים {editor.fmt(editor.total(segments))}, ובהחלפת פנים אפשר עד "
                f"{editor.fmt(CS_MAX)} ביחד (אחרת זה לוקח יותר מדי זמן בטלפון).\n\nכתוב קטעים קצרים יותר:",
                reply_markup=CANCEL_KB)
            return
    ud.update(step="edit_confirm", edit_segments=segments)
    lines = [f"{i}. {editor.fmt(s)}–{editor.fmt(e)} ({editor.fmt(e - s)})" for i, (s, e) in enumerate(segments, 1)]
    await update.message.reply_text(
        f"✂️ {len(segments)} {'קטע' if len(segments) == 1 else 'קטעים'}:\n" + "\n".join(lines) +
        f"\n\n⏱️ אורך הסרטון החדש: {editor.fmt(editor.total(segments))}",
        reply_markup=SWAP_CONFIRM_KB if swap else CONFIRM_KB)


async def _run(update: Update, context: ContextTypes.DEFAULT_TYPE, job: dict) -> None:
    import editor
    chat = update.effective_chat
    cancel = threading.Event()
    context.chat_data["video_cancel"] = cancel  # כדי ש'⛔ עצור' יעבוד
    _active_cancels.add(cancel)
    saved = editor.storage_ready()
    status = await chat.send_message("✂️ חותך ומחבר...", reply_markup=STOP_KB)
    try:
        if _swap_lock.locked():
            await status.edit_text("⏳ ממתין שעבודה קודמת תסתיים...", reply_markup=STOP_KB)
        async with _swap_lock:  # אחד בכל פעם, כדי לא להעמיס על הטלפון
            if cancel.is_set():
                raise editor.Cancelled()
            if saved:  # בתוך התור - כדי ששני סרטונים לא יקבלו אותו שם
                out_path = editor.out_path()
            else:
                workdir = context.chat_data.get("edit_workdir") or tempfile.mkdtemp(prefix="swapvideo_")
                context.chat_data["edit_workdir"] = workdir
                out_path = Path(workdir) / "edit.mp4"
            out_path.parent.mkdir(parents=True, exist_ok=True)
            loop = asyncio.get_running_loop()
            started, last = time.monotonic(), [0.0]
            pending = []

            def progress(done: float, want: float) -> None:
                now = time.monotonic()
                if cancel.is_set() or now - last[0] < 5 or not done:
                    return
                last[0] = now
                left = (now - started) / done * max(0.0, want - done)
                text = (f"✂️ חותך ומחבר... {min(99, int(done * 100 / want))}%\n"
                        f"(נשארו בערך {max(1, round(left / 60))} דק')")
                pending.append(asyncio.run_coroutine_threadsafe(status.edit_text(text, reply_markup=STOP_KB), loop))

            try:
                await asyncio.to_thread(editor.cut, Path(job["edit_src"]), job["edit_segments"], out_path,
                                        job["edit_info"], progress, cancel)
            finally:
                await asyncio.gather(*(asyncio.wrap_future(f) for f in pending), return_exceptions=True)
        took = (time.monotonic() - started) / 60
        size = out_path.stat().st_size
        if saved:
            await asyncio.to_thread(editor.media_scan, out_path)
        where = f"\n💾 נשמר בטלפון: Movies/mybot/{out_path.name}" if saved else ""
        length = editor.fmt(editor.total(job["edit_segments"]))
        n = len(job["edit_segments"])
        if size > TG_UPLOAD_LIMIT:
            await status.edit_text(
                f"✅ הסרטון מוכן ({length}, {size / 1024 / 1024:.0f}MB), אבל הוא גדול מ-50MB ולכן טלגרם לא מאפשר "
                f"לבוט לשלוח אותו." + (where or "\n😕 ואין לבוט גישה לגלריה כדי לשמור אותו (termux-setup-storage)."),
                reply_markup=after_result_kb("edit"))
            return
        await status.edit_text("📤 שולח...")
        await chat.send_action("upload_video")
        with out_path.open("rb") as f:
            await chat.send_video(
                f, caption=f"✅ הנה! {n} {'קטע' if n == 1 else 'קטעים'}, {length} ({took:.1f} דק'){where}",
                supports_streaming=True, read_timeout=300, write_timeout=300, reply_markup=after_result_kb("edit"))
        await status.delete()
    except editor.Cancelled:
        await status.edit_text("⛔ העיבוד נעצר.", reply_markup=after_result_kb("edit"))
    except Exception as e:
        if type(e).__name__ == "FfmpegMissing":
            await status.edit_text("❌ חסר ffmpeg. ב-Termux הרץ: pkg install ffmpeg", reply_markup=BACK_HOME_KB)
        else:
            log.exception("עריכת סרטון נכשלה")
            await status.edit_text("❌ משהו השתבש בעריכה. נסה שוב.", reply_markup=after_result_kb("edit"))
    finally:
        _active_cancels.discard(cancel)
        if context.chat_data.get("video_cancel") is cancel:
            context.chat_data.pop("video_cancel", None)
        _drop_workdir(context)
