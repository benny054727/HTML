"""בוט טלגרם להחלפת פנים בתמונות ובסרטונים - מותאם להרצה ב-Termux."""

import asyncio
import logging
import os
import re
import shutil
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from telegram import (
    BotCommand,
    BotCommandScopeChat,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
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

logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger(__name__)

CONSENT = "⚠️ השתמש רק בתמונות וסרטונים של אנשים שהסכימו לכך."
TG_DOWNLOAD_LIMIT = 20 * 1024 * 1024  # בוט יכול להוריד מטלגרם קבצים עד 20MB
TG_UPLOAD_LIMIT = 50 * 1024 * 1024    # ולשלוח עד 50MB

HOME_TEXT = "🏠 תפריט ראשי"  # הכפתור הקבוע בתחתית המסך

ACCESS = Access()  # מי מורשה להשתמש בבוט (access.json)
MAX_CLAIM_TRIES = 5  # אחרי 5 קודים שגויים - נוצר קוד חדש

# המודלים נטענים פעם אחת, בפעם הראשונה שמישהו מבקש החלפה
_swapper = None
_anime = None  # הפיכה לאנימה - נטען רק כשצריך
_swap_lock = asyncio.Lock()
_active_cancels: set = set()  # עיבודי סרטון שרצים עכשיו - כדי לעצור אותם כשהבוט נסגר


def _load_swapper():
    global _swapper
    if _swapper is None:
        import faceswap  # נטען רק כשצריך, כי זה כבד

        _swapper = faceswap.FaceSwapper()
    return _swapper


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


# ---------- הגדרות ----------

DEFAULT_ENHANCE = "gpen"
ENHANCE_INFO = {
    "gpen1024": "GPEN 1024 - איכות מקסימלית (קצת יותר איטי)",
    "gpen": "GPEN - חידוד חזק, חד ומפורט",
    "restore": "RestoreFormer++ - חידוד טבעי",
    "gfpgan": "GFPGAN - חידוד עדין",
    "off": "בלי חידוד - הכי מהיר",
}
ENHANCE_SHORT = {"gpen1024": "GPEN 1024", "gpen": "GPEN", "restore": "RestoreFormer", "gfpgan": "GFPGAN", "off": "כבוי"}

DEFAULT_COLOR = 60  # אחוז העברת צבע העור כברירת מחדל
COLOR_CHOICES = (0, 30, 60, 100)

DEFAULT_VIDEO_MODE = "fast"
VIDEO_MODE_INFO = {
    "fast": "מהיר - 10 פריימים לשנייה, עד 720p, בלי חידוד",
    "quality": "איכותי - עד 30 פריימים לשנייה, עד 1080p, עם החידוד שנבחר (איטי מאוד!)",
}
VIDEO_MODE_SHORT = {"fast": "מהיר", "quality": "איכותי"}

DEFAULT_GLASSES = "always"  # איכות מלאה כברירת מחדל
GLASSES_INFO = {
    "always": "איכות מלאה - תמיד שני שלבי החלפה (מדויק, איטי יותר)",
    "auto": "מהיר - שלב מחיקת המשקפיים רק כשמזוהים משקפיים (דמיון קצת פחות מדויק)",
}
GLASSES_SHORT = {"always": "מלאה", "auto": "מהירה"}


def _enhance(context) -> str:
    return context.chat_data.get("enhance", DEFAULT_ENHANCE)


def _color(context) -> int:
    return context.chat_data.get("color", DEFAULT_COLOR)


def _video_mode(context) -> str:
    return context.chat_data.get("video_mode", DEFAULT_VIDEO_MODE)


def _glasses(context) -> str:
    return context.chat_data.get("glasses", DEFAULT_GLASSES)


# ---------- מקלדות (כפתורים) ----------

def btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text, callback_data=data)


HOME_KEYBOARD = ReplyKeyboardMarkup([[KeyboardButton(HOME_TEXT)]], resize_keyboard=True, is_persistent=True)
CANCEL_KB = InlineKeyboardMarkup([[btn("❌ ביטול", "cancel")]])
STOP_KB = InlineKeyboardMarkup([[btn("⛔ עצור עיבוד", "stop")]])
BACK_HOME_KB = InlineKeyboardMarkup([[btn("🏠 תפריט ראשי", "home")]])


