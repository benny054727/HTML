"""בוט טלגרם להחלפת פנים בתמונות ובסרטונים - מותאם להרצה ב-Termux.

כאן: הפעלה, תפריטים, הרשאות, והפניית כל הודעה/כפתור לחלק המתאים:
  flow_swap.py   - החלפת פנים בתמונה ובסרטון
  flow_create.py - דמות AI, תמונה ל-3D, אנימה
  flow_story.py  - סיפור בסרטון (ובחירת אדם בתמונה קבוצתית)
  flow_chat.py   - סיפור בהודעות
  common.py      - הגדרות, כפתורים ועזרים משותפים
"""

import logging
import os
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

from telegram import BotCommand, BotCommandScopeChat, InlineKeyboardMarkup, Update
from telegram.error import BadRequest, InvalidToken
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from access import Access
from common import (
    VIDEO_LENGTH_KB, VIDEO_LENGTH_TEXT,
    _active_cancels, BACK_HOME_KB, btn, CANCEL_KB, _color, COLOR_BODY, COLOR_CHOICES, _color_label, CONSENT, _download, _drop_video_job,
    _enhance, ENHANCE_INFO, ENHANCE_SHORT, _glasses, GLASSES_INFO, GLASSES_SHORT, HOME_KEYBOARD, home_keyboard,
    HOME_TEXT, log, _mark, TG_DOWNLOAD_LIMIT, _video_mode, VIDEO_MODE_INFO, VIDEO_MODE_SHORT,
)
from flow_chat import (
    chat_add, chat_button, _chat_intro, chat_kb, chat_make, CHAT_MUSIC_KB, chat_set_names, chat_start,
)
from flow_edit import PICK_KB as EDIT_PICK_KB, EDIT_STEPS, edit_video_received, on_edit_button, on_edit_text, start_edit
from flow_create import (
    again_char, anime_photo, anime_video, on_char_prompt, run_3d, show_anime_styles, start_char,
)
from flow_story import (
    story_button, story_caption, STORY_KB, story_make, STORY_MUSIC_KB, story_photo, STORY_PHOTOS_TEXT,
    story_pick_button, story_start,
)
from flow_swap import (
    CS_MODE_KB, CS_STEPS, TWO_STEPS, cs_source, on_cs_button, on_pick, on_two_pick, on_video_job_button,
    on_video_pick, on_vt_pick, _photo_swap, start_cutswap, start_two, start_vtwo, two_photo, video_received,
    vtwo_source,
)

logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logging.getLogger("httpx").setLevel(logging.WARNING)

ACCESS = Access()  # מי מורשה להשתמש בבוט (access.json)
MAX_CLAIM_TRIES = 5  # אחרי 5 קודים שגויים - נוצר קוד חדש


def load_env(path: str = ".env") -> None:
    """טוען משתנים מקובץ .env (בלי ספריות נוספות)."""
    env_file = Path(__file__).parent / path
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


# ---------- תפריטים ----------


def group_menu(context, name: str) -> tuple[str, InlineKeyboardMarkup]:
    """תת-תפריט של קבוצה מהתפריט הראשי."""
    back = [btn("⬅️ חזרה", "home")]
    if name == "swap":
        text = "🔄 החלפת פנים - במה?"
        rows = [[btn("📸 החלפה בתמונה", "go:photo"), btn("🎬 החלפה בסרטון", "go:video")],
                [btn("👫 2 פרצופים בתמונה", "go:two"), btn("👫 2 פרצופים בסרטון", "go:vtwo")],
                [btn("✂️🎭 חיתוך + החלפת פנים", "go:cutswap")]]
    elif name == "create":
        text = "🎨 יצירה וסגנון - מה לעשות?"
        rows = [[btn("👤 דמות AI", "go:char"), btn("🌸 הפוך לאנימה", "go:anime")],
                [btn("🧸 תמונה ל-3D", "go:3d"), btn("✂️ עריכת סרטון", "go:edit")]]
    elif name == "stories":
        text = "📖 סיפורים - איזה סוג?"
        rows = [[btn("📖 סיפור בסרטון", "go:story"), btn("💬 סיפור בהודעות", "go:chat")]]
    else:
        text = "⚙️ הגדרות (לחץ כדי לשנות):"
        rows = [[btn(f"✨ חידוד: {ENHANCE_SHORT[_enhance(context)]}", "menu:enhance"),
                 btn(f"🎨 צבע עור: {_color_label(_color(context))}", "menu:color")],
                [btn(f"⚙️ סרטון: {VIDEO_MODE_SHORT[_video_mode(context)]}", "menu:vmode"),
                 btn(f"👓 איכות: {GLASSES_SHORT[_glasses(context)]}", "menu:glasses")]]
    return text, InlineKeyboardMarkup(rows + [back])


