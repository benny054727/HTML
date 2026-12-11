"""כלי בדיקה: "טלגרם מזויף" שמריץ את הבוט כמו בשיחה אמיתית, ורושם מה הבוט ענה (טקסט + כפתורים).

כל תרחיש מייצר "תמליל". run_all.py משווה אותו לתמליל שנשמר קודם (golden) - כך רואים מיד אם משהו השתנה.
"""

import hashlib
import itertools
import json
import re
import shutil
import subprocess
import sys
import tempfile
from io import BytesIO
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from telegram.error import BadRequest  # noqa: E402
from telegram.ext import ApplicationHandlerStop  # noqa: E402

# פקודה -> שם הפונקציה בבוט (כמו ב-main של bot.py)
COMMANDS = {
    "claim": "claim_cmd", "users": "users_cmd", "start": "start", "help": "help_cmd", "id": "id_cmd",
    "swap": "swap_cmd", "swap2": "start_two", "swapvideo2": "start_vtwo", "edit": "start_edit", "cutswap": "start_cutswap", "swapvideo": "swapvideo_cmd", "anime": "show_anime_styles",
    "story": "story_start", "cancel": "cancel_cmd", "enhance": "enhance_cmd", "color": "color_cmd",
    "videomode": "videomode_cmd", "glasses": "glasses_cmd", "char": "start_char",
}

_PROGRESS = re.compile(r"\.\.\. ?\d+%")             # עדכוני התקדמות - תלויים בזמן, לא נרשמים
_TIMES = re.compile(r"\d+(?:\.\d+)? (שניות|דק')")  # זמנים משתנים בכל הרצה


def md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()[:10]


def _kb(k) -> str:
    if k is None or not hasattr(k, "inline_keyboard"):
        return ""
    return " || " + " | ".join(f"{b.text}<{b.callback_data}>" for row in k.inline_keyboard for b in row)


_EDIT_NAME = re.compile(r"(edit|cutswap)_\d{8}_\d{6}(_\d+)?\.mp4")  # שם קובץ העריכה כולל שעה


def _norm(text: str) -> str:
    return _EDIT_NAME.sub(r"\1_<time>.mp4", _TIMES.sub(r"N \1", text.replace("\n", " / ")))


def _video_info(path: Path) -> str:
    out = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height,nb_read_frames", "-of", "json", str(path)],
                         capture_output=True, text=True).stdout
    s = json.loads(out or "{}").get("streams", [{}])[0]
    audio = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=codec_type",
                            "-of", "csv=p=0", str(path)], capture_output=True, text=True).stdout.strip()
    return f"{s.get('width')}x{s.get('height')} frames={s.get('nb_read_frames')}{' +audio' if audio else ''}"


class Transcript:
    """lines = מה שנבדק בכל מחשב/טלפון. exact = אותו דבר + טביעת אצבע (md5) של כל תמונה שנשלחה.
    (תמונה מחושבת יכולה לצאת שונה בביט אחד בין מחשב לטלפון, לכן md5 נבדק רק מול תמלילים מקומיים.)"""

    def __init__(self):
        self.lines: list[str] = []
        self.exact: list[str] = []

    def add(self, line: str, exact: str | None = None) -> None:
        if not _PROGRESS.search(line.split(" || ")[0]):
            self.lines.append(_norm(line))
            self.exact.append(_norm(exact or line))

    def note(self, text: str) -> None:
        self.lines.append(f"# {text}")
        self.exact.append(f"# {text}")

    def keep_last(self, start: int, n: int) -> None:
        """משאיר מהשורות שנוספו מאז start רק את n האחרונות."""
        for lst in (self.lines, self.exact):
            lst[start:] = lst[len(lst) - n:]