def home_keyboard(context) -> InlineKeyboardMarkup:
    """התפריט הראשי: 4 קבוצות + עזרה. כל קבוצה פותחת תת-תפריט באותה הודעה."""
    return InlineKeyboardMarkup([
        [btn("🔄 החלפת פנים", "grp:swap"), btn("🎨 יצירה וסגנון", "grp:create")],
        [btn("📖 סיפורים", "grp:stories"), btn("⚙️ הגדרות", "grp:settings")],
        [btn("❓ עזרה", "help")],
    ])


def group_menu(context, name: str) -> tuple[str, InlineKeyboardMarkup]:
    """תת-תפריט של קבוצה מהתפריט הראשי."""
    back = [btn("⬅️ חזרה", "home")]
    if name == "swap":
        text = "🔄 החלפת פנים - במה?"
        rows = [[btn("📸 החלפה בתמונה", "go:photo"), btn("🎬 החלפה בסרטון", "go:video")]]
    elif name == "create":
        text = "🎨 יצירה וסגנון - מה לעשות?"
        rows = [[btn("🎨 יצירה עם AI", "go:ai"), btn("🌸 הפוך לאנימה", "go:anime")],
                [btn("🧸 תמונה ל-3D", "go:3d")]]
    elif name == "stories":
        text = "📖 סיפורים - איזה סוג?"
        rows = [[btn("📖 סיפור בסרטון", "go:story"), btn("💬 סיפור בהודעות", "go:chat")]]
    else:
        text = "⚙️ הגדרות (לחץ כדי לשנות):"
        rows = [[btn(f"✨ חידוד: {ENHANCE_SHORT[_enhance(context)]}", "menu:enhance"),
                 btn(f"🎨 צבע עור: {_color(context)}%", "menu:color")],
                [btn(f"⚙️ סרטון: {VIDEO_MODE_SHORT[_video_mode(context)]}", "menu:vmode"),
                 btn(f"👓 איכות: {GLASSES_SHORT[_glasses(context)]}", "menu:glasses")]]
    return text, InlineKeyboardMarkup(rows + [back])


def after_result_kb(kind: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[btn("🔁 עוד אחד", f"go:{kind}"), btn("🏠 תפריט ראשי", "home")]])


def _mark(selected: bool, text: str) -> str:
    return f"✅ {text}" if selected else text


def settings_menu(context, which: str) -> tuple[str, InlineKeyboardMarkup]:
    back = [btn("⬅️ חזרה להגדרות", "grp:settings"), btn("🏠 תפריט ראשי", "home")]
    if which == "enhance":
        cur = _enhance(context)
        rows = [[btn(_mark(k == cur, v), f"set:enhance:{k}")] for k, v in ENHANCE_INFO.items()]
        text = "✨ בחר חידוד פנים (אחרי ההחלפה):"
    elif which == "color":
        cur = _color(context)
        rows = [[btn(_mark(v == cur, f"{v}%"), f"set:color:{v}") for v in COLOR_CHOICES]]
        text = ("🎨 כמה מצבע העור של התמונה המקורית להעביר?\n"
                "0% = הצבע של תמונת היעד, 100% = הצבע של התמונה המקורית.\n"
                "(ערך אחר: /color 45)")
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
    "🎨 יצירה עם AI:\n"
    "1. 🎨 יצירה וסגנון ← 'יצירה עם AI'\n"
    "2. שולחים תמונה של הפנים\n"
    "3. כותבים באנגלית מה רוצים, למשל: on a beach at sunset\n"
    "הבוט יוצר תמונה ושם בה את הפנים (כ-1-2 דקות, הכל בטלפון).\n\n"
    "📸 החלפה בתמונה:\n"
    "1. 🔄 החלפת פנים ← 'החלפה בתמונה'\n"
    "2. שולחים תמונה מקורית - ממנה נלקחות הפנים\n"
    "3. שולחים תמונת יעד - אליה מועברות הפנים\n\n"
    "🎬 החלפה בסרטון:\n"
    "1. 🔄 החלפת פנים ← 'החלפה בסרטון'\n"
    "2. שולחים תמונה מקורית\n"
    "3. שולחים סרטון (עד 20MB, נחתך ל-15 שניות)\n"
    "4. מקבלים תצוגה מקדימה של פריים אחד - ולוחצים 'המשך' או 'בטל'\n"
    "אפשר לעצור עיבוד באמצע עם '⛔ עצור עיבוד'.\n\n"
    "🙂 הבוט זוכר את התמונה המקורית האחרונה - אפשר להשתמש בה שוב בלחיצה.\n\n"
    "⚙️ ההגדרות (חידוד, צבע עור, מצב סרטון, איכות) נשמרות עד שמשנים אותן.\n\n"
    "פקודות: /swap /swapvideo /enhance /color /videomode /cancel\n\n"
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