def settings_menu(context, which: str) -> tuple[str, InlineKeyboardMarkup]:
    back = [btn("⬅️ חזרה להגדרות", "grp:settings"), btn("🏠 תפריט ראשי", "home")]
    if which == "enhance":
        cur = _enhance(context)
        rows = [[btn(_mark(k == cur, v), f"set:enhance:{k}")] for k, v in ENHANCE_INFO.items()]
        text = "✨ בחר חידוד פנים (אחרי ההחלפה):"
    elif which == "color":
        cur = _color(context)
        rows = [[btn(_mark(v == cur, f"{v}%"), f"set:color:{v}") for v in COLOR_CHOICES],
                [btn(_mark(cur == COLOR_BODY, "🧍 כמו הגוף בתמונת היעד"), f"set:color:{COLOR_BODY}")]]
        text = ("🎨 כמה מצבע העור של התמונה המקורית להעביר?\n"
                "0% = הצבע של תמונת היעד, 100% = הצבע של התמונה המקורית.\n"
                "🧍 כמו הגוף = הפנים החדשות מקבלות את צבע העור של האדם בתמונת היעד (או בסרטון), "
                "שיתאימו לצוואר ולגוף שלו.\n"
                "(ערך אחר: /color 45, או /color body)")
    elif which == "glasses":
        cur = _glasses(context)
        rows = [[btn(_mark(k == cur, v), f"set:glasses:{k}")] for k, v in GLASSES_INFO.items()]
        text = ("👓 איכות ההחלפה:\n"
                "באיכות מלאה הפנים עוברות שני שלבים: מחיקת משקפיים וחיזוק הדמיון, ואז ההחלפה.\n"
                "במצב מהיר השלב הראשון רץ רק כשמזוהים משקפיים - מהיר בערך פי 2, אבל הדמיון פחות מדויק.")
    else:
        cur = _video_mode(context)
        rows = [[btn(_mark(k == cur, v), f"set:vmode:{k}")] for k, v in VIDEO_MODE_INFO.items()]
        text = "⚙️ בחר מצב לסרטונים:"
    return text, InlineKeyboardMarkup(rows + [back])


HELP_TEXT = (
    "❓ איך משתמשים:\n\n"
    "📖 סיפור בסרטון:\n"
    "1. 📖 סיפורים ← 'סיפור בסרטון'\n"
    "2. שולחים תמונות - לכל תמונה שורה בכיתוב (או בהודעה מיד אחריה)\n"
    "3. לוחצים 'סיימתי', ובוחרים אם להוסיף מוזיקה\n\n"
    "💬 סיפור בהודעות:\n"
    "1. 📖 סיפורים ← 'סיפור בהודעות', כותבים שני שמות, ובוחרים של מי הפנים להחלפה (או בלי)\n"
    "2. שולחים הודעות (טקסט או תמונות). הכפתורים קובעים מי שולח את ההודעה הבאה\n"
    "3. 'סיימתי' - ומקבלים סרטון של שיחה, שבו כל תמונה מוצגת גם בגדול\n\n"
    "🧸 תמונה ל-3D:\n"
    "1. 🎨 יצירה וסגנון ← 'תמונה ל-3D'\n"
    "2. שולחים תמונה - הבוט מצייר אותה בסגנון 3D, כולל הרקע (כ-3-6 דקות)\n"
    "3. לא אהבת? 'פחות 3D' = יותר דומה למקור, 'יותר 3D' = יותר מצויר\n\n"
    "🌸 הפוך לאנימה:\n"
    "1. 🎨 יצירה וסגנון ← 'הפוך לאנימה', ובוחרים סגנון\n"
    "2. שולחים תמונה או סרטון\n\n"
    "👤 דמות AI:\n"
    "1. 🎨 יצירה וסגנון ← 'דמות AI'\n"
    "2. כותבים איך הדמות נראית (עברית או אנגלית), למשל: אישה צעירה עם שיער חום, בבית קפה\n"
    "הבוט יוצר תמונה ריאליסטית של אדם שלא קיים (כ-2-4 דקות). '🔁 עוד אחת' = דמות אחרת לאותו תיאור.\n"
    "רואים את כל הגוף. לפנים מקרוב מוסיפים לתיאור 'מקרוב'.\n\n"
    "📸 החלפה בתמונה:\n"
    "1. 🔄 החלפת פנים ← 'החלפה בתמונה'\n"
    "2. שולחים תמונה מקורית - ממנה נלקחות הפנים\n"
    "3. שולחים תמונת יעד - אליה מועברות הפנים\n\n"
    "👫 2 פרצופים בתמונה:\n"
    "1. 🔄 החלפת פנים ← '2 פרצופים בתמונה'\n"
    "2. שולחים תמונת פנים 1, ואז תמונת פנים 2\n"
    "3. שולחים את התמונה שבה מחליפים (עם לפחות 2 אנשים)\n"
    "4. בוחרים על מי לשים את פנים 1 ועל מי את פנים 2\n\n"
    "👫 2 פרצופים בסרטון:\n"
    "1. 🔄 החלפת פנים ← '2 פרצופים בסרטון'\n"
    "2. שולחים תמונת פנים 1 ותמונת פנים 2, ובוחרים כמה מהסרטון להחליף\n"
    "3. שולחים סרטון (עם לפחות 2 אנשים), ומסמנים על מי לשים כל אחת מהפנים (אפשר כמה מספרים)\n"
    "4. כל אחד מקבל את הפנים שלו לאורך כל הסרטון\n\n"
    "✂️ עריכת סרטון:\n"
    "1. 🎨 יצירה וסגנון ← 'עריכת סרטון'\n"
    "2. בוחרים סרטון מהטלפון (גם ארוך), או שולחים סרטון עד 20MB\n"
    "3. כותבים קטעים, למשל: 0:00-0:10, 9:50-10:10, 19:30-20:00\n"
    "4. מקבלים סרטון אחד מחובר. הוא נשמר גם בטלפון (Movies/mybot)\n\n"
    "✂️🎭 חיתוך + החלפת פנים:\n"
    "1. 🔄 החלפת פנים ← 'חיתוך + החלפת פנים', ובוחרים פרצוף אחד או 2 פרצופים\n"
    "2. שולחים תמונת פנים (או 2), ובוחרים סרטון מהטלפון (גם ארוך) או שולחים עד 20MB\n"
    "3. כותבים קטעים (עד דקה ביחד), ומסמנים את מי להחליף\n"
    "4. מקבלים תצוגה מקדימה, ואז את הסרטון. הוא נשמר גם בטלפון (Movies/mybot)\n\n"
    "🎬 החלפה בסרטון:\n"
    "1. 🔄 החלפת פנים ← 'החלפה בסרטון'\n"
    "2. שולחים תמונה מקורית\n"
    "3. בוחרים כמה מהסרטון להחליף: 15 / 30 / 60 שניות\n"
    "4. שולחים סרטון (עד 20MB)\n"
    "5. אם יש כמה אנשים - מסמנים את מי להחליף (אפשר כמה מספרים) ולוחצים 'סיימתי לבחור'\n"
    "6. מקבלים תצוגה מקדימה של פריים אחד - ולוחצים 'המשך' או 'בטל'\n"
    "אפשר לעצור עיבוד באמצע עם '⛔ עצור עיבוד'.\n\n"
    "🙂 הבוט זוכר את התמונה המקורית האחרונה - אפשר להשתמש בה שוב בלחיצה.\n\n"
    "⚙️ ההגדרות (חידוד, צבע עור, מצב סרטון, איכות) נשמרות עד שמשנים אותן.\n\n"
    "פקודות: /swap /swap2 /swapvideo /swapvideo2 /edit /cutswap /char /enhance /color /videomode /cancel\n\n"
    f"{CONSENT}"
)