class File:
    """קובץ שהמשתמש "שלח" (תמונה / סרטון / שמע)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.file_size = self.path.stat().st_size

    async def get_file(self):
        return self

    async def download_to_drive(self, dest):
        shutil.copy(self.path, dest)

    async def download_as_bytearray(self):
        return bytearray(self.path.read_bytes())


class Sent:
    """הודעה שהבוט שלח (אפשר לערוך / למחוק אותה)."""

    def __init__(self, h: "Harness", kind: str):
        self.h, self.kind = h, kind

    async def edit_text(self, text, reply_markup=None):
        self.h.t.add(f"  ~edit: {text}{_kb(reply_markup)}")

    async def delete(self):
        self.h.t.add("  ~deleted")


class Chat:
    def __init__(self, h: "Harness", cid: int):
        self.h, self.id = h, cid

    async def send_message(self, text, reply_markup=None, **_):
        self.h.t.add(f"[{self.id}] MSG {text}{_kb(reply_markup)}")
        return Sent(self.h, "text")

    async def send_photo(self, photo, caption=None, reply_markup=None, **_):
        data = bytes(photo if isinstance(photo, (bytes, bytearray)) else photo.read())
        w, hgt = Image.open(BytesIO(data)).size
        rest = f"{caption or ''}{_kb(reply_markup)}"
        self.h.t.add(f"[{self.id}] PHOTO {w}x{hgt} {rest}", f"[{self.id}] PHOTO {w}x{hgt} md5={md5(data)} {rest}")
        return Sent(self.h, "photo")

    async def send_video(self, f, caption=None, reply_markup=None, **_):
        tmp = Path(tempfile.mkstemp(suffix=".mp4")[1])
        tmp.write_bytes(f.read())
        info = _video_info(tmp)
        tmp.unlink()
        self.h.t.add(f"[{self.id}] VIDEO {info} {caption or ''}{_kb(reply_markup)}")
        return Sent(self.h, "video")

    async def send_action(self, *_a, **_k):
        pass


class Message:
    def __init__(self, h, chat, mid, text=None, photo=None, video=None, audio=None, caption=None):
        self.h, self.chat, self.message_id = h, chat, mid
        self.text, self.caption = text, caption
        self.photo = [File(photo)] if photo else []
        self.video = File(video) if video else None
        self.audio = File(audio) if audio else None
        self.document = self.video_note = self.animation = self.voice = None

    async def reply_text(self, text, reply_markup=None, **_):
        return await self.chat.send_message(text, reply_markup)

    async def reply_photo(self, photo, caption=None, reply_markup=None, **_):
        return await self.chat.send_photo(photo, caption, reply_markup)

    async def reply_video(self, f, caption=None, reply_markup=None, **_):
        return await self.chat.send_video(f, caption, reply_markup)


class Query:
    def __init__(self, h, chat, data, kind):
        self.h, self.data, self.kind = h, data, kind
        self.message = Message(h, chat, 0)

    async def answer(self, text=None, **_):
        if text:
            self.h.t.add(f"  (popup: {text})")

    async def edit_message_text(self, text, reply_markup=None, **_):
        if self.kind != "text":
            raise BadRequest("There is no text in the message to edit")
        self.h.t.add(f"  ~edit-text: {text}{_kb(reply_markup)}")

    async def edit_message_caption(self, caption, reply_markup=None, **_):
        self.h.t.add(f"  ~edit-caption: {caption}{_kb(reply_markup)}")

    async def edit_message_reply_markup(self, reply_markup=None, **_):
        self.h.t.add(f"  ~buttons:{_kb(reply_markup) or ' (removed)'}")


class User:
    def __init__(self, uid: int, name: str, username=None):
        self.id, self.full_name, self.first_name, self.username = uid, name, name, username


class Update:
    def __init__(self, user, chat, message=None, query=None):
        self.effective_user, self.effective_chat = user, chat
        self.message, self.callback_query = message, query
        self.effective_message = message or (query.message if query else None)


class FakeBot:
    def __init__(self, h):
        self.h = h

    async def send_message(self, chat_id, text, reply_markup=None, **_):
        self.h.t.add(f"[{chat_id}] MSG {text}{_kb(reply_markup)}")

    async def set_my_commands(self, cmds, scope=None, **_):
        self.h.t.add(f"  (commands: {len(cmds)} for {'chat ' + str(scope.chat_id) if scope else 'all'})")


class App:
    def __init__(self, h):
        self.bot = FakeBot(h)


class Context:
    def __init__(self, h):
        self.user_data, self.chat_data, self.bot_data, self.args = {}, {}, {}, []
        self.application = App(h)
        self.bot = self.application.bot


OWNER = User(111, "Owner")


class Harness:
    """שיחה אחת עם הבוט. משתמש ברירת מחדל: הבעלים (מורשה)."""

    def __init__(self, workdir: Path, owner: bool = True):
        import access
        import bot
        self.bot, self.t, self.workdir = bot, Transcript(), workdir
        bot.ACCESS = access.Access(workdir / "access.json")
        if owner:
            bot.ACCESS.owner = OWNER.id
            bot.ACCESS.allowed[OWNER.id] = OWNER.full_name
        self._ids = itertools.count(100)
        self._ctx: dict[int, Context] = {}
        self._chats: dict[int, Chat] = {}

    def ctx(self, user=OWNER) -> Context:
        return self._ctx.setdefault(user.id, Context(self))

    def chat(self, user=OWNER) -> Chat:
        return self._chats.setdefault(user.id, Chat(self, user.id))

    async def _run(self, user, upd, handler) -> str:
        ctx = self.ctx(user)
        try:
            await self.bot.gate(upd, ctx)
        except ApplicationHandlerStop:
            return "STOPPED"
        await handler(upd, ctx)
        return "ok"

    def _msg(self, user, **kw) -> Message:
        return Message(self, self.chat(user), next(self._ids), **kw)

    async def say(self, text: str, user=OWNER) -> str:
        """טקסט או פקודה (/start ...)."""
        msg = self._msg(user, text=text)
        upd = Update(user, self.chat(user), message=msg)
        if text.startswith("/"):
            name, *args = text[1:].split()
            self.ctx(user).args = args
            return await self._run(user, upd, getattr(self.bot, COMMANDS[name]))
        return await self._run(user, upd, self.bot.on_text)

    async def press(self, data: str, kind: str = "text", user=OWNER) -> str:
        """לחיצה על כפתור. kind="photo" = הכפתור נמצא מתחת לתמונה (אי אפשר לערוך אותה לטקסט)."""
        chat = self.chat(user)
        return await self._run(user, Update(user, chat, query=Query(self, chat, data, kind)), self.bot.on_button)

    async def photo(self, path, caption=None, user=OWNER) -> str:
        msg = self._msg(user, photo=path, caption=caption)
        return await self._run(user, Update(user, self.chat(user), message=msg), self.bot.on_photo)

    async def video(self, path, user=OWNER) -> str:
        msg = self._msg(user, video=path)
        return await self._run(user, Update(user, self.chat(user), message=msg), self.bot.on_video)

    async def audio(self, path, user=OWNER) -> str:
        msg = self._msg(user, audio=path)
        return await self._run(user, Update(user, self.chat(user), message=msg), self.bot.on_audio)

    def section(self, name: str) -> None:
        self.t.note(name)

    def state(self, user=OWNER, **extra) -> None:
        """רושם את מצב השיחה (השלב, ועוד ערכים שמעניינים)."""
        ud = self.ctx(user).user_data
        parts = [f"step={ud.get('step')}"] + [f"{k}={v}" for k, v in extra.items()]
        self.t.note("  state: " + ", ".join(parts))


def temp_dirs() -> set:
    return set(Path(tempfile.gettempdir()).glob("swapvideo_*"))