# ---------- דף הבית ----------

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
    if text != HOME_TEXT and context.user_data.get("step") == "aiprompt":
        await on_ai_prompt(update, context, text)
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
    if text != HOME_TEXT and context.user_data.get("step"):
        await update.message.reply_text("📎 מחכה לקובץ. לביטול:", reply_markup=CANCEL_KB)
        return
    await show_home(update, context)


# ---------- התחלת החלפה ----------

async def begin_flow(update: Update, context: ContextTypes.DEFAULT_TYPE, kind: str) -> None:
    context.user_data.clear()
    _drop_video_job(context)  # תצוגה מקדימה ישנה שלא אושרה - נמחקת
    if kind == "photo":
        context.user_data["step"] = "source"
        text = "📸 החלפת פנים בתמונה\n\n1️⃣ שלח עכשיו את התמונה המקורית - ממנה אקח את הפנים."
    elif kind == "ai":
        context.user_data["step"] = "aisource"
        text = ("🎨 יצירה עם AI\n\n1️⃣ שלח עכשיו תמונה של הפנים - אותן אשים בתמונה שתיווצר.\n"
                "(הכל נוצר כאן בטלפון, בלי לשלוח לשום שירות חיצוני)")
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
    elif context.user_data.get("step") == "aisource":
        context.user_data["step"] = "aiprompt"
        text = AI_PROMPT_TEXT
    elif context.user_data.get("step") == "story_face":
        context.user_data["step"] = "story"
        await update.effective_chat.send_message(STORY_PHOTOS_TEXT, reply_markup=STORY_KB)
        return
    elif context.user_data.get("step") == "chat_face":
        context.user_data["step"] = "chat"
        await update.effective_chat.send_message(_chat_intro(context), reply_markup=chat_kb(context))
        return
    else:
        context.user_data["step"] = "video"
        text = "✅ קיבלתי.\n\n2️⃣ עכשיו שלח את הסרטון - אליו אעביר את הפנים (עד 20MB)."
    await update.effective_chat.send_message(text, reply_markup=CANCEL_KB)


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
        await update.message.reply_text(f"🎨 כרגע: {_color(context)}%\n\n{text}", reply_markup=kb)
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

    if data.startswith("vpick:"):
        await on_video_pick(update, context, data[6:])
        return

    if data.startswith("vjob:"):
        await on_video_job_button(update, context, data[5:])
        return

    if data == "src:last":
        last = context.chat_data.get("last_source")
        if not last or context.user_data.get("step") not in ("source", "vsource", "aisource", "story_face", "chat_face"):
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
    elif data == "ai:again":
        # עוד יצירה עם אותן פנים - ישר לשלב התיאור
        last = context.chat_data.get("last_source")
        if not last:
            await begin_flow(update, context, "ai")
        else:
            context.user_data.clear()
            context.user_data.update(step="aiprompt", source=last)
            await update.effective_chat.send_message(AI_PROMPT_TEXT, reply_markup=CANCEL_KB)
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


# ---------- קבלת תמונות ----------

async def _download(update: Update) -> bytes:
    msg = update.message
    file = await (msg.photo[-1] if msg.photo else msg.document).get_file()
    return bytes(await file.download_as_bytearray())


async def on_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    step = context.user_data.get("step")

    if step in ("source", "vsource", "aisource", "story_face", "chat_face"):
        await _accept_source(update, context, await _download(update))
        return

    if step == "aiprompt":
        await msg.reply_text("✏️ עכשיו צריך לכתוב תיאור (באנגלית), לא לשלוח תמונה.", reply_markup=CANCEL_KB)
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

    if step == "video":
        await msg.reply_text("🎬 עכשיו צריך לשלוח סרטון, לא תמונה.", reply_markup=CANCEL_KB)
        return

    if step != "target":
        await msg.reply_text("כדי להחליף פנים, בחר קודם מה לעשות:", reply_markup=home_keyboard(context))
        return

    source = context.user_data["source"]
    target = await _download(update)
    context.user_data.clear()
    await _photo_swap(update, context, source, target)