# ---------- הרשאות ----------


def _who(user) -> str:
    return user.full_name + (f" (@{user.username})" if user.username else "")


def _new_claim_code() -> str:
    code = ACCESS.new_claim_code()
    # באנגלית, כי Termux מציג עברית הפוך
    log.warning("=" * 50)
    log.warning("OWNER SETUP - send this to the bot in Telegram:   /claim %s", code)
    log.warning("=" * 50)
    return code


async def gate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """רץ לפני כל הודעה: משתמש לא מורשה לא מגיע לשום פקודה."""
    user = update.effective_user
    if user is None:
        raise ApplicationHandlerStop
    if ACCESS.is_allowed(user.id):
        return
    msg, query = update.effective_message, update.callback_query
    text = (msg.text or "") if msg and not query else ""

    if ACCESS.owner is None:
        if text.startswith("/claim"):
            return  # ממשיך ל-claim_cmd
        if msg and not query:
            await msg.reply_text("🔒 הבוט עוד לא הוגדר.\nהבעלים צריך לשלוח לבוט את קוד ההגדרה שמופיע ב-Termux (/claim ...).")
        elif query:
            await query.answer("🔒 אין הרשאה")
        raise ApplicationHandlerStop

    if query:
        await query.answer("🔒 אין לך הרשאה")
        raise ApplicationHandlerStop
    if ACCESS.is_blocked(user.id) or msg is None:
        raise ApplicationHandlerStop  # חסום - מתעלמים בשקט

    await msg.reply_text("🔒 אין לך הרשאה להשתמש בבוט הזה.\nשלחתי בקשה לבעלים - אם יאשר, תקבל הודעה.")
    if ACCESS.mark_pending(user.id, _who(user)):
        try:
            await context.bot.send_message(
                ACCESS.owner,
                f"🔔 בקשת גישה חדשה:\n{_who(user)}\nID: {user.id}",
                reply_markup=InlineKeyboardMarkup([[btn("✅ אשר", f"acc:ok:{user.id}"),
                                                    btn("❌ דחה", f"acc:no:{user.id}")]]),
            )
        except Exception:
            log.warning("לא הצלחתי לשלוח בקשת גישה לבעלים", exc_info=True)
    raise ApplicationHandlerStop


async def claim_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if ACCESS.is_owner(user.id):
        await update.message.reply_text("👑 אתה כבר הבעלים של הבוט.")
        return
    if ACCESS.owner is not None:
        return
    code = context.args[0].strip() if context.args else ""
    if ACCESS.claim(user.id, _who(user), code):
        log.info("Owner set: %s (%s)", user.id, _who(user))
        await _set_owner_commands(context.application)
        await update.message.reply_text(
            "👑 מעולה! אתה הבעלים של הבוט.\n\n"
            "• רק אתה ומי שתאשר יכולים להשתמש בו.\n"
            "• כשמישהו אחר יכתוב לבוט, תקבל בקשה עם כפתורי אישור/דחייה.\n"
            "• ניהול משתמשים: /users",
            reply_markup=HOME_KEYBOARD,
        )
        await show_home(update, context)
        return
    tries = context.bot_data["claim_tries"] = context.bot_data.get("claim_tries", 0) + 1
    if tries >= MAX_CLAIM_TRIES:
        context.bot_data["claim_tries"] = 0
        _new_claim_code()
        await update.message.reply_text("❌ קוד שגוי יותר מדי פעמים. נוצר קוד חדש - ראה ב-Termux.")
    else:
        await update.message.reply_text("❌ קוד שגוי. הקוד מופיע במסך של Termux.")


def users_view() -> tuple[str, InlineKeyboardMarkup]:
    rows = []
    others = {k: v for k, v in ACCESS.allowed.items() if k != ACCESS.owner}
    lines = [f"👑 בעלים: {ACCESS.allowed.get(ACCESS.owner, ACCESS.owner)}", ""]
    lines.append(f"✅ מורשים ({len(others)}):" if others else "✅ אין משתמשים מורשים נוספים.")
    for uid, name in others.items():
        lines.append(f"• {name}")
        rows.append([btn(f"🚫 הסר: {name[:25]}", f"acc:rm:{uid}")])
    if ACCESS.blocked:
        lines += ["", f"⛔ חסומים ({len(ACCESS.blocked)}):"]
        for uid, name in ACCESS.blocked.items():
            lines.append(f"• {name}")
            rows.append([btn(f"♻️ בטל חסימה: {name[:20]}", f"acc:unblock:{uid}")])
    rows.append([btn("🏠 תפריט ראשי", "home")])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


async def users_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not ACCESS.is_owner(update.effective_user.id):
        await update.message.reply_text("🔒 רק הבעלים יכול לנהל משתמשים.")
        return
    text, kb = users_view()
    await update.message.reply_text(text, reply_markup=kb)


