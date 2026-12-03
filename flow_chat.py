"""סיפור בהודעות: שיחה בין שני אנשים, שהופכת לסרטון."""

import asyncio
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path

from telegram import InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from common import (
    BACK_HOME_KB, CANCEL_KB, CONSENT, STOP_KB, TG_UPLOAD_LIMIT, _Stopped, _active_cancels, _color_arg, _download,
    _drop_video_job, _enhance, _flush, _glasses, _load_swapper, _mark, _swap_lock, btn, log,
)
from flow_story import _story_pick


CHAT_MUSIC_KB = InlineKeyboardMarkup([[btn("🎵 הוסף מוזיקה", "chat:music"), btn("🎬 בלי מוזיקה", "chat:nomusic")],
                                      [btn("↩️ חזרה להודעות", "chat:back")]])
CHAT_RESULT_KB = InlineKeyboardMarkup([[btn("💬 סיפור חדש", "go:chat"), btn("🏠 תפריט ראשי", "home")]])


def _chat_names(context) -> list[str]:
    return context.user_data.get("chat_names") or ["?", "?"]


def chat_kb(context) -> InlineKeyboardMarkup:
    names, nxt = _chat_names(context), context.user_data.get("chat_next", 0)
    return InlineKeyboardMarkup([
        [btn(_mark(nxt == 0, f"{names[0]} (ימין)"), "chat:side:0"),
         btn(_mark(nxt == 1, f"{names[1]} (שמאל)"), "chat:side:1")],
        [btn("📄 מסך חדש", "chat:break"), btn("↩️ מחק אחרונה", "chat:undo")],
        [btn("🎬 סיימתי - צור סרטון", "chat:done"), btn("❌ ביטול", "cancel")],
    ])


def _chat_next_text(context) -> str:
    import chatstory
    names = _chat_names(context)
    text = f"✍️ ההודעה הבאה: {names[context.user_data.get('chat_next', 0)]} (אפשר לשנות בכפתורים)"
    if context.user_data.get("chat_break"):
        text += "\n📄 ההודעה הבאה תתחיל מסך חדש"
    msgs = context.user_data.get("chat_msgs", [])
    if msgs:
        text += f"\n📊 {len(msgs)} הודעות, {chatstory.count_screens(_chat_render_msgs(msgs), names)}/{chatstory.MAX_SCREENS} מסכים"
    return text


def _chat_intro(context) -> str:
    names, face = _chat_names(context), context.user_data.get("chat_face_side")
    swap = (f"🔄 בתמונות ש{names[face]} שולח/ת יוחלפו הפנים.\n" if face is not None else "")
    return ("3️⃣ עכשיו כתוב את השיחה - כל הודעה שתשלח לי = הודעה בסיפור:\n"
            "• טקסט = הודעת טקסט\n"
            "• תמונה = הודעה עם תמונה (אפשר עם כיתוב). בסרטון היא תוצג גם בגדול\n"
            f"{swap}"
            "• אחרי כל הודעה הצד מתחלף לבד - הכפתורים קובעים מי שולח את הבאה\n"
            "• אימוג'י לא יופיעו בסרטון (אין להם צורה בגופן)\n\n" + _chat_next_text(context))


def _chat_render_msgs(msgs: list[dict]) -> list[dict]:
    return [{"side": m["side"], "text": m["text"], "photo": m.get("data"), "new_screen": m.get("new_screen")}
            for m in msgs]


async def chat_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.clear()
    _drop_video_job(context)
    context.user_data.update(step="chat_names", chat_msgs=[], chat_next=0)
    rows = []
    last = context.chat_data.get("chat_names")
    if last:
        rows.append([btn(f"👥 כמו בפעם הקודמת: {last[0]}, {last[1]}", "chat:lastnames")])
    rows.append([btn("❌ ביטול", "cancel")])
    await update.effective_chat.send_message(
        "💬 סיפור בהודעות\n\n1️⃣ כתוב את שני השמות, עם פסיק ביניהם. למשל:\nדני, מיכל\n\n"
        "הראשון יופיע בצד ימין, השני בצד שמאל.", reply_markup=InlineKeyboardMarkup(rows))