PICK_LIMIT = 10  # כמה פנים לכל היותר מציגים לבחירה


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
            color = _color(context) / 100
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


# ---------- יצירה עם AI ----------

AI_PROMPT_TEXT = (
    "✅ קיבלתי.\n\n2️⃣ עכשיו כתוב באנגלית מה אתה רוצה בתמונה. למשל:\n"
    "• on a beach at sunset\n"
    "• as an astronaut on the moon\n"
    "• in a suit at a wedding\n"
    "• as a superhero, comic book style"
)
AI_AGAIN_KB = InlineKeyboardMarkup([[btn("🔁 תיאור אחר", "ai:again"), btn("🏠 תפריט ראשי", "home")]])


async def ai_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await begin_flow(update, context, "ai")


async def on_ai_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE, scene: str) -> None:
    msg = update.message
    import aigen  # נטען רק כשצריך

    if any("\u0590" <= c <= "\u05ff" for c in scene):
        await msg.reply_text("✏️ בינתיים צריך לכתוב את התיאור באנגלית (המודל לא מבין עברית). נסה שוב:",
                             reply_markup=CANCEL_KB)
        return
    if len(scene) > 300:
        await msg.reply_text("✏️ התיאור ארוך מדי. נסה תיאור קצר יותר (עד 300 תווים):", reply_markup=CANCEL_KB)
        return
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
                "./stop.sh\npython gen_test.py run\n./run.sh --background",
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


# ---------- סיפור בסרטון ----------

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
        await update.effective_chat.send_message(f"✅ הודעה {n}: יוחלף {who}.\n\n{_chat_next_text(context)}",
                                                 reply_markup=chat_kb(context))
        return
    line = f"\n✏️ שורה: {item['caption']}" if item["caption"] else "\n✏️ אפשר לכתוב עכשיו שורה לתמונה הזו."
    await update.effective_chat.send_message(f"✅ תמונה {n}: {who}.{line}\n\nשלח את התמונה הבאה, או לחץ 'סיימתי'.",
                                             reply_markup=STORY_KB)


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


async def story_make(update: Update, context: ContextTypes.DEFAULT_TYPE, music: Path | None,
                     workdir: Path | None = None) -> None:
    import story
    chat = update.effective_chat
    chosen_list = [it.get("chosen") for it in _story_items(context)]
    items = [(it["data"], it["caption"]) for it in _story_items(context)]
    face = context.user_data.get("source")  # סיפור עם החלפת פנים
    context.user_data.clear()
    enhance = None if _enhance(context) == "off" else _enhance(context)
    color = _color(context) / 100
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


# ---------- סיפור בהודעות ----------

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
    color = _color(context) / 100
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
                "./stop.sh\npython gen_test.py run\n./run.sh --background",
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


# ---------- קבלת סרטונים ----------

def _glasses_line(job: dict) -> str:
    if job["glasses"] == "always":
        return "👓 איכות מלאה"
    if job["remove_glasses"]:
        return "👓 מצב מהיר: זוהו משקפיים - הבוט ימחק אותם"
    return "⚡ מצב מהיר: לא זוהו משקפיים (לדמיון מדויק יותר: 👓 'איכות מלאה')"


def _drop_video_job(context) -> None:
    """מוחק סרטון שמחכה לאישור תצוגה מקדימה (והקבצים שלו)."""
    job = context.chat_data.pop("video_job", None)
    if job:
        shutil.rmtree(job["workdir"], ignore_errors=True)


