"""דברים משותפים לכל חלקי הבוט: הגדרות, כפתורים, מודלים, עזרים."""

import asyncio
import logging
import shutil

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)

log = logging.getLogger("bot")


CONSENT = "⚠️ השתמש רק בתמונות וסרטונים של אנשים שהסכימו לכך."
TG_DOWNLOAD_LIMIT = 20 * 1024 * 1024  # בוט יכול להוריד מטלגרם קבצים עד 20MB
TG_UPLOAD_LIMIT = 50 * 1024 * 1024    # ולשלוח עד 50MB
HOME_TEXT = "🏠 תפריט ראשי"  # הכפתור הקבוע בתחתית המסך


# המודלים נטענים פעם אחת, בפעם הראשונה שמישהו מבקש החלפה
_swapper = None
_swap_lock = asyncio.Lock()
_active_cancels: set = set()  # עיבודי סרטון שרצים עכשיו - כדי לעצור אותם כשהבוט נסגר


def _load_swapper():
    global _swapper
    if _swapper is None:
        import faceswap  # נטען רק כשצריך, כי זה כבד

        _swapper = faceswap.FaceSwapper()
    return _swapper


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

DEFAULT_COLOR = 0  # אחוז העברת צבע העור כברירת מחדל (0 = הצבע של תמונת היעד)
COLOR_CHOICES = (0, 30, 60, 100)
COLOR_BODY = "body"  # מצב נוסף: צבע הפנים כמו הגוף של האדם בתמונת היעד (= faceswap.BODY)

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


def _color(context) -> int | str:
    """אחוז (0-100), או COLOR_BODY."""
    return context.chat_data.get("color", DEFAULT_COLOR)


def _color_label(value) -> str:
    return "כמו הגוף" if value == COLOR_BODY else f"{value}%"


def _color_arg(context) -> float | str:
    """מה שעובר להחלפת הפנים: 0..1, או COLOR_BODY."""
    value = _color(context)
    return value if value == COLOR_BODY else value / 100


def _video_mode(context) -> str:
    return context.chat_data.get("video_mode", DEFAULT_VIDEO_MODE)


def _glasses(context) -> str:
    return context.chat_data.get("glasses", DEFAULT_GLASSES)


# ---------- כפתורים ----------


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


VIDEO_LENGTH_TEXT = "✅ קיבלתי.\n\n⏱️ כמה מהסרטון להחליף? (סרטון ארוך יותר ייחתך. ארוך יותר = לוקח יותר זמן)"
VIDEO_LENGTH_KB = InlineKeyboardMarkup(
    [[btn(f"{n} שניות", f"vlen:{n}") for n in (15, 30, 60)], [btn("❌ ביטול", "cancel")]])


def after_result_kb(kind: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[btn("🔁 עוד אחד", f"go:{kind}"), btn("🏠 תפריט ראשי", "home")]])


def _mark(selected: bool, text: str) -> str:
    return f"✅ {text}" if selected else text


# ---------- עזרים ----------


async def _download(update: Update) -> bytes:
    msg = update.message
    file = await (msg.photo[-1] if msg.photo else msg.document).get_file()
    return bytes(await file.download_as_bytearray())


PICK_LIMIT = 10  # כמה פנים לכל היותר מציגים לבחירה


def _drop_video_job(context) -> None:
    """מוחק סרטון שמחכה לאישור תצוגה מקדימה (והקבצים שלו)."""
    job = context.chat_data.pop("video_job", None)
    if job:
        shutil.rmtree(job["workdir"], ignore_errors=True)


async def _flush(pending: list) -> None:
    """מחכים שעדכוני ההתקדמות יסתיימו, כדי שלא ידרסו את ההודעה הבאה."""
    await asyncio.gather(*(asyncio.wrap_future(f) for f in pending), return_exceptions=True)


class _Stopped(Exception):
    """עצרו את הסרטון עוד לפני שהעיבוד התחיל."""