async def on_access_button(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str) -> None:
    query = update.callback_query
    if not ACCESS.is_owner(update.effective_user.id):
        await query.answer("🔒 רק הבעלים")
        return
    _, action, uid = data.split(":")
    uid = int(uid)
    if action == "ok":
        ACCESS.approve(uid)
        await query.answer("✅ אושר")
        await query.edit_message_text(f"✅ אישרת את {ACCESS.allowed.get(uid, uid)}")
        try:
            await context.bot.send_message(uid, "✅ קיבלת גישה לבוט! שלח /start", reply_markup=HOME_KEYBOARD)
        except Exception:
            log.warning("לא הצלחתי להודיע למשתמש %s", uid, exc_info=True)
    elif action == "no":
        ACCESS.block(uid)
        await query.answer("❌ נדחה")
        await query.edit_message_text(f"❌ דחית את {ACCESS.blocked.get(uid, uid)} (אפשר לבטל ב-/users)")
    else:
        if action == "rm":
            ACCESS.remove(uid)
        elif action == "unblock":
            ACCESS.remove(uid)  # יוכל לבקש גישה שוב
        await query.answer("עודכן")
        text, kb = users_view()
        await query.edit_message_text(text, reply_markup=kb)


# ---------- דף הבית ופקודות ----------


async def show_home(update: Update, context: ContextTypes.DEFAULT_TYPE, edit: bool = False) -> None:
    text = "🏠 מה תרצה לעשות?"
    if edit and update.callback_query:
        try:
            await update.callback_query.edit_message_text(text, reply_markup=home_keyboard(context))
            return
        except BadRequest:
            pass  # הודעה עם תמונה/סרטון אי אפשר לערוך לטקסט - שולחים חדשה
    await update.effective_chat.send_message(text, reply_markup=home_keyboard(context))


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    name = update.effective_user.first_name
    await update.message.reply_text(
        f"שלום {name}! 👋\nאני בוט להחלפת פנים בתמונות ובסרטונים.\n{CONSENT}",
        reply_markup=HOME_KEYBOARD,
    )
    await show_home(update, context)


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(HELP_TEXT, reply_markup=BACK_HOME_KB)


async def time_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    now = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    await update.message.reply_text(f"🕒 {now}")


async def id_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        f"ה-ID שלך: {update.effective_user.id}\nה-ID של הצ'אט: {update.effective_chat.id}"
    )


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """כל טקסט (כולל הכפתור הקבוע '🏠 תפריט ראשי') - מציג את דף הבית."""
    text = update.message.text.strip()
    if text != HOME_TEXT and context.user_data.get("step") == "charprompt":
        await on_char_prompt(update, context, text)
        return
    if text != HOME_TEXT and context.user_data.get("step") == "story":
        await story_caption(update, context, text)
        return
    if text != HOME_TEXT and context.user_data.get("step") == "chat_names":
        await chat_set_names(update, context, text)
        return
    if text != HOME_TEXT and context.user_data.get("step") == "chat":
        await chat_add(update, context, text=text)
        return
    if text != HOME_TEXT and context.user_data.get("step") in ("vlen", "vt_len"):
        await update.message.reply_text("⏱️ קודם בחר כמה מהסרטון להחליף:", reply_markup=VIDEO_LENGTH_KB)
        return
    if text != HOME_TEXT and context.user_data.get("step") in ("edit_segments", "edit_confirm"):
        await on_edit_text(update, context, text)
        return
    if text != HOME_TEXT and context.user_data.get("step") == "cs_mode":
        await update.message.reply_text("✂️🎭 קודם בחר כמה פרצופים להחליף:", reply_markup=CS_MODE_KB)
        return
    if text != HOME_TEXT and context.user_data.get("step") == "edit_pick":
        await update.message.reply_text("🎬 קודם בחר סרטון מהטלפון, או שלח סרטון כאן:", reply_markup=EDIT_PICK_KB)
        return
    if text != HOME_TEXT and context.user_data.get("step") in ("two_pick", "pickface"):
        await update.message.reply_text("👥 קודם בחר בכפתורים על מי לשים את הפנים (או ❌ ביטול).")
        return
    if text != HOME_TEXT and context.user_data.get("step"):
        await update.message.reply_text("📎 מחכה לקובץ. לביטול:", reply_markup=CANCEL_KB)
        return
    await show_home(update, context)


# ---------- התחלת עבודה ----------


async def begin_flow(update: Update, context: ContextTypes.DEFAULT_TYPE, kind: str) -> None:
    context.user_data.clear()
    _drop_video_job(context)  # תצוגה מקדימה ישנה שלא אושרה - נמחקת
    if kind == "photo":
        context.user_data["step"] = "source"
        text = "📸 החלפת פנים בתמונה\n\n1️⃣ שלח עכשיו את התמונה המקורית - ממנה אקח את הפנים."
    else:
        context.user_data["step"] = "vsource"
        text = ("🎬 החלפת פנים בסרטון\n\n1️⃣ שלח עכשיו את התמונה המקורית - ממנה אקח את הפנים.\n\n"
                f"מצב: {VIDEO_MODE_INFO[_video_mode(context)]}")
    last = context.chat_data.get("last_source")
    if last:
        # מציגים את הפנים מהפעם הקודמת, עם כפתור להשתמש בהן שוב
        await update.effective_chat.send_photo(
            last, caption=f"{text}\n\n🙂 או להשתמש בפנים מהפעם הקודמת:\n\n{CONSENT}",
            reply_markup=InlineKeyboardMarkup([[btn("🙂 להשתמש בפנים האלה", "src:last")],
                                               [btn("❌ ביטול", "cancel")]]))
    else:
        await update.effective_chat.send_message(f"{text}\n\n{CONSENT}", reply_markup=CANCEL_KB)