async def chat_set_names(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    import chatstory
    parts = [chatstory.clean_text(p) for p in re.split(r"[,\n،]+", text)]
    parts = [p for p in parts if p]
    if len(parts) == 1 and len(parts[0].split()) == 2:  # "דני מיכל" בלי פסיק
        parts = parts[0].split()
    if len(parts) != 2 or any(len(p) > chatstory.NAME_MAX for p in parts):
        await update.message.reply_text(
            f"✏️ צריך בדיוק שני שמות (עד {chatstory.NAME_MAX} תווים כל אחד), עם פסיק ביניהם. למשל:\nדני, מיכל",
            reply_markup=CANCEL_KB)
        return
    await _chat_names_chosen(update, context, parts)


async def _chat_names_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE, names: list[str]) -> None:
    context.user_data.update(chat_names=names, step="chat_who")
    context.chat_data["chat_names"] = names  # לפעם הבאה
    await update.effective_chat.send_message(
        f"✅ {names[0]} (ימין) ו-{names[1]} (שמאל).\n\n2️⃣ של מי הפנים שיוחלפו בתמונות?",
        reply_markup=InlineKeyboardMarkup([
            [btn(f"🔄 {names[0]}", "chat:face:0"), btn(f"🔄 {names[1]}", "chat:face:1")],
            [btn("🚫 בלי החלפת פנים", "chat:face:none")],
            [btn("❌ ביטול", "cancel")]]))


async def chat_add(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str = "", photo: bool = False) -> None:
    """הודעה חדשה בסיפור: טקסט, או תמונה (עם כיתוב אם יש)."""
    import chatstory
    msg = update.message
    if photo:
        text = msg.caption or ""
    if len(text) > chatstory.MAX_TEXT:
        await msg.reply_text(f"✏️ ההודעה ארוכה מדי (עד {chatstory.MAX_TEXT} תווים).", reply_markup=chat_kb(context))
        return
    clean = chatstory.clean_text(text)
    if not clean and not photo:
        await msg.reply_text("😕 ההודעה ריקה (אימוג'י לא מופיעים בסרטון). כתוב טקסט:", reply_markup=chat_kb(context))
        return
    side = context.user_data.get("chat_next", 0)
    item = {"mid": msg.message_id, "side": side, "text": clean, "data": await _download(update) if photo else None,
            "new_screen": context.user_data.pop("chat_break", False), "caption": clean}
    msgs = context.user_data.setdefault("chat_msgs", [])
    names = _chat_names(context)
    screens = await asyncio.to_thread(chatstory.count_screens, _chat_render_msgs(msgs + [item]), names)
    if screens > chatstory.MAX_SCREENS:
        if item["new_screen"]:
            context.user_data["chat_break"] = True
        await msg.reply_text(f"📄 הגעת למקסימום ({chatstory.MAX_SCREENS} מסכים, כולל מסך גדול לכל תמונה).\n"
                             "לחץ 'סיימתי', או מחק הודעה.", reply_markup=chat_kb(context))
        return
    msgs.append(item)
    context.user_data["chat_next"] = 1 - side  # בשיחה הצד מתחלף
    n = len(msgs)
    if photo and context.user_data.get("source") and side == context.user_data.get("chat_face_side"):
        if await _story_pick(update, context, item, n, prefix="cpick", kb=chat_kb(context)):
            return  # כמה אנשים בתמונה - נשלחה בחירה / זיהוי
    shown = ("📷 תמונה" + (f": {clean}" if clean else "")) if photo else clean
    if len(shown) > 60:
        shown = shown[:60] + "..."
    await msg.reply_text(f"✅ {n}. {names[side]}: {shown}\n\n{_chat_next_text(context)}", reply_markup=chat_kb(context))