async def on_video(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """קיבלנו סרטון: מורידים, ושולחים תצוגה מקדימה של פריים אחד לפני העיבוד המלא."""
    msg = update.message
    if context.user_data.get("step") == "anime":
        await anime_video(update, context)
        return
    if context.user_data.get("step") == "3d":
        await msg.reply_text("🧸 בינתיים 3D עובד רק על תמונות. שלח תמונה:", reply_markup=CANCEL_KB)
        return
    if context.user_data.get("step") == "chat":
        await msg.reply_text("💬 בסיפור בהודעות אפשר לשלוח טקסט או תמונות (לא סרטונים).", reply_markup=chat_kb(context))
        return
    if context.user_data.get("step") != "video":
        await msg.reply_text("כדי להחליף פנים בסרטון, בחר קודם מה לעשות:", reply_markup=home_keyboard(context))
        return
    media = msg.video or msg.video_note or msg.animation or msg.document
    if media.file_size and media.file_size > TG_DOWNLOAD_LIMIT:
        await msg.reply_text(
            f"😕 הסרטון גדול מדי ({media.file_size / 1024 / 1024:.0f}MB). "
            "טלגרם מאפשר לבוט לקבל עד 20MB. שלח סרטון קצר יותר.",
            reply_markup=CANCEL_KB,
        )
        return

    _drop_video_job(context)
    job = {
        "source": context.user_data["source"],
        "mode": _video_mode(context),
        "enhance": None if _enhance(context) == "off" else _enhance(context),
        "color": _color(context) / 100,
        "glasses": _glasses(context),
        "workdir": Path(tempfile.mkdtemp(prefix="swapvideo_")),
    }
    job["in_path"] = job["workdir"] / "in.mp4"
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
            await status.edit_text("🔍 מחפש פנים בסרטון...", reply_markup=STOP_KB)
            swapper = await asyncio.to_thread(_load_swapper)
            import video  # noqa: E402 - נטען רק כשצריך

            sc = await asyncio.to_thread(video.scan, swapper, job["in_path"], job["mode"], job["glasses"])
            job["scan"], job["remove_glasses"] = sc, sc["remove_glasses"]
            if len(sc["faces"]) > 1:  # כמה אנשים - קודם בוחרים את מי להחליף
                numbered = await asyncio.to_thread(video.numbered, sc)
                context.chat_data["video_job"] = job
                keep = True
                await status.delete()
                nums = [btn(str(i), f"vpick:{i}") for i in range(1, len(sc["faces"]) + 1)]
                rows = [nums[i:i + 5] for i in range(0, len(nums), 5)]
                rows.append([btn("👥 כולם", "vpick:all"), btn("❌ ביטול", "vjob:no")])
                await msg.reply_photo(numbered, caption=f"👥 יש בסרטון {len(sc['faces'])} אנשים. את מי להחליף?",
                                      reply_markup=InlineKeyboardMarkup(rows))
                return
            await status.edit_text("🔍 מכין תצוגה מקדימה...", reply_markup=STOP_KB)
            preview_jpg, sec_per_frame = await _make_preview(swapper, job)
        if cancel.is_set():
            raise _Stopped()
        context.chat_data["video_job"] = job
        keep = True
        await status.delete()
        await _send_preview(update.effective_chat, job, preview_jpg, sec_per_frame)
    except Exception as e:
        await _video_error(status, e)
    finally:
        _active_cancels.discard(cancel)
        if context.chat_data.get("video_cancel") is cancel:
            context.chat_data.pop("video_cancel", None)
        if not keep:
            shutil.rmtree(job["workdir"], ignore_errors=True)


async def _make_preview(swapper, job: dict) -> tuple[bytes, float]:
    import video
    src = await asyncio.to_thread(swapper.prepare_source, job["source"])
    return await asyncio.to_thread(video.preview, swapper, src, job["scan"], job.get("chosen"), job["mode"],
                                   job["enhance"], job["color"])


async def _send_preview(chat, job: dict, preview_jpg: bytes, sec_per_frame: float) -> None:
    total = job["scan"]["total"]
    minutes = max(1, round(sec_per_frame * total * 1.15 / 60))  # +15% לפירוק והרכבה
    who = ""
    if job.get("chosen"):
        who = "👥 כל האנשים\n" if job.get("pick") == "all" else f"👤 אדם מספר {job['pick']}\n"
    await chat.send_photo(
        preview_jpg,
        caption=(f"👀 תצוגה מקדימה - ככה ייראו הפנים בסרטון.\n\n{who}"
                 f"{_glasses_line(job)}\n"
                 f"⏱️ עיבוד הסרטון המלא: {total} פריימים, בערך {minutes} דק'.\n"
                 "להמשיך?"),
        reply_markup=InlineKeyboardMarkup([[btn("✅ המשך לסרטון המלא", "vjob:go"), btn("❌ בטל", "vjob:no")]]),
    )


async def on_video_pick(update: Update, context: ContextTypes.DEFAULT_TYPE, choice: str) -> None:
    """נבחר אדם (או כולם) בסרטון -> תצוגה מקדימה של הבחירה."""
    query = update.callback_query
    job = context.chat_data.get("video_job")
    if not job or "scan" not in job or job.get("chosen"):
        await query.answer("פג תוקף - שלח את הסרטון שוב")
        return
    faces = job["scan"]["faces"]
    job["chosen"] = faces if choice == "all" else [faces[int(choice) - 1]]
    job["pick"] = choice
    await query.answer("👥 כולם" if choice == "all" else f"אדם {choice}")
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
        await _video_error(status, e)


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
        await query.edit_message_caption("❌ בוטל.", reply_markup=after_result_kb("video"))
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

            src = await asyncio.to_thread(swapper.prepare_source, job["source"])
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
                                               job["remove_glasses"], job.get("chosen"))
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
        took = (time.monotonic() - started) / 60
        if out_path.stat().st_size > TG_UPLOAD_LIMIT:
            await status.edit_text("😕 הסרטון שיצא גדול מ-50MB, וטלגרם לא מאפשר לבוט לשלוח אותו. נסה סרטון קצר יותר.",
                                   reply_markup=after_result_kb("video"))
            return
        await status.edit_text("📤 שולח...")
        await chat.send_action("upload_video")
        caption = f"✅ הנה! ({info['frames']} פריימים, {took:.1f} דק')"
        if info["trimmed"]:
            caption += f"\n✂️ הסרטון נחתך ל-{video.MAX_SECONDS} השניות הראשונות."
        if info["swapped"] < info["frames"]:
            caption += f"\nℹ️ ב-{info['frames'] - info['swapped']} פריימים לא זוהו פנים, והם נשארו כמו שהם."
        with out_path.open("rb") as f:
            await chat.send_video(f, caption=caption, supports_streaming=True,
                                  read_timeout=300, write_timeout=300, reply_markup=after_result_kb("video"))
        await status.delete()
    except Exception as e:
        await _video_error(status, e)
    finally:
        _active_cancels.discard(cancel)
        if context.chat_data.get("video_cancel") is cancel:
            context.chat_data.pop("video_cancel", None)
        shutil.rmtree(job["workdir"], ignore_errors=True)