async def _accept_source(update: Update, context: ContextTypes.DEFAULT_TYPE, source: bytes) -> None:
    """שמירת התמונה המקורית ומעבר לשלב הבא (תמונת יעד / סרטון)."""
    context.user_data["source"] = source
    context.chat_data["last_source"] = source  # נזכור לפעם הבאה (רק בזיכרון, נמחק כשהבוט נכבה)
    if context.user_data.get("step") == "source":
        context.user_data["step"] = "target"
        text = "✅ קיבלתי.\n\n2️⃣ עכשיו שלח את תמונת היעד - אליה אעביר את הפנים."
    elif context.user_data.get("step") == "story_face":
        context.user_data["step"] = "story"
        await update.effective_chat.send_message(STORY_PHOTOS_TEXT, reply_markup=STORY_KB)
        return
    elif context.user_data.get("step") == "chat_face":
        context.user_data["step"] = "chat"
        await update.effective_chat.send_message(_chat_intro(context), reply_markup=chat_kb(context))
        return
    else:
        context.user_data["step"] = "vlen"
        await update.effective_chat.send_message(VIDEO_LENGTH_TEXT, reply_markup=VIDEO_LENGTH_KB)
        return
    await update.effective_chat.send_message(text, reply_markup=CANCEL_KB)


async def video_length_button(update: Update, context: ContextTypes.DEFAULT_TYPE, value: str) -> None:
    import video
    step = context.user_data.get("step")
    if step not in ("vlen", "vt_len") or not value.isdigit() or int(value) not in video.LENGTH_CHOICES:
        await update.callback_query.answer("הבחירה הזו כבר לא בתוקף")
        return
    context.user_data.update(step="video" if step == "vlen" else "vt_video", seconds=int(value))
    await update.effective_chat.send_message(
        f"⏱️ {value} שניות.\n\n2️⃣ עכשיו שלח את הסרטון - אליו אעביר את הפנים (עד 20MB).", reply_markup=CANCEL_KB)


async def swap_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await begin_flow(update, context, "photo")


async def swapvideo_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await begin_flow(update, context, "video")


def _stop_running_video(context) -> bool:
    event = context.chat_data.get("video_cancel")
    if event is not None and not event.is_set():
        event.set()
        return True
    return False


async def cancel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.clear()
    stopped = _stop_running_video(context)
    text = "⛔ עוצר את עיבוד הסרטון..." if stopped else "❌ בוטל."
    await update.message.reply_text(text, reply_markup=BACK_HOME_KB)


# ---------- פקודות הגדרות (עובדות גם בלי הכפתורים) ----------


async def enhance_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    choice = context.args[0].lower() if context.args else None
    if choice in ENHANCE_INFO:
        context.chat_data["enhance"] = choice
        await update.message.reply_text(f"✨ חידוד פנים: {ENHANCE_INFO[choice]}", reply_markup=BACK_HOME_KB)
        return
    text, kb = settings_menu(context, "enhance")
    await update.message.reply_text(("❌ אפשרות לא מוכרת.\n\n" if choice else "") + text, reply_markup=kb)


async def color_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args:
        text, kb = settings_menu(context, "color")
        await update.message.reply_text(f"🎨 כרגע: {_color_label(_color(context))}\n\n{text}", reply_markup=kb)
        return
    if context.args[0].lower() in (COLOR_BODY, "גוף"):
        context.chat_data["color"] = COLOR_BODY
        await update.message.reply_text("🎨 צבע עור: כמו הגוף בתמונת היעד", reply_markup=BACK_HOME_KB)
        return
    try:
        value = int(context.args[0].strip("%"))
        if not 0 <= value <= 100:
            raise ValueError
    except ValueError:
        await update.message.reply_text("❌ צריך מספר בין 0 ל-100. למשל: /color 60")
        return
    context.chat_data["color"] = value
    await update.message.reply_text(f"🎨 העברת צבע עור: {value}%", reply_markup=BACK_HOME_KB)


async def glasses_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    choice = context.args[0].lower() if context.args else None
    if choice in GLASSES_INFO:
        context.chat_data["glasses"] = choice
        await update.message.reply_text(f"👓 משקפיים: {GLASSES_INFO[choice]}", reply_markup=BACK_HOME_KB)
        return
    text, kb = settings_menu(context, "glasses")
    await update.message.reply_text(("❌ אפשרות לא מוכרת.\n\n" if choice else "") + text, reply_markup=kb)


async def videomode_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    choice = context.args[0].lower() if context.args else None
    if choice in VIDEO_MODE_INFO:
        context.chat_data["video_mode"] = choice
        await update.message.reply_text(f"⚙️ מצב סרטונים: {VIDEO_MODE_INFO[choice]}", reply_markup=BACK_HOME_KB)
        return
    text, kb = settings_menu(context, "vmode")
    await update.message.reply_text(("❌ אפשרות לא מוכרת.\n\n" if choice else "") + text, reply_markup=kb)


