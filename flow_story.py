"""סיפור בסרטון (תמונות + שורות), ובחירת אדם בתמונה קבוצתית (גם לסיפור בהודעות)."""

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
    BACK_HOME_KB, CANCEL_KB, CONSENT, PICK_LIMIT, STOP_KB, TG_UPLOAD_LIMIT, _Stopped, _active_cancels, _color_arg,
    _download, _drop_video_job, _enhance, _flush, _glasses, _load_swapper, _swap_lock, btn, log,
)


STORY_KB = InlineKeyboardMarkup([[btn("🎬 סיימתי - צור סרטון", "story:done")],
                                 [btn("↩️ מחק אחרונה", "story:undo"), btn("❌ ביטול", "cancel")]])
STORY_MUSIC_KB = InlineKeyboardMarkup([[btn("🎵 הוסף מוזיקה", "story:music"), btn("🎬 בלי מוזיקה", "story:nomusic")],
                                       [btn("↩️ חזרה לתמונות", "story:back")]])
STORY_RESULT_KB = InlineKeyboardMarkup([[btn("📖 סיפור חדש", "go:story"), btn("🏠 תפריט ראשי", "home")]])


def _story_items(context) -> list[dict]:
    # לפי מספר ההודעה: גם תמונות שנשלחו יחד כאלבום נשארות בסדר הנכון
    return sorted(context.user_data.get("story", []), key=lambda it: it["mid"])


def _story_summary(context) -> str:
    items = _story_items(context)
    lines = [f"{i}. {it['caption'] or '(בלי שורה)'}" for i, it in enumerate(items, 1)]
    return "📖 הסיפור עד עכשיו:\n" + "\n".join(lines[-10:]) + (f"\n... (סה\"כ {len(items)})" if len(items) > 10 else "")


async def story_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.clear()
    _drop_video_job(context)
    await update.effective_chat.send_message(
        "📖 סיפור בסרטון - בחר סוג:",
        reply_markup=InlineKeyboardMarkup([[btn("📖 סיפור רגיל", "story:type:plain")],
                                           [btn("🔄 סיפור עם החלפת פנים", "story:type:face")],
                                           [btn("❌ ביטול", "cancel")]]))


async def _story_begin(update: Update, context: ContextTypes.DEFAULT_TYPE, face: bool) -> None:
    import story
    context.user_data.clear()
    if face:  # קודם תמונת הפנים, אחר כך תמונות הסיפור
        context.user_data.update(step="story_face", story=[])
        text = ("🔄 סיפור עם החלפת פנים\n\n1️⃣ שלח עכשיו תמונה של הפנים - "
                "אותן אשים בכל תמונות הסיפור (רק הפנים הגדולות בכל תמונה).")
        last = context.chat_data.get("last_source")
        if last:
            await update.effective_chat.send_photo(
                last, caption=f"{text}\n\n🙂 או להשתמש בפנים מהפעם הקודמת:\n\n{CONSENT}",
                reply_markup=InlineKeyboardMarkup([[btn("🙂 להשתמש בפנים האלה", "src:last")],
                                                   [btn("❌ ביטול", "cancel")]]))
        else:
            await update.effective_chat.send_message(f"{text}\n\n{CONSENT}", reply_markup=CANCEL_KB)
        return
    context.user_data.update(step="story", story=[])
    await update.effective_chat.send_message(
        "📖 סיפור בסרטון\n\n"
        "שלח תמונות אחת אחרי השנייה (עד {}). לכל תמונה:\n"
        "• כתוב את השורה בכיתוב של התמונה, או\n"
        "• שלח את השורה בהודעה מיד אחרי התמונה.\n\n"
        "כל תמונה תופיע {} שניות, בסרטון אנכי. כשתסיים - לחץ 'סיימתי'.".format(story.MAX_PHOTOS, story.SECONDS),
        reply_markup=CANCEL_KB)


STORY_PHOTOS_TEXT = ("✅ קיבלתי את הפנים.\n\n2️⃣ עכשיו שלח את תמונות הסיפור, אחת אחרי השנייה. לכל תמונה:\n"
                     "• כתוב את השורה בכיתוב של התמונה, או\n"
                     "• שלח את השורה בהודעה מיד אחרי התמונה.\n\nכשתסיים - לחץ 'סיימתי'.")