async def chat_button(update: Update, context: ContextTypes.DEFAULT_TYPE, action: str) -> None:
    chat = update.effective_chat
    step = context.user_data.get("step")
    if action == "lastnames" and step == "chat_names" and context.chat_data.get("chat_names"):
        await _chat_names_chosen(update, context, list(context.chat_data["chat_names"]))
        return
    if action.startswith("face:") and step == "chat_who":
        choice = action[5:]
        if choice == "none":
            context.user_data.update(chat_face_side=None, step="chat")
            await chat.send_message(_chat_intro(context), reply_markup=chat_kb(context))
            return
        side = int(choice)
        context.user_data.update(chat_face_side=side, step="chat_face")
        text = f"🔄 שלח עכשיו תמונה של הפנים של {_chat_names(context)[side]} - אותן אשים בתמונות שלו/ה."
        last = context.chat_data.get("last_source")
        if last:
            await chat.send_photo(last, caption=f"{text}\n\n🙂 או להשתמש בפנים מהפעם הקודמת:\n\n{CONSENT}",
                                  reply_markup=InlineKeyboardMarkup([[btn("🙂 להשתמש בפנים האלה", "src:last")],
                                                                     [btn("❌ ביטול", "cancel")]]))
        else:
            await chat.send_message(f"{text}\n\n{CONSENT}", reply_markup=CANCEL_KB)
        return
    if step not in ("chat", "chat_music"):
        await chat.send_message("⏳ פג תוקף. להתחלה מחדש:", reply_markup=CHAT_RESULT_KB)
        return
    msgs = context.user_data.setdefault("chat_msgs", [])
    if action.startswith("side:"):
        context.user_data["chat_next"] = int(action[5:])
        await chat.send_message(_chat_next_text(context), reply_markup=chat_kb(context))
    elif action == "break":
        if not msgs:
            await chat.send_message("📄 עוד אין הודעות - המסך הראשון כבר חדש 🙂", reply_markup=chat_kb(context))
            return
        context.user_data["chat_break"] = True
        await chat.send_message(_chat_next_text(context), reply_markup=chat_kb(context))
    elif action == "undo":
        if msgs:
            last = msgs.pop()
            context.user_data["chat_next"] = last["side"]
            context.user_data["chat_break"] = bool(last.get("new_screen"))
            text = f"↩️ נמחקה הודעה {len(msgs) + 1}."
        else:
            text = "📭 אין הודעות למחוק."
        await chat.send_message(f"{text}\n\n{_chat_next_text(context)}", reply_markup=chat_kb(context))
    elif action == "done":
        if not msgs:
            await chat.send_message("💬 עוד לא נשלחו הודעות.", reply_markup=chat_kb(context))
            return
        pending = [str(i) for i, m in enumerate(msgs, 1) if m.get("faces") and m.get("chosen") is None]
        if pending:
            await chat.send_message(f"👥 עוד לא בחרת את מי להחליף בהודעות: {', '.join(pending)}.\n"
                                    "בחר בכפתורים שמתחת לתמונות האלה, ואז לחץ 'סיימתי'.", reply_markup=chat_kb(context))
            return
        context.user_data["step"] = "chat_music"
        await chat.send_message(f"💬 {len(msgs)} הודעות.\n\n🎵 להוסיף מוזיקת רקע?", reply_markup=CHAT_MUSIC_KB)
    elif action == "back":
        context.user_data["step"] = "chat"
        await chat.send_message("💬 אפשר להמשיך לשלוח הודעות.\n\n" + _chat_next_text(context),
                                reply_markup=chat_kb(context))
    elif action == "music":
        await chat.send_message("🎵 שלח עכשיו קובץ שמע (שיר, הקלטה או הודעה קולית, עד 20MB).",
                                reply_markup=CHAT_MUSIC_KB)
    elif action == "nomusic":
        await chat_make(update, context, None)