# ---------- לחיצות על כפתורים ----------


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    data = query.data or ""

    if data == "stop":
        stopped = _stop_running_video(context)
        await query.answer("⛔ עוצר..." if stopped else "אין עיבוד פעיל")
        return

    if data.startswith("acc:"):
        await on_access_button(update, context, data)
        return

    if data.startswith(("spick:", "cpick:")):
        await story_pick_button(update, context, data)
        return

    if data.startswith("pick:"):
        await on_pick(update, context, data[5:])
        return

    if data.startswith("edit:"):
        await on_edit_button(update, context, data[5:])
        return

    if data.startswith("cs:"):
        await on_cs_button(update, context, data[3:])
        return

    if data.startswith("vt2:"):
        await on_vt_pick(update, context, data[4:])
        return

    if data.startswith("two:"):
        await on_two_pick(update, context, data[4:])
        return

    if data.startswith("vpick:"):
        await on_video_pick(update, context, data[6:])
        return

    if data.startswith("vjob:"):
        await on_video_job_button(update, context, data[5:])
        return

    if data == "src:last":
        last = context.chat_data.get("last_source")
        if not last or context.user_data.get("step") not in ("source", "vsource", "story_face", "chat_face"):
            await query.answer("פג תוקף - התחל מחדש מהתפריט")
            return
        await query.answer("🙂 משתמש בפנים הקודמות")
        try:
            await query.edit_message_reply_markup(None)
        except BadRequest:
            pass
        await _accept_source(update, context, last)
        return

    await query.answer()

    if data == "home":
        await show_home(update, context, edit=True)
    elif data == "go:story":
        await story_start(update, context)
    elif data == "go:chat":
        await chat_start(update, context)
    elif data.startswith("chat:"):
        await chat_button(update, context, data[5:])
    elif data.startswith("story:"):
        await story_button(update, context, data[6:])
    elif data == "go:anime":
        await show_anime_styles(update, context)
    elif data.startswith("anime:"):
        import anime  # noqa: E402
        style = data[6:]
        if style in anime.STYLES:
            context.user_data.clear()
            _drop_video_job(context)
            context.user_data.update(step="anime", style=style)
            await update.effective_chat.send_message(
                f"🌸 {anime.STYLES[style][0]}\n\nשלח עכשיו תמונה או סרטון (סרטון: עד 20MB, נחתך ל-15 שניות).",
                reply_markup=CANCEL_KB)
    elif data.startswith("vlen:"):
        await video_length_button(update, context, data[5:])
    elif data == "go:char":
        _drop_video_job(context)
        await start_char(update, context)
    elif data == "char:again":
        context.user_data.clear()
        await again_char(update, context)
    elif data == "go:3d":
        context.user_data.clear()
        _drop_video_job(context)
        context.user_data["step"] = "3d"
        await update.effective_chat.send_message(
            "🧸 תמונה ל-3D\n\nשלח עכשיו תמונה (עדיף שהפנים יהיו ברורות). הבוט יצייר אותה מחדש "
            "בסגנון 3D - אותה תמונה (כולל הרקע) ובאותו גודל. בערך 3-6 דקות, הכל בטלפון.", reply_markup=CANCEL_KB)
    elif data in ("3d:less", "3d:more"):
        last = context.chat_data.get("last_3d")
        if not last:
            await update.effective_chat.send_message("🧸 שלח קודם תמונה:", reply_markup=CANCEL_KB)
            context.user_data.clear()
            context.user_data["step"] = "3d"
        else:
            import style3d
            delta = -style3d.STEP if data == "3d:less" else style3d.STEP
            await run_3d(update, context, last["photo"], style3d.clamp(last["strength"] + delta))
    elif data == "go:two":
        await start_two(update, context)
    elif data == "go:edit":
        await start_edit(update, context)
    elif data == "go:cutswap":
        await start_cutswap(update, context)
    elif data == "go:vtwo":
        await start_vtwo(update, context)
    elif data.startswith("go:"):
        await begin_flow(update, context, data[3:])
    elif data.startswith("grp:"):
        text, kb = group_menu(context, data[4:])
        try:
            await query.edit_message_text(text, reply_markup=kb)
        except BadRequest:  # הודעה עם תמונה/סרטון - שולחים חדשה
            await update.effective_chat.send_message(text, reply_markup=kb)
    elif data.startswith("menu:"):
        text, kb = settings_menu(context, data[5:])
        try:
            await query.edit_message_text(text, reply_markup=kb)
        except BadRequest:
            await update.effective_chat.send_message(text, reply_markup=kb)
    elif data.startswith("set:"):
        _, key, value = data.split(":", 2)
        if key == "enhance" and value in ENHANCE_INFO:
            context.chat_data["enhance"] = value
        elif key == "color" and value.isdigit():
            context.chat_data["color"] = int(value)
        elif key == "color" and value == COLOR_BODY:
            context.chat_data["color"] = COLOR_BODY
        elif key == "vmode" and value in VIDEO_MODE_INFO:
            context.chat_data["video_mode"] = value
        elif key == "glasses" and value in GLASSES_INFO:
            context.chat_data["glasses"] = value
        # מציגים שוב את אותו תפריט, עם ✅ על הבחירה החדשה
        text, kb = settings_menu(context, key)
        try:
            await query.edit_message_text(text, reply_markup=kb)
        except BadRequest:
            pass  # לחצו על מה שכבר נבחר - אין מה לעדכן
    elif data == "help":
        await query.edit_message_text(HELP_TEXT, reply_markup=BACK_HOME_KB)
    elif data == "cancel":
        context.user_data.clear()
        try:
            await query.edit_message_text("❌ בוטל.", reply_markup=BACK_HOME_KB)
        except BadRequest:  # הודעה עם תמונה
            await query.edit_message_caption("❌ בוטל.", reply_markup=BACK_HOME_KB)


# ---------- קבלת קבצים - מפנה כל קובץ לחלק המתאים ----------


