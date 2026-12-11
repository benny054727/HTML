"""החלפת פנים בתמונה ובסרטון."""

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
    BACK_HOME_KB, CANCEL_KB, CONSENT, PICK_LIMIT, VIDEO_LENGTH_KB, VIDEO_LENGTH_TEXT, STOP_KB, TG_DOWNLOAD_LIMIT, TG_UPLOAD_LIMIT, _Stopped, _active_cancels,
    _color_arg, _drop_video_job, _enhance, _flush, _glasses, _load_swapper, _swap_lock, _video_mode,
    _download, after_result_kb, btn, log,
)


# ---------- תמונה ----------


async def _photo_swap(update: Update, context: ContextTypes.DEFAULT_TYPE, source: bytes, target: bytes,
                      chosen: list | None = None) -> None:
    """החלפה בתמונה. chosen=None: אם יש כמה פנים - קודם שואלים את מי להחליף."""
    chat = update.effective_chat
    status = await chat.send_message("⏳ מחליף פנים... (בפעם הראשונה זה לוקח קצת יותר, כי המודלים נטענים)")
    await chat.send_action("upload_photo")
    try:
        async with _swap_lock:  # אחד בכל פעם, כדי לא להעמיס על הטלפון
            swapper = await asyncio.to_thread(_load_swapper)
            if chosen is None:
                faces = await asyncio.to_thread(swapper.faces_for_pick, target, PICK_LIMIT)
                if len(faces) > 1:  # כמה אנשים - שואלים את מי להחליף
                    import faceswap
                    numbered = await asyncio.to_thread(faceswap.number_faces, target, faces)
                    context.user_data.update(step="pickface", source=source, target=target, faces=faces)
                    await status.delete()
                    nums = [btn(str(i), f"pick:{i}") for i in range(1, len(faces) + 1)]
                    rows = [nums[i:i + 5] for i in range(0, len(nums), 5)]
                    rows.append([btn("👥 כולם", "pick:all"), btn("❌ ביטול", "cancel")])
                    await chat.send_photo(numbered, caption=f"👥 יש בתמונה {len(faces)} אנשים. את מי להחליף?",
                                          reply_markup=InlineKeyboardMarkup(rows))
                    return
            enhance = _enhance(context)
            enhance = None if enhance == "off" else enhance
            color = _color_arg(context)
            # אם מודל החידוד שנבחר לא הורד - מחליפים בלי חידוד ומודיעים
            missing = enhance if enhance and await asyncio.to_thread(swapper.enhancer, enhance) is None else None
            remove_glasses = True if _glasses(context) == "always" else None  # None = אוטומטי
            if chosen:
                result = await asyncio.to_thread(swapper.swap_chosen, source, target, chosen, enhance, color,
                                                 remove_glasses)
            else:
                result, _ = await asyncio.to_thread(swapper.swap_faces, source, target, False, enhance, color,
                                                    remove_glasses)
    except FileNotFoundError as e:
        log.error("חסרים קבצי מודלים: %s", e)
        await status.edit_text(
            f"❌ חסרים קבצי המודלים: {e}\n\n"
            "ב-Termux עצור את הבוט (Ctrl+C) והרץ:\n"
            "python download_models.py",
            reply_markup=BACK_HOME_KB,
        )
        return
    except Exception as e:
        if type(e).__name__ == "NoFaceError":
            which = "בתמונה המקורית" if str(e) == "source" else "בתמונת היעד"
            await status.edit_text(f"😕 לא מצאתי פנים {which}. נסה תמונה אחרת.",
                                   reply_markup=after_result_kb("photo"))
        else:
            log.exception("החלפת פנים נכשלה")
            await status.edit_text("❌ משהו השתבש. נסה שוב.", reply_markup=after_result_kb("photo"))
        return

    await status.delete()
    caption = "✅ הנה!"
    if missing:
        caption += f"\n\n⚠️ מודל החידוד '{missing}' לא הורד, אז התמונה בלי חידוד. ב-Termux הרץ: python download_models.py"
    await chat.send_photo(result, caption=caption, reply_markup=after_result_kb("photo"))


async def on_pick(update: Update, context: ContextTypes.DEFAULT_TYPE, choice: str) -> None:
    """נבחרו פנים (מספר / כולם) בתמונה קבוצתית."""
    query = update.callback_query
    ud = context.user_data
    if ud.get("step") != "pickface":
        await query.answer("פג תוקף - התחל מחדש מהתפריט")
        return
    faces = ud["faces"]
    chosen = faces if choice == "all" else [faces[int(choice) - 1]]
    await query.answer("👥 כולם" if choice == "all" else f"פנים {choice}")
    try:
        await query.edit_message_reply_markup(None)
    except BadRequest:
        pass
    source, target = ud["source"], ud["target"]
    ud.clear()
    await _photo_swap(update, context, source, target, chosen)


# ---------- 2 פרצופים שונים בתמונה אחת ----------

TWO_STEPS = ("two_src1", "two_src2", "two_target", "two_pick")