async def story_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    import story
    msg = update.message
    items = context.user_data.setdefault("story", [])
    if len(items) >= story.MAX_PHOTOS:
        await msg.reply_text(f"📖 אפשר עד {story.MAX_PHOTOS} תמונות. לחץ 'סיימתי'.", reply_markup=STORY_KB)
        return
    item = {"mid": msg.message_id, "data": await _download(update), "caption": (msg.caption or "").strip()}
    items.append(item)
    n = len(items)
    if context.user_data.get("source") and await _story_pick(update, context, item, n):
        return  # תמונה קבוצתית - נשלחה הודעת בחירה / זיהוי
    if msg.caption:
        text = f"✅ תמונה {n}: {msg.caption.strip()}\n\nשלח את התמונה הבאה, או לחץ 'סיימתי'."
    else:
        text = f"✅ תמונה {n} נשמרה.\n✏️ כתוב עכשיו שורה לתמונה הזו (או שלח את התמונה הבאה)."
    await msg.reply_text(text, reply_markup=STORY_KB)


async def story_caption(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    items = _story_items(context)
    if not items:
        await update.message.reply_text("📷 קודם שלח תמונה, ואז את השורה שלה.", reply_markup=CANCEL_KB)
        return
    if len(text) > 200:
        await update.message.reply_text("✏️ השורה ארוכה מדי (עד 200 תווים). נסה קצרה יותר.", reply_markup=STORY_KB)
        return
    items[-1]["caption"] = text  # השורה שייכת לתמונה האחרונה
    await update.message.reply_text(f"✏️ תמונה {len(items)}: {text}\n\nשלח את התמונה הבאה, או לחץ 'סיימתי'.",
                                    reply_markup=STORY_KB)


async def story_button(update: Update, context: ContextTypes.DEFAULT_TYPE, action: str) -> None:
    query = update.callback_query
    chat = update.effective_chat
    if action.startswith("type:"):
        await _story_begin(update, context, face=action == "type:face")
        return
    step = context.user_data.get("step")
    if step not in ("story", "story_music"):
        await chat.send_message("⏳ פג תוקף. להתחלה מחדש:", reply_markup=STORY_RESULT_KB)
        return
    items = _story_items(context)
    if action == "undo":
        if items:
            context.user_data["story"].remove(items[-1])
        await chat.send_message(_story_summary(context) if len(items) > 1 else "↩️ נמחקה. שלח תמונה.",
                                reply_markup=STORY_KB)
    elif action == "done":
        if not items:
            await chat.send_message("📷 עוד לא נשלחו תמונות.", reply_markup=STORY_KB)
            return
        pending = [str(i) for i, it in enumerate(items, 1) if it.get("faces") and it.get("chosen") is None]
        if pending:
            await chat.send_message(f"👥 עוד לא בחרת את מי להחליף בתמונות: {', '.join(pending)}.\n"
                                    "בחר בכפתורים שמתחת לתמונות האלה, ואז לחץ 'סיימתי'.", reply_markup=STORY_KB)
            return
        context.user_data["step"] = "story_music"
        await chat.send_message(f"{_story_summary(context)}\n\n🎵 להוסיף מוזיקת רקע?", reply_markup=STORY_MUSIC_KB)
    elif action == "back":
        context.user_data["step"] = "story"
        await chat.send_message("📷 אפשר להמשיך לשלוח תמונות.", reply_markup=STORY_KB)
    elif action == "music":
        await chat.send_message("🎵 שלח עכשיו קובץ שמע (שיר, הקלטה או הודעה קולית, עד 20MB).",
                                reply_markup=STORY_MUSIC_KB)
    elif action == "nomusic":
        await story_make(update, context, None)


async def story_make(update: Update, context: ContextTypes.DEFAULT_TYPE, music: Path | None,
                     workdir: Path | None = None) -> None:
    import story
    chat = update.effective_chat
    chosen_list = [it.get("chosen") for it in _story_items(context)]
    items = [(it["data"], it["caption"]) for it in _story_items(context)]
    face = context.user_data.get("source")  # סיפור עם החלפת פנים
    context.user_data.clear()
    enhance = None if _enhance(context) == "off" else _enhance(context)
    color = _color_arg(context)
    remove_glasses = True if _glasses(context) == "always" else None
    workdir = workdir or Path(tempfile.mkdtemp(prefix="swapvideo_"))  # מתנקה אוטומטית בהפעלה
    out = workdir / "story.mp4"
    cancel = threading.Event()
    context.chat_data["video_cancel"] = cancel  # כפתור 'עצור' עובד גם כאן
    _active_cancels.add(cancel)
    status = await chat.send_message(f"🎬 יוצר את הסרטון מ-{len(items)} תמונות...", reply_markup=STOP_KB)
    try:
        if _swap_lock.locked():
            await status.edit_text("⏳ ממתין שעבודה קודמת תסתיים...", reply_markup=STOP_KB)
        async with _swap_lock:
            if cancel.is_set():
                raise _Stopped()
            swapped = 0
            if face:  # שלב 1: החלפת הפנים בכל תמונה
                await status.edit_text("🔄 טוען מודלים...", reply_markup=STOP_KB)
                swapper = await asyncio.to_thread(_load_swapper)
                src = await asyncio.to_thread(swapper.prepare_source, face)
                new_items = []
                for i, ((data, caption), chosen) in enumerate(zip(items, chosen_list), 1):
                    if cancel.is_set():
                        raise _Stopped()
                    await status.edit_text(f"🔄 מחליף פנים... תמונה {i}/{len(items)}", reply_markup=STOP_KB)
                    result = await asyncio.to_thread(swapper.swap_prepared, src, data, enhance, color, remove_glasses,
                                                     chosen)
                    swapped += result is not None
                    new_items.append((result or data, caption))  # בלי פנים - התמונה נשארת כמו שהיא
                items = new_items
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
                total = await asyncio.to_thread(story.make_story, items, out, workdir, music, story.SECONDS,
                                                progress, cancel)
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
            await status.edit_text("😕 הסרטון יצא גדול מ-50MB. נסה פחות תמונות.", reply_markup=STORY_RESULT_KB)
            return
        await status.edit_text("📤 שולח...")
        with out.open("rb") as f:
            caption = f"📖 הנה הסיפור! ({len(items)} תמונות, {total:.0f} שניות)"
            if face:
                caption += f"\n🔄 הוחלפו פנים ב-{swapped} מתוך {len(items)} תמונות"
                if swapped < len(items):
                    caption += " (בשאר לא נמצאו פנים)"
            await chat.send_video(f, caption=caption,
                                  supports_streaming=True, read_timeout=300, write_timeout=300,
                                  reply_markup=STORY_RESULT_KB)
        await status.delete()
    except Exception as e:
        if type(e).__name__ in ("Cancelled", "_Stopped"):
            await status.edit_text("⛔ נעצר.", reply_markup=STORY_RESULT_KB)
        elif type(e).__name__ == "NoFaceError":
            await status.edit_text("😕 לא מצאתי פנים בתמונת הפנים ששלחת. נסה שוב עם תמונה אחרת.",
                                   reply_markup=STORY_RESULT_KB)
        elif isinstance(e, FileNotFoundError):
            await status.edit_text(f"❌ חסרים קבצי המודלים: {e}\n\nב-Termux הרץ: python download_models.py",
                                   reply_markup=BACK_HOME_KB)
        else:
            log.exception("יצירת סיפור נכשלה")
            hint = " (אולי קובץ השמע לא נתמך)" if music else ""
            await status.edit_text(f"❌ משהו השתבש ביצירת הסרטון{hint}. נסה שוב.", reply_markup=STORY_RESULT_KB)
    finally:
        _active_cancels.discard(cancel)
        if context.chat_data.get("video_cancel") is cancel:
            context.chat_data.pop("video_cancel", None)
        shutil.rmtree(workdir, ignore_errors=True)


# ---------- בחירת אדם בתמונה קבוצתית ----------


def _pick_rows(item: dict, prefix: str = "spick") -> list:
    nums = [btn(str(i), f"{prefix}:{item['mid']}:{i}") for i in range(1, len(item["faces"]) + 1)]
    rows = [nums[i:i + 5] for i in range(0, len(nums), 5)]
    rows.append([btn("👥 כולם", f"{prefix}:{item['mid']}:all")])
    return rows


async def _story_pick(update: Update, context: ContextTypes.DEFAULT_TYPE, item: dict, n: int,
                      prefix: str = "spick", kb: InlineKeyboardMarkup | None = None) -> bool:
    """בסיפור עם החלפת פנים: אם בתמונה יש כמה אנשים - מזהה לבד את מי שנבחר קודם, או שואל."""
    import faceswap
    chat = update.effective_chat
    async with _swap_lock:
        swapper = await asyncio.to_thread(_load_swapper)
        faces = await asyncio.to_thread(swapper.faces_for_pick, item["data"], PICK_LIMIT)
        if len(faces) <= 1:
            return False
        item["faces"], item["chosen"] = faces, None
        known = context.user_data.get("story_known", [])
        found = await asyncio.to_thread(swapper.identify, item["data"], faces, known)
        numbered = await asyncio.to_thread(faceswap.number_faces, item["data"], faces)
    kb = kb or STORY_KB
    if prefix == "spick":
        line = f"\n✏️ שורה: {item['caption']}" if item["caption"] else "\n✏️ אפשר לכתוב עכשיו שורה לתמונה הזו."
    else:
        line = ""
    if found:  # זיהינו את מי שבחרת בתמונה קודמת
        item["chosen"] = [faces[i] for i in found]
        who = ", ".join(str(i + 1) for i in found)
        await chat.send_photo(
            numbered,
            caption=f"✅ תמונה {n}: זיהיתי את מי שבחרת קודם - מספר {who}.{line}",
            reply_markup=InlineKeyboardMarkup(
                [[btn("🔄 לא נכון, אבחר בעצמי", f"{prefix}:{item['mid']}:redo")]] + list(kb.inline_keyboard)))
    else:
        await chat.send_photo(numbered, caption=f"👥 בתמונה {n} יש {len(faces)} אנשים. את מי להחליף?",
                              reply_markup=InlineKeyboardMarkup(_pick_rows(item, prefix)))
    return True


async def story_pick_button(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str) -> None:
    """spick/cpick:<mid>:<מספר|all|redo> - בחירת אדם בתמונה של סיפור (spick) או של סיפור בהודעות (cpick)."""
    query = update.callback_query
    prefix, mid, choice = data.split(":")
    is_chat = prefix == "cpick"
    items = [m for m in context.user_data.get("chat_msgs", []) if m.get("data")] if is_chat else _story_items(context)
    item = next((it for it in items if str(it["mid"]) == mid and it.get("faces")), None)
    steps = ("chat", "chat_music") if is_chat else ("story", "story_music")
    if item is None or context.user_data.get("step") not in steps:
        await query.answer("פג תוקף")
        return
    n = (context.user_data["chat_msgs"].index(item) if is_chat else items.index(item)) + 1
    if choice == "redo":
        item["chosen"] = None
        await query.answer()
        await update.effective_chat.send_message(f"👥 {'הודעה' if is_chat else 'תמונה'} {n}: את מי להחליף?",
                                                 reply_markup=InlineKeyboardMarkup(_pick_rows(item, prefix)))
        return
    faces = item["faces"]
    item["chosen"] = faces if choice == "all" else [faces[int(choice) - 1]]
    await query.answer("👥 כולם" if choice == "all" else f"אדם {choice}")
    try:
        await query.edit_message_reply_markup(None)
    except BadRequest:
        pass
    if choice != "all":  # זוכרים את האדם הזה, כדי לזהות אותו לבד בתמונות הבאות
        async with _swap_lock:
            swapper = await asyncio.to_thread(_load_swapper)
            emb = await asyncio.to_thread(swapper.face_embedding, item["data"], item["chosen"][0])
        context.user_data.setdefault("story_known", []).append(emb)
    who = "כולם" if choice == "all" else f"אדם {choice}"
    if is_chat:
        from flow_chat import _chat_next_text, chat_kb  # (כאן כדי לא ליצור ייבוא מעגלי)
        await update.effective_chat.send_message(f"✅ הודעה {n}: יוחלף {who}.\n\n{_chat_next_text(context)}",
                                                 reply_markup=chat_kb(context))
        return
    line = f"\n✏️ שורה: {item['caption']}" if item["caption"] else "\n✏️ אפשר לכתוב עכשיו שורה לתמונה הזו."
    await update.effective_chat.send_message(f"✅ תמונה {n}: {who}.{line}\n\nשלח את התמונה הבאה, או לחץ 'סיימתי'.",
                                             reply_markup=STORY_KB)