async def on_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    step = context.user_data.get("step")

    if step in ("source", "vsource", "story_face", "chat_face"):
        await _accept_source(update, context, await _download(update))
        return

    if step in EDIT_STEPS:
        await msg.reply_text("✂️ בעריכת סרטון צריך סרטון, לא תמונה." if step == "edit_pick"
                             else "✍️ עכשיו צריך לכתוב את הקטעים (התחלה-סוף).", reply_markup=CANCEL_KB)
        return

    if step in TWO_STEPS:
        await two_photo(update, context)
        return

    if step in ("vt_src1", "vt_src2"):
        await vtwo_source(update, context)
        return

    if step in ("cs_src1", "cs_src2"):
        await cs_source(update, context)
        return

    if step == "cs_mode":
        await msg.reply_text("✂️🎭 קודם בחר כמה פרצופים להחליף:", reply_markup=CS_MODE_KB)
        return

    if step == "charprompt":
        await msg.reply_text("✏️ עכשיו צריך לכתוב תיאור (בעברית או באנגלית), לא לשלוח תמונה.", reply_markup=CANCEL_KB)
        return

    if step == "anime":
        await anime_photo(update, context)
        return

    if step == "3d":
        import style3d
        context.user_data.clear()
        await run_3d(update, context, await _download(update), style3d.DEFAULT_STRENGTH)
        return

    if step == "pickface":
        await msg.reply_text("👥 קודם בחר בכפתורים את מי להחליף (או ❌ ביטול).")
        return

    if step == "story":
        await story_photo(update, context)
        return

    if step == "story_music":
        await msg.reply_text("🎵 עכשיו צריך לשלוח קובץ שמע (או ללחוץ 'בלי מוזיקה').", reply_markup=STORY_MUSIC_KB)
        return

    if step == "chat":
        await chat_add(update, context, photo=True)
        return

    if step == "chat_music":
        await msg.reply_text("🎵 עכשיו צריך לשלוח קובץ שמע (או ללחוץ 'בלי מוזיקה').", reply_markup=CHAT_MUSIC_KB)
        return

    if step in ("chat_names", "chat_who"):
        await msg.reply_text("✏️ קודם צריך לסיים את ההגדרות (שמות / של מי הפנים).", reply_markup=CANCEL_KB)
        return

    if step in ("vlen", "vt_len"):
        await msg.reply_text("⏱️ קודם בחר כמה מהסרטון להחליף:", reply_markup=VIDEO_LENGTH_KB)
        return

    if step in ("video", "vt_video"):
        await msg.reply_text("🎬 עכשיו צריך לשלוח סרטון, לא תמונה.", reply_markup=CANCEL_KB)
        return

    if step != "target":
        await msg.reply_text("כדי להחליף פנים, בחר קודם מה לעשות:", reply_markup=home_keyboard(context))
        return

    source = context.user_data["source"]
    target = await _download(update)
    context.user_data.clear()
    await _photo_swap(update, context, source, target)