async def start_two(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """👫 2 פרצופים בתמונה: פנים 1, פנים 2, תמונת יעד, ואז על מי לשים כל אחת."""
    _drop_video_job(context)
    context.user_data.clear()
    context.user_data["step"] = "two_src1"
    await update.effective_chat.send_message(
        "👫 2 פרצופים בתמונה\n\n"
        "כל אחד מ-2 אנשים בתמונה יקבל פנים אחרות.\n\n"
        f"1️⃣ שלח עכשיו את תמונת פנים 1.\n\n{CONSENT}", reply_markup=CANCEL_KB)


async def two_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """תמונה בתוך '2 פרצופים': פנים 1 / פנים 2 / תמונת היעד."""
    ud, chat = context.user_data, update.effective_chat
    step = ud.get("step")
    if step == "two_pick":
        await update.message.reply_text("👥 קודם בחר בכפתורים על מי לשים את הפנים (או ❌ ביטול).")
        return
    image = await _download(update)
    async with _swap_lock:
        swapper = await asyncio.to_thread(_load_swapper)
        if step in ("two_src1", "two_src2"):
            ok = await asyncio.to_thread(swapper.has_face, image)
        else:
            faces = await asyncio.to_thread(swapper.faces_for_pick, image, PICK_LIMIT)
    if ud.get("step") != step:  # בוטל בזמן הבדיקה
        return
    if step in ("two_src1", "two_src2"):
        n = 1 if step == "two_src1" else 2
        if not ok:
            await chat.send_message(f"😕 לא מצאתי פנים בתמונה הזאת. שלח תמונה אחרת של פנים {n}.",
                                    reply_markup=CANCEL_KB)
            return
        ud[f"src{n}"] = image
        if n == 1:
            ud["step"] = "two_src2"
            await chat.send_message("✅ פנים 1 התקבלו.\n\n2️⃣ עכשיו שלח את תמונת פנים 2.", reply_markup=CANCEL_KB)
        else:
            ud["step"] = "two_target"
            await chat.send_message("✅ פנים 2 התקבלו.\n\n"
                                    "3️⃣ עכשיו שלח את התמונה שבה מחליפים (עם לפחות 2 אנשים).", reply_markup=CANCEL_KB)
        return
    if len(faces) < 2:
        await chat.send_message(
            f"😕 מצאתי בתמונה {'אדם אחד' if faces else 'אף פנים'}. צריך תמונה עם לפחות 2 אנשים - שלח תמונה אחרת.",
            reply_markup=CANCEL_KB)
        return
    import faceswap
    numbered = await asyncio.to_thread(faceswap.number_faces, image, faces)
    ud.update(step="two_pick", target=image, faces=faces, first=None)
    await chat.send_photo(numbered, caption=f"👥 יש בתמונה {len(faces)} אנשים.\n\n1️⃣ על מי לשים את פנים 1?",
                          reply_markup=_two_kb(len(faces), None))


def _sel_kb(count: int, selected: list, prefix: str, skip=(), all_button: bool = False) -> InlineKeyboardMarkup:
    """בחירה של כמה מספרים: לחיצה מסמנת ✅ (ולחיצה נוספת מבטלת), ואז 'סיימתי לבחור'."""
    nums = [btn(f"✅ {i}" if i in selected else str(i), f"{prefix}:{i}") for i in range(1, count + 1) if i not in skip]
    rows = [nums[i:i + 5] for i in range(0, len(nums), 5)]
    if selected:
        rows.append([btn("✅ סיימתי לבחור", f"{prefix}:done")])
    rows.append(([btn("👥 כולם", f"{prefix}:all")] if all_button else []) + [btn("❌ ביטול", "vjob:no")])
    return InlineKeyboardMarkup(rows)


def _who(nums: list) -> str:
    return f"אדם {nums[0]}" if len(nums) == 1 else "אנשים " + ", ".join(map(str, nums))


MULTI_HINT = "אפשר לסמן כמה מספרים (למשל אם אותו אדם מופיע פעמיים), ואז '✅ סיימתי לבחור'."


def _two_kb(count: int, skip: int | None, prefix: str = "two") -> InlineKeyboardMarkup:
    nums = [btn(str(i), f"{prefix}:{i}") for i in range(1, count + 1) if i != skip]
    rows = [nums[i:i + 5] for i in range(0, len(nums), 5)]
    rows.append([btn("❌ ביטול", "cancel")])
    return InlineKeyboardMarkup(rows)


async def on_two_pick(update: Update, context: ContextTypes.DEFAULT_TYPE, choice: str) -> None:
    """נבחר על מי לשים את פנים 1 (ואז פנים 2)."""
    query, ud = update.callback_query, context.user_data
    faces = ud.get("faces") or []
    if ud.get("step") != "two_pick" or not choice.isdigit() or not 1 <= int(choice) <= len(faces) \
            or int(choice) == ud.get("first"):
        await query.answer("הבחירה הזו כבר לא בתוקף")
        return
    await query.answer(f"אדם {choice}")
    try:
        await query.edit_message_reply_markup(None)
    except BadRequest:
        pass
    if ud.get("first") is None:
        ud["first"] = int(choice)
        left = [i for i in range(1, len(faces) + 1) if i != ud["first"]]
        if len(left) > 1:  # יש עוד מבחר - שואלים
            await update.effective_chat.send_message(
                f"✅ פנים 1 ← אדם {choice}.\n\n2️⃣ על מי לשים את פנים 2? (המספרים בתמונה למעלה)",
                reply_markup=_two_kb(len(faces), ud["first"]))
            return
        choice = str(left[0])  # נשאר רק אדם אחד - הוא מקבל את פנים 2
    first, second = ud["first"], int(choice)
    pairs = [(ud["src1"], faces[first - 1]), (ud["src2"], faces[second - 1])]
    target = ud["target"]
    ud.clear()
    await _two_swap(update, context, pairs, target, first, second)


async def _two_swap(update: Update, context: ContextTypes.DEFAULT_TYPE, pairs: list, target: bytes,
                    first: int, second: int) -> None:
    chat = update.effective_chat
    status = await chat.send_message(f"⏳ מחליף 2 פרצופים (פנים 1 ← אדם {first}, פנים 2 ← אדם {second})...")
    await chat.send_action("upload_photo")
    try:
        async with _swap_lock:
            swapper = await asyncio.to_thread(_load_swapper)
            enhance = _enhance(context)
            enhance = None if enhance == "off" else enhance
            missing = enhance if enhance and await asyncio.to_thread(swapper.enhancer, enhance) is None else None
            remove_glasses = True if _glasses(context) == "always" else None
            result = await asyncio.to_thread(swapper.swap_pairs, pairs, target, enhance, _color_arg(context),
                                             remove_glasses)
    except FileNotFoundError as e:
        log.error("חסרים קבצי מודלים: %s", e)
        await status.edit_text(f"❌ חסרים קבצי המודלים: {e}\n\nב-Termux הרץ: python download_models.py",
                               reply_markup=BACK_HOME_KB)
        return
    except Exception:
        log.exception("החלפת 2 פרצופים נכשלה")
        await status.edit_text("❌ משהו השתבש. נסה שוב.", reply_markup=after_result_kb("two"))
        return
    await status.delete()
    caption = "✅ הנה! שני האנשים הוחלפו, כל אחד בפנים שלו."
    if missing:
        caption += f"\n\n⚠️ מודל החידוד '{missing}' לא הורד, אז התמונה בלי חידוד."
    await chat.send_photo(result, caption=caption, reply_markup=after_result_kb("two"))


# ---------- 2 פרצופים שונים בסרטון ----------

async def start_vtwo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """👫 2 פרצופים בסרטון: פנים 1, פנים 2, אורך, סרטון, ואז על מי לשים כל אחת."""
    _drop_video_job(context)
    context.user_data.clear()
    context.user_data["step"] = "vt_src1"
    await update.effective_chat.send_message(
        "👫 2 פרצופים בסרטון\n\n"
        "כל אחד מ-2 אנשים בסרטון יקבל פנים אחרות, לאורך כל הסרטון.\n\n"
        f"1️⃣ שלח עכשיו את תמונת פנים 1.\n\n{CONSENT}", reply_markup=CANCEL_KB)


async def vtwo_source(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """תמונת פנים 1 / פנים 2 לסרטון."""
    ud, chat = context.user_data, update.effective_chat
    step = ud.get("step")
    image = await _download(update)
    async with _swap_lock:
        swapper = await asyncio.to_thread(_load_swapper)
        ok = await asyncio.to_thread(swapper.has_face, image)
    if ud.get("step") != step:  # בוטל בזמן הבדיקה
        return
    n = 1 if step == "vt_src1" else 2
    if not ok:
        await chat.send_message(f"😕 לא מצאתי פנים בתמונה הזאת. שלח תמונה אחרת של פנים {n}.", reply_markup=CANCEL_KB)
        return
    ud[f"src{n}"] = image
    if n == 1:
        ud["step"] = "vt_src2"
        await chat.send_message("✅ פנים 1 התקבלו.\n\n2️⃣ עכשיו שלח את תמונת פנים 2.", reply_markup=CANCEL_KB)
    else:
        ud["step"] = "vt_len"
        await chat.send_message(VIDEO_LENGTH_TEXT.replace("✅ קיבלתי.", "✅ פנים 2 התקבלו."),
                                reply_markup=VIDEO_LENGTH_KB)


async def on_vt_pick(update: Update, context: ContextTypes.DEFAULT_TYPE, choice: str) -> None:
    """2 פרצופים בסרטון: מסמנים על מי לשים את פנים 1 (אפשר כמה), 'סיימתי', ואז אותו דבר לפנים 2."""
    query = update.callback_query
    job = context.chat_data.get("video_job")
    people = job["scan"]["people"] if job and job.get("two") and "scan" in job else []
    first = (job.get("first") or []) if people else []
    if not people or job.get("chosen") or not (choice == "done" or (
            choice.isdigit() and 1 <= int(choice) <= len(people) and int(choice) not in first)):
        await query.answer("הבחירה הזו כבר לא בתוקף")
        return
    sel = job.setdefault("sel", [])
    if choice != "done":  # מסמנים / מבטלים סימון
        n = int(choice)
        sel.remove(n) if n in sel else sel.append(n)
        await query.answer(f"✅ אדם {n}" if n in sel else f"בוטל: אדם {n}")
        try:
            await query.edit_message_reply_markup(_sel_kb(len(people), sel, "vt2", first))
        except BadRequest:
            pass
        return
    if not sel:
        await query.answer("קודם סמן לפחות מספר אחד")
        return
    if not first and len(sel) == len(people):
        await query.answer("צריך להשאיר לפחות אדם אחד לפנים 2")
        return
    await query.answer()
    try:
        await query.edit_message_reply_markup(None)
    except BadRequest:
        pass
    chat = update.effective_chat
    if not first:
        job["first"], job["sel"] = sorted(sel), []
        left = [i for i in range(1, len(people) + 1) if i not in job["first"]]
        if len(left) > 1:
            await chat.send_message(f"✅ פנים 1 ← {_who(job['first'])}.\n\n"
                                    f"2️⃣ על מי לשים את פנים 2? (המספרים בתמונה למעלה)\n{MULTI_HINT}",
                                    reply_markup=_sel_kb(len(people), [], "vt2", job["first"]))
            return
        second = left  # נשאר רק אדם אחד - הוא מקבל את פנים 2
    else:
        second = sorted(sel)
    first = job["first"]
    job["pick"] = (first, second)
    job["chosen"] = [people[i - 1] for i in first + second]
    job["src_of"] = [0] * len(first) + [1] * len(second)  # איזה פנים מקור לכל אחד מהנבחרים
    status = await chat.send_message("🔍 מכין תצוגה מקדימה...")
    try:
        async with _swap_lock:
            swapper = await asyncio.to_thread(_load_swapper)
            preview_jpg, sec_per_frame = await _make_preview(swapper, job)
        await status.delete()
        await _send_preview(chat, job, preview_jpg, sec_per_frame)
    except Exception as e:
        _drop_video_job(context)
        await _video_error(status, e, "vtwo")


# ---------- סרטון ----------


def _glasses_line(job: dict) -> str:
    if job["glasses"] == "always":
        return "👓 איכות מלאה"
    if job["remove_glasses"]:
        return "👓 מצב מהיר: זוהו משקפיים - הבוט ימחק אותם"
    return "⚡ מצב מהיר: לא זוהו משקפיים (לדמיון מדויק יותר: 👓 'איכות מלאה')"


async def video_received(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """קיבלנו סרטון להחלפה: מורידים, ושולחים תצוגה מקדימה של פריים אחד לפני העיבוד המלא."""
    msg = update.message
    import video  # noqa: E402 - נטען רק כשצריך
    media = msg.video or msg.video_note or msg.animation or msg.document
    if media.file_size and media.file_size > TG_DOWNLOAD_LIMIT:
        await msg.reply_text(
            f"😕 הסרטון גדול מדי ({media.file_size / 1024 / 1024:.0f}MB). "
            "טלגרם מאפשר לבוט לקבל עד 20MB. שלח סרטון קצר יותר.",
            reply_markup=CANCEL_KB,
        )
        return

    _drop_video_job(context)
    two = context.user_data.get("step") == "vt_video"
    ud = context.user_data
    job = _new_job(context, [ud["src1"], ud["src2"]] if two else [ud["source"]],
                   ud.get("seconds", video.MAX_SECONDS))
    context.user_data.clear()
    cancel = threading.Event()
    context.chat_data["video_cancel"] = cancel  # כדי ש'עצור' יעבוד גם בזמן התצוגה המקדימה
    _active_cancels.add(cancel)

    status = await msg.reply_text("📥 מוריד את הסרטון...", reply_markup=STOP_KB)
    keep = False
    try:
        await (await media.get_file()).download_to_drive(job["in_path"])
        if _swap_lock.locked():
            await status.edit_text("⏳ ממתין שעבודה קודמת תסתיים...", reply_markup=STOP_KB)
        async with _swap_lock:
            if cancel.is_set():
                raise _Stopped()
            keep = await _scan_and_ask(update.effective_chat, context, job, status, cancel)
    except Exception as e:
        await _video_error(status, e, _kind(job))
    finally:
        _active_cancels.discard(cancel)
        if context.chat_data.get("video_cancel") is cancel:
            context.chat_data.pop("video_cancel", None)
        if not keep:
            shutil.rmtree(job["workdir"], ignore_errors=True)


def _new_job(context, sources: list, seconds: int) -> dict:
    """עבודת סרטון חדשה: פנים אחת (sources=[s]) או 2 פרצופים (sources=[s1, s2])."""
    job = {
        "source": sources[0],
        "mode": _video_mode(context),
        "enhance": None if _enhance(context) == "off" else _enhance(context),
        "color": _color_arg(context),
        "glasses": _glasses(context),
        "seconds": seconds,
        "workdir": Path(tempfile.mkdtemp(prefix="swapvideo_")),
    }
    job["in_path"] = job["workdir"] / "in.mp4"
    if len(sources) == 2:
        job.update(two=True, sources=list(sources), first=None)
    return job


async def _scan_and_ask(chat, context, job: dict, status, cancel) -> bool:
    """(בתוך _swap_lock) סורק את כל הסרטון, ואז שואל את מי להחליף או שולח תצוגה מקדימה.
    מחזיר True אם העבודה נשמרה ומחכה ללחיצה."""
    import video
    await status.edit_text("🔍 עובר על כל הסרטון ומחפש פנים...", reply_markup=STOP_KB)
    swapper = await asyncio.to_thread(_load_swapper)
    sc = await asyncio.to_thread(video.scan, swapper, job["in_path"], job["mode"], job["glasses"], job["seconds"])
    job["scan"], job["remove_glasses"] = sc, sc["remove_glasses"]
    count = len(sc["people"])
    if job.get("two"):  # 2 פרצופים: שואלים על מי לשים כל אחת
        if count < 2:
            await status.edit_text(
                f"😕 מצאתי בסרטון {'רק אדם אחד' if count else 'אף פנים'}. "
                "צריך סרטון עם לפחות 2 אנשים.", reply_markup=after_result_kb(_kind(job)))
            return False
        numbered = await asyncio.to_thread(video.numbered, sc)
        context.chat_data["video_job"] = job
        await status.delete()
        await chat.send_photo(numbered, caption=(f"👥 מצאתי בסרטון {count} אנשים (בדקתי את כל הסרטון).\n\n"
                                                 f"1️⃣ על מי לשים את פנים 1?\n{MULTI_HINT}"),
                              reply_markup=_sel_kb(count, [], "vt2"))
        return True
    if count > 1:  # כמה אנשים לאורך הסרטון - קודם בוחרים את מי להחליף
        numbered = await asyncio.to_thread(video.numbered, sc)
        context.chat_data["video_job"] = job
        await status.delete()
        await chat.send_photo(numbered, caption=(f"👥 מצאתי בסרטון {count} אנשים "
                                                 "(בדקתי את כל הסרטון).\n"
                                                 "את מי להחליף? הוא יוחלף לאורך כל הסרטון.\n"
                                                 f"{MULTI_HINT}"),
                              reply_markup=_sel_kb(count, [], "vpick", all_button=True))
        return True
    await status.edit_text("🔍 מכין תצוגה מקדימה...", reply_markup=STOP_KB)
    preview_jpg, sec_per_frame = await _make_preview(swapper, job)
    if cancel.is_set():
        raise _Stopped()
    context.chat_data["video_job"] = job
    await status.delete()
    await _send_preview(chat, job, preview_jpg, sec_per_frame)
    return True


async def _make_preview(swapper, job: dict) -> tuple[bytes, float]:
    import video
    if job.get("two"):
        sources = [await asyncio.to_thread(swapper.prepare_source, s) for s in job["sources"]]
        groups = [(src, [p for p, g in zip(job["chosen"], job["src_of"]) if g == k]) for k, src in enumerate(sources)]
        return await asyncio.to_thread(video.preview_groups, swapper, groups, job["scan"], job["in_path"],
                                       job["mode"], job["enhance"], job["color"])
    src = await asyncio.to_thread(swapper.prepare_source, job["source"])
    if isinstance(job.get("chosen"), list):  # סומנו כמה מספרים
        return await asyncio.to_thread(video.preview_groups, swapper, [(src, job["chosen"])], job["scan"],
                                       job["in_path"], job["mode"], job["enhance"], job["color"])
    return await asyncio.to_thread(video.preview, swapper, src, job["scan"], job.get("chosen"), job["mode"],
                                   job["enhance"], job["color"])


async def _send_preview(chat, job: dict, preview_jpg: bytes, sec_per_frame: float) -> None:
    total = job["scan"]["total"]
    minutes = max(1, round(sec_per_frame * total * 1.15 / 60))  # +15% לפירוק והרכבה
    who = ""
    if job.get("two"):
        who = f"👫 פנים 1 ← {_who(job['pick'][0])}, פנים 2 ← {_who(job['pick'][1])}\n"
    elif job.get("chosen"):
        who = "👥 כל האנשים\n" if job.get("pick") == "all" else f"👤 {_who(job['pick'])}\n"
    await chat.send_photo(
        preview_jpg,
        caption=(f"👀 תצוגה מקדימה - ככה ייראו הפנים בסרטון.\n\n{who}"
                 f"{_glasses_line(job)}\n"
                 f"⏱️ עיבוד הסרטון המלא: {total} פריימים, בערך {minutes} דק'.\n"
                 "להמשיך?"),
        reply_markup=InlineKeyboardMarkup([[btn("✅ המשך לסרטון המלא", "vjob:go"), btn("❌ בטל", "vjob:no")]]),
    )


async def on_video_pick(update: Update, context: ContextTypes.DEFAULT_TYPE, choice: str) -> None:
    """מסמנים את מי להחליף בסרטון (אפשר כמה), 'סיימתי' (או 'כולם') -> תצוגה מקדימה."""
    query = update.callback_query
    job = context.chat_data.get("video_job")
    people = job["scan"]["people"] if job and "scan" in job and not job.get("two") else []
    if not people or job.get("chosen") or not (choice in ("all", "done") or (
            choice.isdigit() and 1 <= int(choice) <= len(people))):
        await query.answer("פג תוקף - שלח את הסרטון שוב")
        return
    sel = job.setdefault("sel", [])
    if choice.isdigit():  # מסמנים / מבטלים סימון
        n = int(choice)
        sel.remove(n) if n in sel else sel.append(n)
        await query.answer(f"✅ אדם {n}" if n in sel else f"בוטל: אדם {n}")
        try:
            await query.edit_message_reply_markup(_sel_kb(len(people), sel, "vpick", all_button=True))
        except BadRequest:
            pass
        return
    if choice == "done" and not sel:
        await query.answer("קודם סמן לפחות מספר אחד")
        return
    if choice == "all":
        job["chosen"], job["pick"] = "all", "all"
    else:
        job["pick"] = sorted(sel)
        chosen = [people[i - 1] for i in job["pick"]]
        job["chosen"] = chosen[0] if len(chosen) == 1 else chosen
    await query.answer("👥 כולם" if choice == "all" else _who(job["pick"]))
    try:
        await query.edit_message_reply_markup(None)
    except BadRequest:
        pass
    chat = update.effective_chat
    status = await chat.send_message("🔍 מכין תצוגה מקדימה...")
    try:
        async with _swap_lock:
            swapper = await asyncio.to_thread(_load_swapper)
            preview_jpg, sec_per_frame = await _make_preview(swapper, job)
        await status.delete()
        await _send_preview(chat, job, preview_jpg, sec_per_frame)
    except Exception as e:
        _drop_video_job(context)
        await _video_error(status, e, _kind(job))


async def on_video_job_button(update: Update, context: ContextTypes.DEFAULT_TYPE, action: str) -> None:
    query = update.callback_query
    job = context.chat_data.pop("video_job", None)
    if job is None:
        await query.answer("פג תוקף - שלח את הסרטון שוב")
        try:
            await query.edit_message_reply_markup(after_result_kb("video"))
        except BadRequest:
            pass
        return
    await query.answer()
    if action != "go":
        shutil.rmtree(job["workdir"], ignore_errors=True)
        try:
            await query.edit_message_caption("❌ בוטל.", reply_markup=after_result_kb(_kind(job)))
        except BadRequest:  # הודעת טקסט (השאלה על פנים 2)
            await query.edit_message_text("❌ בוטל.", reply_markup=after_result_kb(_kind(job)))
        return
    await query.edit_message_caption("👀 תצוגה מקדימה - אושר ✅")
    await process_video(update, context, job)


async def process_video(update: Update, context: ContextTypes.DEFAULT_TYPE, job: dict) -> None:
    """עיבוד הסרטון המלא (אחרי שאישרו את התצוגה המקדימה)."""
    chat = update.effective_chat
    cancel = threading.Event()
    context.chat_data["video_cancel"] = cancel
    _active_cancels.add(cancel)
    out_path = job["workdir"] / "out.mp4"
    status = await chat.send_message("⏳ מתחיל...", reply_markup=STOP_KB)
    try:
        if _swap_lock.locked():
            await status.edit_text("⏳ ממתין שעבודה קודמת תסתיים...", reply_markup=STOP_KB)
        async with _swap_lock:  # אחד בכל פעם, כדי לא להעמיס על הטלפון
            if cancel.is_set():
                raise _Stopped()
            swapper = await asyncio.to_thread(_load_swapper)
            import video  # noqa: E402

            sources = None
            if job.get("two"):
                prepared = [await asyncio.to_thread(swapper.prepare_source, s) for s in job["sources"]]
                sources = [prepared[g] for g in job["src_of"]]  # לכל אחד מהנבחרים - הפנים שלו
            src = sources[0] if sources else await asyncio.to_thread(swapper.prepare_source, job["source"])
            loop = asyncio.get_running_loop()
            started, last = time.monotonic(), [0.0, -1]
            pending = []  # עדכוני התקדמות שעוד לא נשלחו

            def progress(done: int, total: int) -> None:
                # מעדכן את ההודעה לכל היותר כל 5 שניות
                now = time.monotonic()
                pct = min(99, done * 100 // total)
                if cancel.is_set() or now - last[0] < 5 or pct == last[1]:
                    return
                last[0], last[1] = now, pct
                left = (now - started) / done * max(0, total - done)
                text = f"🎬 מחליף פנים בסרטון... {pct}%\n({done}/{total} פריימים, נשארו בערך {left / 60:.0f} דק')"
                pending.append(asyncio.run_coroutine_threadsafe(
                    status.edit_text(text, reply_markup=STOP_KB), loop))

            try:
                info = await asyncio.to_thread(video.swap_video, swapper, src, job["in_path"], out_path,
                                               job["mode"], job["enhance"], job["color"], progress, cancel,
                                               job["remove_glasses"], job.get("chosen"), job["seconds"],
                                               job["scan"]["people"], sources)
            except Exception:
                await _flush(pending)
                raise
            except BaseException:
                # הבוט נסגר באמצע: עוצרים את העיבוד, ולא מחכים לכלום (אחרת הסגירה נתקעת)
                cancel.set()
                for f in pending:
                    f.cancel()
                raise
            await _flush(pending)
            where = ""
            if job.get("save"):  # חיתוך + החלפה: שומרים את התוצאה גם בטלפון (בתוך התור - שלא יהיו שני שמות זהים)
                import editor
                if editor.storage_ready():
                    saved = editor.out_path("cutswap")
                    saved.parent.mkdir(parents=True, exist_ok=True)
                    await asyncio.to_thread(shutil.copyfile, out_path, saved)
                    await asyncio.to_thread(editor.media_scan, saved)
                    where = f"\n💾 נשמר בטלפון: Movies/mybot/{saved.name}"
        took = (time.monotonic() - started) / 60
        if out_path.stat().st_size > TG_UPLOAD_LIMIT:
            if where:
                await status.edit_text("✅ הסרטון מוכן, אבל הוא גדול מ-50MB ולכן טלגרם לא מאפשר לבוט לשלוח אותו."
                                       + where, reply_markup=after_result_kb(_kind(job)))
                return
            await status.edit_text("😕 הסרטון שיצא גדול מ-50MB, וטלגרם לא מאפשר לבוט לשלוח אותו. נסה סרטון קצר יותר.",
                                   reply_markup=after_result_kb(_kind(job)))
            return
        await status.edit_text("📤 שולח...")
        await chat.send_action("upload_video")
        caption = f"✅ הנה! ({info['frames']} פריימים, {took:.1f} דק')"
        if info["trimmed"] and not job.get("save"):
            caption += f"\n✂️ הסרטון נחתך ל-{job['seconds']} השניות הראשונות."
        if info["swapped"] < info["frames"]:
            caption += f"\nℹ️ ב-{info['frames'] - info['swapped']} פריימים לא זוהו פנים, והם נשארו כמו שהם."
        caption += where
        with out_path.open("rb") as f:
            await chat.send_video(f, caption=caption, supports_streaming=True,
                                  read_timeout=300, write_timeout=300, reply_markup=after_result_kb(_kind(job)))
        await status.delete()
    except Exception as e:
        await _video_error(status, e, _kind(job))
    finally:
        _active_cancels.discard(cancel)
        if context.chat_data.get("video_cancel") is cancel:
            context.chat_data.pop("video_cancel", None)
        shutil.rmtree(job["workdir"], ignore_errors=True)


def _kind(job: dict) -> str:
    return job.get("kind") or ("vtwo" if job.get("two") else "video")


async def _video_error(status, e: Exception, kind: str = "video") -> None:
    name = type(e).__name__
    if isinstance(e, FileNotFoundError):
        log.error("חסרים קבצי מודלים: %s", e)
        await status.edit_text(f"❌ חסרים קבצי המודלים: {e}\n\nב-Termux הרץ: python download_models.py",
                               reply_markup=BACK_HOME_KB)
    elif name in ("Cancelled", "_Stopped"):
        await status.edit_text("⛔ העיבוד נעצר.", reply_markup=after_result_kb(kind))
    elif name == "FfmpegMissing":
        await status.edit_text("❌ חסר ffmpeg. ב-Termux עצור את הבוט (Ctrl+C) והרץ:\npkg install ffmpeg",
                               reply_markup=BACK_HOME_KB)
    elif name == "NoFaceError":
        await status.edit_text("😕 לא מצאתי פנים בתמונה המקורית. נסה תמונה אחרת.",
                               reply_markup=after_result_kb(kind))
    elif name == "NoFaceInVideo":
        await status.edit_text("😕 לא מצאתי פנים בסרטון. נסה סרטון אחר.",
                               reply_markup=after_result_kb(kind))
    else:
        log.exception("החלפת פנים בסרטון נכשלה", exc_info=e)
        await status.edit_text("❌ משהו השתבש בעיבוד הסרטון. נסה שוב.",
                               reply_markup=after_result_kb(kind))


# ---------- ✂️🎭 חיתוך + החלפת פנים ----------

CS_STEPS = ("cs_mode", "cs_src1", "cs_src2")
CS_MAX = 60  # סך כל הקטעים, בשניות (כמו האורך הכי ארוך בהחלפה בסרטון)
CS_MODE_KB = InlineKeyboardMarkup([[btn("👤 פרצוף אחד", "cs:one"), btn("👫 2 פרצופים", "cs:two")],
                                   [btn("❌ ביטול", "cancel")]])


async def start_cutswap(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    from flow_edit import _drop_workdir
    _drop_video_job(context)
    _drop_workdir(context)
    context.user_data.clear()
    context.user_data["step"] = "cs_mode"
    await update.effective_chat.send_message(
        "✂️🎭 חיתוך + החלפת פנים\n\n"
        "בוחרים סרטון (גם ארוך, מהטלפון), כותבים אילו קטעים לקחת ממנו, והבוט חותך, מחבר ומחליף פנים - "
        f"בפעולה אחת. (עד {CS_MAX} שניות ביחד)\n\n"
        "כמה פרצופים להחליף?", reply_markup=CS_MODE_KB)


async def on_cs_button(update: Update, context: ContextTypes.DEFAULT_TYPE, action: str) -> None:
    query, ud = update.callback_query, context.user_data
    if ud.get("step") != "cs_mode" or action not in ("one", "two"):
        await query.answer("הבחירה הזו כבר לא בתוקף")
        return
    await query.answer()
    two = action == "two"
    ud.update(step="cs_src1", cs_two=two)
    await query.edit_message_text(f"✂️🎭 חיתוך + החלפת פנים - {'👫 2 פרצופים' if two else '👤 פרצוף אחד'}")
    await update.effective_chat.send_message(
        ("1️⃣ שלח את תמונת פנים 1." if two else "1️⃣ שלח תמונה של הפנים החדשות (פנים ברורות, מלפנים).")
        + f"\n\n{CONSENT}", reply_markup=CANCEL_KB)


async def cs_source(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """תמונת הפנים (או פנים 1 / פנים 2) -> בחירת סרטון."""
    from flow_edit import PICK_KB
    ud, chat = context.user_data, update.effective_chat
    step = ud.get("step")
    image = await _download(update)
    async with _swap_lock:
        swapper = await asyncio.to_thread(_load_swapper)
        ok = await asyncio.to_thread(swapper.has_face, image)
    if ud.get("step") != step:  # בוטל בזמן הבדיקה
        return
    two = ud.get("cs_two")
    n = 1 if step == "cs_src1" else 2
    if not ok:
        await chat.send_message("😕 לא מצאתי פנים בתמונה הזאת. שלח תמונה אחרת" + (f" של פנים {n}." if two else "."),
                                reply_markup=CANCEL_KB)
        return
    ud[f"src{n}"] = image
    if two and n == 1:
        ud["step"] = "cs_src2"
        await chat.send_message("✅ פנים 1 התקבלו.\n\n2️⃣ עכשיו שלח את תמונת פנים 2.", reply_markup=CANCEL_KB)
        return
    ud["swap_sources"] = [ud.pop("src1"), ud.pop("src2")] if two else [ud.pop("src1")]
    ud["step"] = "edit_pick"
    await chat.send_message(f"✅ {'פנים 2 התקבלו' if two else 'הפנים התקבלו'}.\n\n"
                            f"{'3️⃣' if two else '2️⃣'} בחר סרטון מהטלפון, או שלח כאן סרטון (עד 20MB).",
                            reply_markup=PICK_KB)


async def cut_and_scan(update: Update, context: ContextTypes.DEFAULT_TYPE, ej: dict) -> None:
    """חותך את הקטעים לסרטון קצר, ומשם ממשיכים כמו בהחלפה בסרטון (סריקה, בחירה, תצוגה מקדימה)."""
    import math
    import editor
    from flow_edit import _drop_workdir
    chat = update.effective_chat
    segments = ej["edit_segments"]
    job = _new_job(context, ej["swap_sources"], math.ceil(editor.total(segments)) + 1)
    job.update(kind="cutswap", save=True)
    cancel = threading.Event()
    context.chat_data["video_cancel"] = cancel
    _active_cancels.add(cancel)
    status = await chat.send_message("✂️ חותך ומחבר את הקטעים...", reply_markup=STOP_KB)
    keep = False
    try:
        if _swap_lock.locked():
            await status.edit_text("⏳ ממתין שעבודה קודמת תסתיים...", reply_markup=STOP_KB)
        async with _swap_lock:
            if cancel.is_set():
                raise _Stopped()
            loop = asyncio.get_running_loop()
            last, pending = [0.0], []

            def progress(done: float, want: float) -> None:
                now = time.monotonic()
                if cancel.is_set() or now - last[0] < 5 or not done:
                    return
                last[0] = now
                text = f"✂️ חותך ומחבר את הקטעים... {min(99, int(done * 100 / want))}%"
                pending.append(asyncio.run_coroutine_threadsafe(status.edit_text(text, reply_markup=STOP_KB), loop))

            try:
                await asyncio.to_thread(editor.cut, Path(ej["edit_src"]), segments, job["in_path"],
                                        ej["edit_info"], progress, cancel)
            finally:
                await asyncio.gather(*(asyncio.wrap_future(f) for f in pending), return_exceptions=True)
            _drop_workdir(context)  # הסרטון שהורד מטלגרם כבר לא נחוץ
            if cancel.is_set():
                raise _Stopped()
            keep = await _scan_and_ask(chat, context, job, status, cancel)
    except Exception as e:
        await _video_error(status, e, "cutswap")
    finally:
        _active_cancels.discard(cancel)
        if context.chat_data.get("video_cancel") is cancel:
            context.chat_data.pop("video_cancel", None)
        _drop_workdir(context)
        if not keep:
            shutil.rmtree(job["workdir"], ignore_errors=True)