async def _flush(pending: list) -> None:
    """מחכים שעדכוני ההתקדמות יסתיימו, כדי שלא ידרסו את ההודעה הבאה."""
    await asyncio.gather(*(asyncio.wrap_future(f) for f in pending), return_exceptions=True)


async def _video_error(status, e: Exception) -> None:
    name = type(e).__name__
    if isinstance(e, FileNotFoundError):
        log.error("חסרים קבצי מודלים: %s", e)
        await status.edit_text(f"❌ חסרים קבצי המודלים: {e}\n\nב-Termux הרץ: python download_models.py",
                               reply_markup=BACK_HOME_KB)
    elif name in ("Cancelled", "_Stopped"):
        await status.edit_text("⛔ העיבוד נעצר.", reply_markup=after_result_kb("video"))
    elif name == "FfmpegMissing":
        await status.edit_text("❌ חסר ffmpeg. ב-Termux עצור את הבוט (Ctrl+C) והרץ:\npkg install ffmpeg",
                               reply_markup=BACK_HOME_KB)
    elif name == "NoFaceError":
        await status.edit_text("😕 לא מצאתי פנים בתמונה המקורית. נסה תמונה אחרת.",
                               reply_markup=after_result_kb("video"))
    elif name == "NoFaceInVideo":
        await status.edit_text("😕 לא מצאתי פנים בסרטון. נסה סרטון אחר.",
                               reply_markup=after_result_kb("video"))
    else:
        log.exception("החלפת פנים בסרטון נכשלה", exc_info=e)
        await status.edit_text("❌ משהו השתבש בעיבוד הסרטון. נסה שוב.",
                               reply_markup=after_result_kb("video"))


class _Stopped(Exception):
    """עצרו את הסרטון עוד לפני שהעיבוד התחיל."""


# ---------- הפעלה ----------

COMMANDS = [
    BotCommand("start", "דף הבית"),
    BotCommand("swap", "החלפת פנים בתמונה"),
    BotCommand("swapvideo", "החלפת פנים בסרטון"),
    BotCommand("ai", "יצירת תמונה עם AI"),
    BotCommand("anime", "הפיכת תמונה/סרטון לאנימה"),
    BotCommand("story", "סיפור בסרטון מכמה תמונות"),
    BotCommand("enhance", "בחירת חידוד פנים"),
    BotCommand("color", "העברת צבע עור (0-100)"),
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
    app.add_handler(CommandHandler("swapvideo", swapvideo_cmd))
    app.add_handler(CommandHandler("ai", ai_cmd))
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