async def on_audio(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if context.user_data.get("step") == "chat_music":
        media = msg.audio or msg.voice or msg.document
        if media.file_size and media.file_size > TG_DOWNLOAD_LIMIT:
            await msg.reply_text("😕 הקובץ גדול מדי (עד 20MB).", reply_markup=CHAT_MUSIC_KB)
            return
        workdir = Path(tempfile.mkdtemp(prefix="swapvideo_"))
        path = workdir / "music"
        await (await media.get_file()).download_to_drive(path)
        await chat_make(update, context, path, workdir)
        return
    if context.user_data.get("step") != "story_music":
        await msg.reply_text("🎵 קבצי שמע משמשים רק למוזיקה בסיפור בסרטון.", reply_markup=home_keyboard(context))
        return
    media = msg.audio or msg.voice or msg.document
    if media.file_size and media.file_size > TG_DOWNLOAD_LIMIT:
        await msg.reply_text("😕 הקובץ גדול מדי (עד 20MB).", reply_markup=STORY_MUSIC_KB)
        return
    workdir = Path(tempfile.mkdtemp(prefix="swapvideo_"))
    path = workdir / "music"
    await (await media.get_file()).download_to_drive(path)
    await story_make(update, context, path, workdir)


async def on_video(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """קיבלנו סרטון: מורידים, ושולחים תצוגה מקדימה של פריים אחד לפני העיבוד המלא."""
    msg = update.message
    if context.user_data.get("step") == "edit_pick":
        await edit_video_received(update, context)
        return
    if context.user_data.get("step") in ("edit_segments", "edit_confirm"):
        await msg.reply_text("🎬 כבר נבחר סרטון. עכשיו כתוב את הקטעים (התחלה-סוף).", reply_markup=CANCEL_KB)
        return
    if context.user_data.get("step") == "anime":
        await anime_video(update, context)
        return
    if context.user_data.get("step") == "3d":
        await msg.reply_text("🧸 בינתיים 3D עובד רק על תמונות. שלח תמונה:", reply_markup=CANCEL_KB)
        return
    if context.user_data.get("step") == "chat":
        await msg.reply_text("💬 בסיפור בהודעות אפשר לשלוח טקסט או תמונות (לא סרטונים).", reply_markup=chat_kb(context))
        return
    if context.user_data.get("step") in ("vlen", "vt_len"):
        await msg.reply_text("⏱️ קודם בחר כמה מהסרטון להחליף:", reply_markup=VIDEO_LENGTH_KB)
        return
    if context.user_data.get("step") in CS_STEPS:
        await msg.reply_text("✂️🎭 קודם צריך לבחור כמה פרצופים ולשלוח תמונת פנים, ורק אחר כך את הסרטון.",
                             reply_markup=CANCEL_KB)
        return
    if context.user_data.get("step") in ("vt_src1", "vt_src2"):
        await msg.reply_text("👫 קודם צריך לשלוח תמונות של הפנים, ורק אחר כך את הסרטון.", reply_markup=CANCEL_KB)
        return
    if context.user_data.get("step") == "vt_video":
        await video_received(update, context)
        return
    if context.user_data.get("step") in TWO_STEPS:
        await msg.reply_text("👫 כאן צריך לשלוח תמונה, לא סרטון.", reply_markup=CANCEL_KB)
        return
    if context.user_data.get("step") != "video":
        await msg.reply_text("כדי להחליף פנים בסרטון, בחר קודם מה לעשות:", reply_markup=home_keyboard(context))
        return
    await video_received(update, context)


# ---------- הפעלה ----------

COMMANDS = [
    BotCommand("start", "דף הבית"),
    BotCommand("swap", "החלפת פנים בתמונה"),
    BotCommand("swap2", "2 פרצופים שונים בתמונה אחת"),
    BotCommand("swapvideo", "החלפת פנים בסרטון"),
    BotCommand("swapvideo2", "2 פרצופים שונים בסרטון"),
    BotCommand("char", "דמות AI - אדם שלא קיים"),
    BotCommand("edit", "עריכת סרטון: חיתוך וחיבור קטעים"),
    BotCommand("cutswap", "חיתוך קטעים + החלפת פנים בפעולה אחת"),
    BotCommand("anime", "הפיכת תמונה/סרטון לאנימה"),
    BotCommand("story", "סיפור בסרטון מכמה תמונות"),
    BotCommand("enhance", "בחירת חידוד פנים"),
    BotCommand("color", "צבע עור (0-100, או body = כמו הגוף)"),
    BotCommand("videomode", "מצב סרטונים: מהיר/איכותי"),
    BotCommand("glasses", "איכות ההחלפה: always (מלאה) / auto (מהיר)"),
    BotCommand("cancel", "ביטול / עצירת עיבוד"),
    BotCommand("help", "עזרה"),
]


async def _set_owner_commands(app: Application) -> None:
    # לבעלים בלבד: אותה רשימה + /users
    try:
        await app.bot.set_my_commands(COMMANDS + [BotCommand("users", "ניהול משתמשים")],
                                      scope=BotCommandScopeChat(ACCESS.owner))
    except Exception:
        log.warning("לא הצלחתי לעדכן את רשימת הפקודות של הבעלים", exc_info=True)


async def post_stop(app: Application) -> None:
    """הבוט נסגר (Ctrl+C / stop.sh): עוצרים עיבוד סרטון שרץ, כדי שהסגירה לא תיתקע."""
    for event in list(_active_cancels):
        event.set()


async def post_init(app: Application) -> None:
    # תיקיות זמניות שנשארו אם הבוט נסגר באמצע עיבוד
    for old in Path(tempfile.gettempdir()).glob("swapvideo_*"):
        shutil.rmtree(old, ignore_errors=True)
    # רשימת הפקודות שמופיעה כשמקלידים / בטלגרם
    try:
        await app.bot.set_my_commands(COMMANDS)
    except Exception:
        log.warning("לא הצלחתי לעדכן את רשימת הפקודות", exc_info=True)
    if ACCESS.owner is None:
        _new_claim_code()
    else:
        await _set_owner_commands(app)


def _already_running() -> int | None:
    """אם הבוט כבר רץ דרך run.sh (למשל ברקע) - מחזיר את ה-pid שלו."""
    pidfile = Path(__file__).parent / "bot.pid"
    try:
        pid = int(pidfile.read_text().strip())
        os.kill(pid, 0)  # רק בודק שהתהליך קיים
    except (OSError, ValueError):
        return None
    return None if pid == os.getppid() else pid  # run.sh שהפעיל אותנו - זה בסדר


def main() -> None:
    other = _already_running()
    if other:
        # באנגלית, כי Termux מציג עברית הפוך
        raise SystemExit(f"The bot is already running (pid {other}). To stop it: ./stop.sh")
    load_env()
    # מנקה תווים נסתרים שנכנסים לפעמים בהדבקה (למשל ב-Termux)
    match = re.search(r"\d+:[A-Za-z0-9_-]{30,}", os.environ.get("BOT_TOKEN", ""))
    token = match.group(0) if match else None
    if not token:
        raise SystemExit("❌ חסר BOT_TOKEN. צור קובץ .env (ראה .env.example) ושים בו את הטוקן.")

    # concurrent_updates: כדי שאפשר יהיה ללחוץ 'עצור' בזמן שסרטון בעיבוד
    app = Application.builder().token(token).concurrent_updates(True).post_init(post_init).post_stop(post_stop).build()
    app.add_handler(TypeHandler(Update, gate), group=-1)  # בדיקת הרשאה לפני הכל
    app.add_handler(CommandHandler("claim", claim_cmd))
    app.add_handler(CommandHandler("users", users_cmd))
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("time", time_cmd))
    app.add_handler(CommandHandler("id", id_cmd))
    app.add_handler(CommandHandler("swap", swap_cmd))
    app.add_handler(CommandHandler("swap2", start_two))
    app.add_handler(CommandHandler("swapvideo", swapvideo_cmd))
    app.add_handler(CommandHandler("swapvideo2", start_vtwo))
    app.add_handler(CommandHandler("char", start_char))
    app.add_handler(CommandHandler("edit", start_edit))
    app.add_handler(CommandHandler("cutswap", start_cutswap))
    app.add_handler(CommandHandler("anime", show_anime_styles))
    app.add_handler(CommandHandler("story", story_start))
    app.add_handler(CommandHandler("cancel", cancel_cmd))
    app.add_handler(CommandHandler("enhance", enhance_cmd))
    app.add_handler(CommandHandler("color", color_cmd))
    app.add_handler(CommandHandler("videomode", videomode_cmd))
    app.add_handler(CommandHandler("glasses", glasses_cmd))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.IMAGE, on_photo))
    app.add_handler(MessageHandler(
        filters.VIDEO | filters.VIDEO_NOTE | filters.ANIMATION | filters.Document.VIDEO, on_video))
    app.add_handler(MessageHandler(filters.AUDIO | filters.VOICE | filters.Document.AUDIO, on_audio))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    log.info("הבוט רץ! לעצירה: Ctrl+C")
    try:
        app.run_polling(allowed_updates=Update.ALL_TYPES)
    except InvalidToken:
        raise SystemExit(
            "❌ טלגרם דחה את הטוקן. בדוק ב-.env שהדבקת את הטוקן העדכני מ-@BotFather, בלי רווחים או תווים מיותרים."
        ) from None


if __name__ == "__main__":
    main()