async def chat_make(update: Update, context: ContextTypes.DEFAULT_TYPE, music: Path | None,
                    workdir: Path | None = None) -> None:
    import chatstory
    chat = update.effective_chat
    msgs = context.user_data.get("chat_msgs", [])
    names = _chat_names(context)
    face, face_side = context.user_data.get("source"), context.user_data.get("chat_face_side")
    context.user_data.clear()
    enhance = None if _enhance(context) == "off" else _enhance(context)
    color = _color_arg(context)
    remove_glasses = True if _glasses(context) == "always" else None
    workdir = workdir or Path(tempfile.mkdtemp(prefix="swapvideo_"))  # מתנקה אוטומטית בהפעלה
    out = workdir / "chat.mp4"
    cancel = threading.Event()
    context.chat_data["video_cancel"] = cancel  # כפתור 'עצור' עובד גם כאן
    _active_cancels.add(cancel)
    status = await chat.send_message(f"🎬 יוצר את הסרטון מ-{len(msgs)} הודעות...", reply_markup=STOP_KB)
    try:
        if _swap_lock.locked():
            await status.edit_text("⏳ ממתין שעבודה קודמת תסתיים...", reply_markup=STOP_KB)
        async with _swap_lock:
            if cancel.is_set():
                raise _Stopped()
            render = _chat_render_msgs(msgs)
            to_swap = [i for i, m in enumerate(msgs) if face and m.get("data") and m["side"] == face_side]
            swapped = 0
            if to_swap:  # שלב 1: החלפת הפנים בתמונות של בעל/ת הפנים
                await status.edit_text("🔄 טוען מודלים...", reply_markup=STOP_KB)
                swapper = await asyncio.to_thread(_load_swapper)
                src = await asyncio.to_thread(swapper.prepare_source, face)
                for n, i in enumerate(to_swap, 1):
                    if cancel.is_set():
                        raise _Stopped()
                    await status.edit_text(f"🔄 מחליף פנים... תמונה {n}/{len(to_swap)}", reply_markup=STOP_KB)
                    result = await asyncio.to_thread(swapper.swap_prepared, src, msgs[i]["data"], enhance, color,
                                                     remove_glasses, msgs[i].get("chosen"))
                    if result is not None:
                        render[i]["photo"] = result
                        swapped += 1
                if cancel.is_set():
                    raise _Stopped()
                await status.edit_text("🎬 יוצר את הסרטון...", reply_markup=STOP_KB)
            loop = asyncio.get_running_loop()
            last, pending = [0.0, -1], []

            def progress(frac: float) -> None:
                now, pct = time.monotonic(), min(99, int(frac * 100))
                if cancel.is_set() or now - last[0] < 4 or pct == last[1]:
                    return
                last[0], last[1] = now, pct
                pending.append(asyncio.run_coroutine_threadsafe(
                    status.edit_text(f"🎬 יוצר את הסרטון... {pct}%", reply_markup=STOP_KB), loop))

            try:
                total = await asyncio.to_thread(chatstory.make_video, render, names, out, music, progress, cancel)
            except Exception:
                await _flush(pending)
                raise
            except BaseException:
                cancel.set()
                for f in pending:
                    f.cancel()
                raise
            await _flush(pending)
        if out.stat().st_size > TG_UPLOAD_LIMIT:
            await status.edit_text("😕 הסרטון יצא גדול מ-50MB. נסה פחות הודעות.", reply_markup=CHAT_RESULT_KB)
            return
        await status.edit_text("📤 שולח...")
        with out.open("rb") as f:
            caption = f"💬 הנה הסיפור! ({len(msgs)} הודעות, {total:.0f} שניות)"
            if to_swap:
                caption += f"\n🔄 הוחלפו פנים ב-{swapped} מתוך {len(to_swap)} תמונות"
                if swapped < len(to_swap):
                    caption += " (בשאר לא נמצאו פנים)"
            await chat.send_video(f, caption=caption, supports_streaming=True, read_timeout=300, write_timeout=300,
                                  reply_markup=CHAT_RESULT_KB)
        await status.delete()
    except Exception as e:
        if type(e).__name__ in ("Cancelled", "_Stopped"):
            await status.edit_text("⛔ נעצר.", reply_markup=CHAT_RESULT_KB)
        elif type(e).__name__ == "NoFaceError":
            await status.edit_text("😕 לא מצאתי פנים בתמונת הפנים ששלחת. נסה שוב עם תמונה אחרת.",
                                   reply_markup=CHAT_RESULT_KB)
        elif isinstance(e, FileNotFoundError):
            await status.edit_text(f"❌ חסרים קבצי המודלים: {e}\n\nב-Termux הרץ: python download_models.py",
                                   reply_markup=BACK_HOME_KB)
        else:
            log.exception("סיפור בהודעות נכשל")
            hint = " (אולי קובץ השמע לא נתמך)" if music else ""
            await status.edit_text(f"❌ משהו השתבש ביצירת הסרטון{hint}. נסה שוב.", reply_markup=CHAT_RESULT_KB)
    finally:
        _active_cancels.discard(cancel)
        if context.chat_data.get("video_cancel") is cancel:
            context.chat_data.pop("video_cancel", None)
        shutil.rmtree(workdir, ignore_errors=True)
