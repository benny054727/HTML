"""תרחישי הבדיקה: כל תרחיש = שיחה עם הבוט, מההתחלה ועד התוצאה.

BASIC - רצים תמיד (בלי מודלים אמיתיים ובלי תמונות אישיות). התמלילים שלהם נשמרים ב-tests/golden.
LOCAL - צריכים את מודלי הפנים ותמונות שלך (BOT_MODELS, BOT_TEST_PHOTOS). התמלילים שלהם נשמרים רק
        אצלך, ב-tests/golden_local (לא עולה לגיטהאב - יש בהם פרטים מהתמונות שלך).
"""

import asyncio
import json
import time
from pathlib import Path

import fakes
from harness import Harness, User, temp_dirs

STRANGER, FRIEND = User(222, "Stranger", "stranger1"), User(333, "Friend")


class Env:
    """קבצים שהתרחישים צריכים."""

    def __init__(self, work: Path, photos: Path | None, models: Path | None):
        self.work, self.photos, self.models = work, photos, models
        self.p = [fakes.photo(work / f"p{i}.jpg", i) for i in range(1, 4)]
        self.wide = fakes.photo(work / "wide.jpg", 9, (800, 450))
        self.music = fakes.audio(work / "music.mp3")
        self.video = fakes.video(work / "clip.mp4")
        self.sd = fakes.sd_model(work / "sd") if fakes.has_onnx() else None
        self.tr = fakes.marian_model(work / "tr") if fakes.has_onnx() else None

    def photo(self, name: str) -> Path:
        return self.photos / name


async def _left(h: Harness, before: set) -> None:
    h.t.note(f"  temp dirs left: {len(temp_dirs() - before)}")


# ---------------- BASIC ----------------

async def menus(h: Harness, env: Env) -> None:
    h.section("/start");                await h.say("/start")
    h.section("random text -> home");   await h.say("שלום")
    h.section("bottom home button");    await h.say(h.bot.HOME_TEXT)
    for g in ("swap", "create", "stories", "settings"):
        h.section(f"group {g}");        await h.press(f"grp:{g}")
    for m in ("enhance", "color", "vmode", "glasses"):
        h.section(f"settings {m}");     await h.press(f"menu:{m}")
    h.section("change settings")
    for d in ("set:enhance:gpen1024", "set:color:30", "set:vmode:quality", "set:glasses:auto"):
        await h.press(d)
    h.section("press the selected option again"); await h.press("set:color:30")
    h.section("bad value ignored");     await h.press("set:enhance:nope")
    h.section("settings show new values"); await h.press("grp:settings")
    h.section("group from under a photo"); await h.press("grp:create", "photo")
    h.section("settings from under a photo"); await h.press("menu:color", "photo")
    h.section("home from under a photo"); await h.press("home", "photo")
    h.section("help");                  await h.press("help")
    h.section("/help");                 await h.say("/help")
    h.section("/id");                   await h.say("/id")
    h.section("text commands")
    for cmd in ("/enhance", "/enhance xyz", "/enhance gfpgan", "/color", "/color 45", "/color 200", "/color abc",
                "/videomode", "/videomode fast", "/glasses", "/glasses always", "/glasses x", "/color body",
                "/color", "/color גוף", "/color 60"):
        await h.say(cmd)
    h.section("stop with nothing running"); await h.press("stop")
    h.section("cancel");                await h.press("go:photo"); await h.press("cancel")
    h.section("cancel under a photo");  await h.press("go:photo"); await h.press("cancel", "photo")
    h.section("/cancel");               await h.say("/cancel")
    h.section("text while waiting for a file"); await h.press("go:photo"); await h.say("hi")
    h.section("photo with no flow");    await h.say("/cancel"); await h.photo(env.p[0])
    h.section("video with no flow");    await h.video(env.video)
    h.section("audio with no flow");    await h.audio(env.music)
    h.section("old buttons with no flow")
    for d in ("src:last", "pick:1", "vpick:1", "vjob:go", "spick:5:1", "cpick:5:1", "story:done", "chat:done",
              "3d:less"):
        await h.press(d, "photo")
    h.section("commands /swap /swapvideo /char /anime /story")
    for c in ("/swap", "/swapvideo", "/char", "/anime", "/story"):
        await h.say(c)
    h.section("anime style picked");    await h.press("anime:ghibli"); h.state()
    h.section("anime unknown style");   await h.press("anime:nope")


async def access(h: Harness, env: Env) -> None:
    bot = h.bot
    path = env.work / "access_test.json"
    path.unlink(missing_ok=True)
    import access as access_mod
    bot.ACCESS = access_mod.Access(path)
    await bot.post_init(h.ctx().application)
    code = bot.ACCESS.claim_code
    h.section(f"startup with no owner: claim code is 6 digits = {code.isdigit() and len(code) == 6}")
    h.section("stranger before owner set");     h.t.note(await h.say("/start", STRANGER))
    h.section("stranger presses a button");     h.t.note(await h.press("go:photo", user=STRANGER))
    for _ in range(4):
        await h.say("/claim 000000", STRANGER)
    h.section("5th wrong code -> new code");    await h.say("/claim 000001", STRANGER)
    h.t.note(f"  code changed: {bot.ACCESS.claim_code != code}")
    h.section("old code no longer works");      h.t.note(await h.say(f"/claim {code}"))
    h.section("owner claims with new code");    h.t.note(await h.say(f"/claim {bot.ACCESS.claim_code}"))
    h.t.note(f"  access.json: {json.loads(path.read_text())}")
    h.section("owner /claim again");            await h.say("/claim 123")
    h.section("stranger claims after owner");   h.t.note(await h.say("/claim 999999", STRANGER))
    h.section("stranger /start -> request");    h.t.note(await h.say("/start", STRANGER))
    h.section("stranger again -> no duplicate"); h.t.note(await h.say("hello", STRANGER))
    h.section("stranger presses approve himself"); h.t.note(await h.press("acc:ok:222", user=STRANGER))
    h.section("owner rejects stranger");        await h.press("acc:no:222")
    h.section("blocked stranger is ignored");   h.t.note(await h.say("/start", STRANGER))
    h.section("friend writes");                 await h.say("/start", FRIEND)
    h.section("owner approves friend");         await h.press("acc:ok:333")
    h.section("friend now allowed");            await h.say("/start", FRIEND)
    h.section("friend tries /users");           await h.say("/users", FRIEND)
    h.section("friend presses an access button"); await h.press("acc:rm:111", user=FRIEND)
    h.section("owner /users");                  await h.say("/users")
    h.section("owner unblocks stranger");       await h.press("acc:unblock:222")
    h.section("unblocked stranger asks again"); await h.say("/start", STRANGER)
    h.section("owner removes friend");          await h.press("acc:rm:333")
    h.section("removed friend asks again");     await h.say("/start", FRIEND)
    h.t.note(f"  final access.json: {json.loads(path.read_text())}")
    bot.ACCESS = access_mod.Access(path)
    h.section(f"after restart: owner={bot.ACCESS.owner}, no new code={bot.ACCESS.claim_code is None}")
    await bot.post_init(h.ctx().application)


async def story_plain(h: Harness, env: Env) -> None:
    before = temp_dirs()
    h.section("start");                 await h.press("go:story")
    h.section("plain story");           await h.press("story:type:plain")
    h.section("text before a photo");   await h.say("שורה בלי תמונה")
    h.section("done with no photos");   await h.press("story:done")
    h.section("photo 1 with caption");  await h.photo(env.p[0], "יום ראשון בים")
    h.section("photo 2, line after");   await h.photo(env.p[1]); await h.say("ואז הלכנו הביתה")
    h.section("too long line");         await h.say("א" * 201)
    h.section("photo 3 + undo");        await h.photo(env.wide); await h.press("story:undo")
    h.section("video during story");    await h.video(env.video)
    h.section("done, then back");       await h.press("story:done"); await h.press("story:back")
    h.section("done");                  await h.press("story:done")
    h.section("photo during music step"); await h.photo(env.p[2])
    h.section("music button");          await h.press("story:music")
    h.section("send music -> video");   await h.audio(env.music)
    h.state()
    await _left(h, before)
    h.section("stale story button");    await h.press("story:done")
    h.section("again, no music")
    await h.press("go:story"); await h.press("story:type:plain")
    await h.photo(env.p[2], "רק תמונה אחת"); await h.press("story:done"); await h.press("story:nomusic")
    await _left(h, before)


async def chat_plain(h: Harness, env: Env) -> None:
    before = temp_dirs()
    h.section("start");                 await h.press("go:chat")
    h.section("bad names");             await h.say("רק שם אחד בלי פסיק כאן")
    h.section("photo before names");    await h.photo(env.p[0])
    h.section("names without comma");   await h.say("דני מיכל")
    h.section("no face swap");          await h.press("chat:face:none")
    h.section("break before messages"); await h.press("chat:break")
    h.section("msg 1");                 await h.say("היי מיכל! 😀 מה קורה?")
    h.section("msg 2 (auto other side)"); await h.say("הכל טוב, ואצלך? OK see you")
    h.section("emoji only");            await h.say("😀")
    h.section("too long");              await h.say("ב" * 301)
    h.section("force side 1");          await h.press("chat:side:1"); await h.say("ספר לי הכל")
    h.section("photo with caption");    await h.photo(env.p[1], "הנה אני")
    h.section("new screen");            await h.press("chat:break")
    h.section("photo without caption"); await h.photo(env.wide)
    h.section("video during chat");     await h.video(env.video)
    h.section("add + undo");            await h.say("זה יימחק"); await h.press("chat:undo")
    h.section("done");                  await h.press("chat:done")
    h.section("back");                  await h.press("chat:back")
    h.section("done again");            await h.press("chat:done")
    h.section("photo in music step");   await h.photo(env.p[2])
    h.section("make (no music)");       await h.press("chat:nomusic")
    await _left(h, before)
    h.section("stale chat button");     await h.press("chat:undo")
    h.section("2nd time: last names button"); await h.press("go:chat"); await h.press("chat:lastnames")
    h.section("face side 0, no saved face"); await h.press("chat:face:0")
    h.section("cancel");                await h.press("cancel")


async def chat_limit(h: Harness, env: Env) -> None:
    """מגבלת מסכים: כל תמונה = מסך משלה, אז אחרי 40 תמונות אין מקום."""
    import chatstory
    await h.press("go:chat"); await h.say("א, ב"); await h.press("chat:face:none")
    for i in range(chatstory.MAX_SCREENS // 2):
        await h.photo(env.p[i % 3])
    h.t.keep_last(0, 0)
    h.section(f"after {chatstory.MAX_SCREENS // 2} photos: one more")
    await h.photo(env.p[0])
    h.section("text after the limit");  await h.say("עוד")
    h.section("undo");                  await h.press("chat:undo")


async def translate_checks(h: Harness, env: Env) -> None:
    """תרגום תיאור מעברית (בדמות AI). מודל הדמויות "חסר" - בודקים רק את מה שקורה לפני היצירה."""
    import character
    import translate
    old_root, old_dir = character.ROOT, translate.MODEL_DIR
    character.ROOT = env.work / "no_char_model"
    translate.MODEL_DIR = env.work / "no_translate_model"
    translate.INFO = translate.MODEL_DIR / "info.json"
    try:
        h.section("hebrew, no translation model"); await h.press("go:char"); await h.say("על חוף הים")
        h.state()
        if env.tr is None:
            h.section("(fake translation model needs the onnx library - skipped)")
            return
        translate.MODEL_DIR, translate.INFO = env.tr, env.tr / "info.json"
        real_translate = translate.translate
        try:
            h.section("hebrew -> translated"); await h.say("על חוף הים בשקיעה")
            h.section("english -> no translation"); await h.press("go:char"); await h.say("on a beach")
            h.section("hebrew + english mixed"); await h.press("go:char"); await h.say("אני על חוף הים, sunset")
            translate.translate = lambda text, cancel=None: "naked on a beach"
            h.section("blocked after translation"); await h.press("go:char"); await h.say("משהו אסור")
            h.state()

            def broken(text, cancel=None):
                raise translate.TranslateError("test")
            translate.translate = broken
            h.section("translation failed"); await h.say("על חוף הים")
            h.state()
        finally:
            translate.translate = real_translate
    finally:
        character.ROOT = old_root
        translate.MODEL_DIR, translate.INFO = old_dir, old_dir / "info.json"


async def video_edit(h: Harness, env: Env) -> None:
    """✂️ עריכת סרטון: בחירה מ'טלפון' מדומה (תיקייה), או סרטון קטן בטלגרם."""
    import os
    import subprocess
    before = temp_dirs()
    old_env, old_tz = os.environ.get("BOT_MEDIA_ROOT"), os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    phone = env.work / "phone"
    try:
        os.environ["BOT_MEDIA_ROOT"] = str(env.work / "no_storage")
        h.section("start from the menu");    await h.press("grp:create"); await h.press("go:edit")
        h.section("phone storage not enabled"); await h.press("edit:list")
        h.section("text / photo instead of a video"); await h.say("hi"); await h.photo(env.p[0])

        # 'הטלפון': סרטון עם סאונד במצלמה, סרטון בהורדות, וסרטון שהבוט עצמו יצר (לא מוצג)
        for sub, name, sec, audio, mtime in (("DCIM/Camera", "cam.mp4", 10, True, 1_700_000_200),
                                             ("Download", "dl.mp4", 4, False, 1_700_000_100),
                                             ("Movies/mybot", "edit_old.mp4", 2, False, 1_700_000_300)):
            (phone / sub).mkdir(parents=True, exist_ok=True)
            out = phone / sub / name
            cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=10:duration={sec}"]
            if audio:
                cmd += ["-f", "lavfi", "-i", f"sine=duration={sec}", "-c:a", "aac", "-shortest"]
            subprocess.run(cmd + ["-pix_fmt", "yuv420p", str(out)], check=True)
            os.utime(out, (mtime, mtime))
        os.environ["BOT_MEDIA_ROOT"] = str(phone)
        h.section("list the phone's videos (newest first, not the bot's own)"); await h.press("edit:list", "photo")
        h.section("pick a number that isn't there"); await h.press("edit:f:7")
        h.section("pick video 1");           await h.press("edit:f:1", "photo")
        h.state()
        h.section("video while segments are expected"); await h.video(env.video)
        h.section("bad segments");           await h.say("abc")
        h.section("end before start");       await h.say("0:05-0:02")
        h.section("starts after the end");   await h.say("0:20-0:30")
        h.section("two segments -> summary"); await h.say("0:01-0:03, 0:06-0:09")
        h.section("change segments");        await h.press("edit:redo")
        h.section("reorder + one per line + end past the video"); await h.say("0:08-0:15\n0-2")
        h.state()
        h.section("create");                 await h.press("edit:go", "photo")
        saved = sorted(p.name.startswith("edit_2") for p in (phone / "Movies" / "mybot").glob("*.mp4"))
        h.state(saved_in_phone=saved)
        h.section("create again (stale)");   await h.press("edit:go")
        await _left(h, before)

        h.section("small video sent in Telegram")
        await h.press("go:edit"); await h.video(env.video); await h.say("0-0.5"); await h.press("edit:go", "photo")
        await _left(h, before)
        h.section("cancel at the summary")
        await h.press("go:edit"); await h.video(env.video); await h.say("0-0.5"); await h.press("cancel")
        h.state()
    finally:
        for key, value in (("BOT_MEDIA_ROOT", old_env), ("TZ", old_tz)):
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        time.tzset()


async def style_3d(h: Harness, env: Env) -> None:
    import aigen
    import style3d
    before = temp_dirs()
    old = aigen.MODEL_DIR
    try:
        aigen.MODEL_DIR = env.work / "no_model"
        h.section("model missing");     await h.press("go:3d"); await h.photo(env.p[0])
        h.state()
        if env.sd is None:
            h.section("(fake model needs the onnx library - skipped)")
            return
        aigen.MODEL_DIR = env.sd
        h.section("start");             await h.press("go:3d")
        h.section("video instead of a photo"); await h.video(env.video)
        h.section("photo -> result");   await h.photo(env.wide)
        h.state(strength=h.ctx().chat_data["last_3d"]["strength"])
        h.section("more 3D");           await h.press("3d:more", "photo")
        h.section("more 3D");           await h.press("3d:more", "photo")
        h.section("more 3D (max)");     await h.press("3d:more", "photo")
        h.section("less x5 -> min (only the last result is kept here)")
        n = len(h.t.lines)
        for _ in range(5):
            await h.press("3d:less", "photo")
        h.t.keep_last(n, 2)
        h.section("stop while drawing")
        orig = style3d.subprocess.Popen
        style3d.subprocess.Popen = lambda cmd, **k: orig([cmd[0], "-c", "import time; time.sleep(30)"], **k)
        try:
            task = asyncio.create_task(h.press("3d:more", "photo"))
            await asyncio.sleep(1.5)
            t = time.monotonic()
            await h.press("stop")
            await task
            h.t.note(f"  stopped quickly: {time.monotonic() - t < 5}")
        finally:
            style3d.subprocess.Popen = orig
        await _left(h, before)
        h.section("no last photo");     h.ctx().chat_data.pop("last_3d"); await h.press("3d:less", "photo")
        h.state()
    finally:
        aigen.MODEL_DIR = old


async def char_flow(h: Harness, env: Env) -> None:
    import character
    import flow_create
    before = temp_dirs()
    old_root, old_up, old_loader = character.ROOT, character.UPSCALER, flow_create._load_swapper

    def no_face_models():
        raise FileNotFoundError("inswapper")
    flow_create._load_swapper = no_face_models  # בלי מודלי פנים: בלי חידוד, וזה עדיין עובד
    character.UPSCALER = "no_upscaler.onnx"     # כאן: בלי הגדלה (נבדק עם המודל האמיתי ב-char_local)
    try:
        h.section("framing: full body unless asked for close-up")
        for text in ("a woman throwing trash into garbage bins", "woman portrait in a cafe", "Close-up of an old man",
                     "a woman, up close"):
            h.t.note(f"  {text} -> {'close-up' if 'portrait photograph' in character.prompt_for(text) else 'full body'}")
        character.ROOT = env.work / "no_char_model"
        h.section("start");                 await h.press("go:char")
        h.section("photo instead of text"); await h.photo(env.p[0])
        h.section("too long");              await h.say("a" * 301)
        h.section("blocked");               await h.say("naked woman")
        h.state()
        h.section("model missing");         await h.say("a young woman in a cafe")
        h.state()
        h.section("/char");                 await h.say("/char")
        h.section("again with nothing saved"); h.ctx().chat_data.pop("last_char", None); await h.press("char:again")
        h.section("cancel");                await h.press("cancel")
        if env.sd is None:
            h.section("(fake model needs the onnx library - skipped)")
            return
        character.ROOT = env.sd
        h.section("from the create menu");  await h.press("grp:create"); await h.press("go:char")
        h.section("description -> result"); await h.say("a young woman in a cafe")
        h.state(last=h.ctx().chat_data["last_char"])
        h.section("one more (new seed)");   await h.press("char:again", "photo")
        h.state(last=h.ctx().chat_data["last_char"])
        h.section("stop while generating")
        orig = character.subprocess.Popen
        character.subprocess.Popen = lambda cmd, **k: orig([cmd[0], "-c", "import time; time.sleep(30)"], **k)
        try:
            task = asyncio.create_task(h.press("char:again", "photo"))
            await asyncio.sleep(1.5)
            t = time.monotonic()
            await h.press("stop")
            await task
            h.t.note(f"  stopped quickly: {time.monotonic() - t < 5}")
        finally:
            character.subprocess.Popen = orig
        if env.tr is not None:
            import translate
            old_dir = translate.MODEL_DIR
            translate.MODEL_DIR, translate.INFO = env.tr, env.tr / "info.json"
            try:
                h.section("hebrew description -> translated"); await h.press("go:char"); await h.say("אישה בבית קפה")
                h.state(last=h.ctx().chat_data["last_char"])
                h.section("hebrew 'up close' -> close-up even if the translation drops it")
                await h.press("go:char"); await h.say("אישה מקרוב")
                h.state(last=h.ctx().chat_data["last_char"])
            finally:
                translate.MODEL_DIR, translate.INFO = old_dir, old_dir / "info.json"
        await _left(h, before)
    finally:
        character.ROOT, character.UPSCALER, flow_create._load_swapper = old_root, old_up, old_loader


async def char_local(h: Harness, env: Env) -> None:
    """עם המודלים האמיתיים: הגדלה פי 2 (Real-ESRGAN) + חידוד פנים (GPEN)."""
    import character
    if env.sd is None:
        h.section("(fake model needs the onnx library - skipped)")
        return
    old = character.ROOT
    character.ROOT = env.sd
    try:
        h.section("description -> upscaled result"); await h.press("go:char"); await h.say("a young woman in a cafe")
    finally:
        character.ROOT = old


async def startup(h: Harness, env: Env) -> None:
    import tempfile
    stale = Path(tempfile.mkdtemp(prefix="swapvideo_"))
    (stale / "x").write_text("x")
    await h.bot.post_init(h.ctx().application)
    h.section(f"startup removes leftover temp dirs: {not stale.exists()}")
    h.section("shutdown stops running work")
    import threading
    ev = threading.Event()
    h.bot._active_cancels.add(ev)
    await h.bot.post_stop(None)
    h.bot._active_cancels.discard(ev)
    h.t.note(f"  stop signal sent: {ev.is_set()}")


# ---------------- LOCAL (מודלים + תמונות שלך) ----------------

async def photo_swap(h: Harness, env: Env) -> None:
    h.section("1st time");              await h.press("go:photo")
    h.section("selfie");                await h.photo(env.photo("source.jpg"))
    h.section("target -> result");      await h.photo(env.photo("target.jpg"))
    h.section("2nd time shows the saved face"); await h.press("go:photo", "photo")
    h.section("use it");                await h.press("src:last", "photo")
    h.section("video instead of target"); await h.video(env.photo("video.mp4"))
    h.section("target -> result");      await h.photo(env.photo("target.jpg"))
    h.section("no face in target");     await h.press("go:photo"); await h.press("src:last", "photo")
    await h.photo(env.p[0])
    h.section("group photo -> pick");   await h.press("go:photo"); await h.press("src:last", "photo")
    await h.photo(env.photo("group.jpg"))
    h.section("photo while picking");   await h.photo(env.photo("target.jpg"))
    h.section("pick 2");                await h.press("pick:2", "photo")
    h.section("stale pick");            await h.press("pick:1", "photo")
    h.section("group -> all");          await h.press("go:photo"); await h.press("src:last", "photo")
    await h.photo(env.photo("group.jpg")); await h.press("pick:all", "photo")
    h.section("enhance off + color 0")
    await h.press("set:enhance:off"); await h.press("set:color:0")
    await h.press("go:photo"); await h.press("src:last", "photo"); await h.photo(env.photo("target.jpg"))
    h.section("enhance restore")
    await h.press("set:enhance:restore"); await h.press("go:photo"); await h.press("src:last", "photo")
    await h.photo(env.photo("target.jpg"))


async def two_faces(h: Harness, env: Env) -> None:
    """👫 2 פרצופים שונים בתמונה אחת."""
    h.section("start from the menu");   await h.press("grp:swap"); await h.press("go:two")
    h.section("text instead of a photo"); await h.say("hi")
    h.section("video instead of a photo"); await h.video(env.photo("video.mp4"))
    h.section("face 1 without a face"); await h.photo(env.p[0])
    h.section("face 1");                await h.photo(env.photo("source.jpg"))
    h.section("face 2");                await h.photo(env.photo("target.jpg"))
    h.section("target with one person"); await h.photo(env.photo("target.jpg"))
    h.section("group target -> who gets face 1?"); await h.photo(env.photo("group.jpg"))
    h.state()
    h.section("photo while picking");   await h.photo(env.photo("target.jpg"))
    h.section("text while picking");    await h.say("hi")
    h.section("face 1 -> person 2");    await h.press("two:2", "photo")
    h.section("same person again (not offered)"); await h.press("two:2")
    h.section("face 2 -> person 4 -> result"); await h.press("two:4")
    h.section("stale pick");            await h.press("two:1")
    h.section("again via /swap2, two people -> 2nd is automatic")
    await h.say("/swap2"); await h.photo(env.photo("source.jpg")); await h.photo(env.photo("target.jpg"))
    await h.photo(_pair_photo(env)); await h.press("two:2", "photo")
    h.section("cancel while picking")
    await h.press("go:two"); await h.photo(env.photo("source.jpg")); await h.photo(env.photo("target.jpg"))
    await h.photo(env.photo("group.jpg")); await h.press("cancel", "photo")
    h.state()


def _pair_photo(env: Env) -> Path:
    """תמונה עם בדיוק 2 אנשים (תמונת היעד פעמיים, זו ליד זו)."""
    from PIL import Image
    out = env.work / "pair.jpg"
    if not out.exists():
        img = Image.open(env.photo("target.jpg")).convert("RGB")
        img.thumbnail((480, 480))
        pair = Image.new("RGB", (img.width * 2, img.height))
        pair.paste(img, (0, 0)); pair.paste(img.transpose(Image.FLIP_LEFT_RIGHT), (img.width, 0))
        pair.save(out, quality=92)
    return out


async def video_swap(h: Harness, env: Env) -> None:
    before = temp_dirs()
    vid = env.photo("video.mp4")
    h.section("start + selfie -> length question"); await h.press("go:video"); await h.photo(env.photo("source.jpg"))
    h.state()
    h.section("video before choosing a length"); await h.video(vid)
    h.section("photo before choosing a length"); await h.photo(env.photo("target.jpg"))
    h.section("text before choosing a length"); await h.say("hi")
    h.section("choose 30 seconds");     await h.press("vlen:30")
    h.state(seconds=h.ctx().user_data.get("seconds"))
    h.section("length button again (stale)"); await h.press("vlen:60")
    h.section("photo instead of video"); await h.photo(env.photo("target.jpg"))
    h.section("video -> preview");      await h.video(vid)
    h.section("continue -> full video"); await h.press("vjob:go", "photo")
    await _left(h, before)
    h.section("continue again (stale)"); await h.press("vjob:go", "photo")
    h.section("preview -> cancel")
    await h.press("go:video"); await h.press("src:last", "photo"); await h.press("vlen:15"); await h.video(vid)
    await h.press("vjob:no", "photo")
    await _left(h, before)
    h.section("start something else while a preview waits")
    await h.press("go:video"); await h.press("src:last", "photo"); await h.press("vlen:15"); await h.video(vid)
    await h.press("go:photo")
    await _left(h, before)
    h.section("stop while the preview is prepared")
    await h.press("go:video"); await h.press("src:last", "photo"); await h.press("vlen:15")
    task = asyncio.create_task(h.video(vid))
    await asyncio.sleep(1.0)
    await h.press("stop")
    await task
    await _left(h, before)
    h.section("/cancel during the full video")
    await h.press("go:video"); await h.press("src:last", "photo"); await h.press("vlen:15"); await h.video(vid)
    task = asyncio.create_task(h.press("vjob:go", "photo"))
    await asyncio.sleep(3)
    await h.say("/cancel")
    await task
    await _left(h, before)
    noface = env.photos / "noface.mp4"
    if noface.exists():
        h.section("video with no face")
        await h.press("go:video"); await h.press("src:last", "photo"); await h.press("vlen:15"); await h.video(noface)
        await _left(h, before)
    group = env.photos / "group.mp4"
    if group.exists():
        h.section("group video -> pick 1 -> preview")
        await h.press("go:video"); await h.press("src:last", "photo"); await h.press("vlen:15"); await h.video(group)
        h.section("done before marking anyone"); await h.press("vpick:done", "photo")
        h.section("mark 1, mark 2, unmark 2"); await h.press("vpick:1"); await h.press("vpick:2"); await h.press("vpick:2")
        h.section("done -> preview");   await h.press("vpick:done", "photo")
        h.section("stale pick");        await h.press("vpick:2", "photo")
        await h.press("vjob:no", "photo")
        await _left(h, before)
        # אדם אחד בהתחלה, והקבוצה נכנסת רק באמצע (ואז מתהפכת - כולם מחליפים מקום)
        mixed = _mixed_video(env)
        h.section("people who appear later are found -> pick one who came in later -> full video")
        await h.press("go:video"); await h.press("src:last", "photo"); await h.press("vlen:15"); await h.video(mixed)
        await h.press("vpick:3"); await h.press("vpick:done", "photo"); await h.press("vjob:go", "photo")
        await _left(h, before)
        h.section("same video -> everyone -> preview")
        await h.press("go:video"); await h.press("src:last", "photo"); await h.press("vlen:15"); await h.video(mixed)
        await h.press("vpick:all", "photo")
        await h.press("vjob:no", "photo")
        await _left(h, before)
        h.section("same video -> mark two people (3 and 6) -> preview of both -> full video")
        await h.press("go:video"); await h.press("src:last", "photo"); await h.press("vlen:15"); await h.video(mixed)
        await h.press("vpick:3"); await h.press("vpick:6"); await h.press("vpick:done", "photo")
        await h.press("vjob:go", "photo")
        await _left(h, before)


def _mixed_video(env: Env) -> Path:
    """סרטון בדיקה: שנייה של אדם אחד, ואז הקבוצה, ואז הקבוצה במראה (האנשים מחליפים מקומות)."""
    import subprocess
    out = env.work / "mixed.mp4"
    if not out.exists():
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-loop", "1", "-t", "1", "-i", str(env.photo("target.jpg")),
             "-loop", "1", "-t", "1", "-i", str(env.photo("group.jpg")),
             "-loop", "1", "-t", "1", "-i", str(env.photo("group.jpg")), "-filter_complex",
             "[0]scale=640:442:force_original_aspect_ratio=decrease,pad=640:442:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=5[a];"
             "[1]scale=640:442,setsar=1,fps=5[b];[2]scale=640:442,hflip,setsar=1,fps=5[c];"
             "[a][b][c]concat=n=3:v=1[v]",
             "-map", "[v]", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out)], check=True)
    return out


async def two_faces_video(h: Harness, env: Env) -> None:
    """👫 2 פרצופים שונים בסרטון."""
    before = temp_dirs()
    mixed = _mixed_video(env)
    h.section("start from the menu");   await h.press("grp:swap"); await h.press("go:vtwo")
    h.section("video before the faces"); await h.video(mixed)
    h.section("face 1 without a face"); await h.photo(env.p[0])
    h.section("face 1");                await h.photo(env.photo("source.jpg"))
    h.section("face 2 -> length question"); await h.photo(env.photo("target.jpg"))
    h.section("video before choosing a length"); await h.video(mixed)
    h.section("choose 15 seconds");     await h.press("vlen:15")
    h.section("photo instead of video"); await h.photo(env.photo("target.jpg"))
    h.section("video with one person"); await h.video(env.photo("video.mp4"))
    await _left(h, before)
    h.section("again: video with people who come in later -> who gets face 1?")
    await h.say("/swapvideo2"); await h.photo(env.photo("source.jpg")); await h.photo(env.photo("target.jpg"))
    await h.press("vlen:15"); await h.video(mixed)
    h.section("done before marking");  await h.press("vt2:done")
    h.section("mark everyone for face 1 -> not allowed")
    for i in range(1, 8):
        await h.press(f"vt2:{i}")
    await h.press("vt2:done")
    h.section("unmark all but 3 and 5 -> face 1 done")
    for i in (1, 2, 4, 6, 7):
        await h.press(f"vt2:{i}")
    await h.press("vt2:done")
    h.section("face 1's people are not offered for face 2"); await h.press("vt2:3")
    h.section("face 2 -> person 6 -> preview"); await h.press("vt2:6"); await h.press("vt2:done", "photo")
    h.section("stale pick");            await h.press("vt2:1")
    h.section("continue -> full video"); await h.press("vjob:go", "photo")
    await _left(h, before)
    h.section("people who are never together -> side-by-side preview -> cancel")
    await h.press("go:vtwo"); await h.photo(env.photo("source.jpg")); await h.photo(env.photo("target.jpg"))
    await h.press("vlen:15"); await h.video(mixed)
    await h.press("vt2:1"); await h.press("vt2:done"); await h.press("vt2:2"); await h.press("vt2:done", "photo")
    await h.press("vjob:no", "photo")
    await _left(h, before)
    h.section("cancel at the face 2 question")
    await h.press("go:vtwo"); await h.photo(env.photo("source.jpg")); await h.photo(env.photo("target.jpg"))
    await h.press("vlen:15"); await h.video(mixed)
    await h.press("vt2:1"); await h.press("vt2:done"); await h.press("vjob:no")
    await _left(h, before)


async def cut_swap(h: Harness, env: Env) -> None:
    """✂️🎭 חיתוך + החלפת פנים: פרצוף אחד מסרטון ב'טלפון', ו-2 פרצופים מסרטון בטלגרם."""
    import os
    import subprocess
    before = temp_dirs()
    old_env, old_tz = os.environ.get("BOT_MEDIA_ROOT"), os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    phone = env.work / "phone_cs"
    mixed = _mixed_video(env)
    try:
        cam = phone / "DCIM" / "Camera"
        cam.mkdir(parents=True, exist_ok=True)
        long = cam / "long.mp4"  # 2 דקות, בשביל בדיקת המגבלה
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=5:duration=120",
                        "-pix_fmt", "yuv420p", str(long)], check=True)
        os.utime(long, (1_700_000_100, 1_700_000_100))
        shutil_copy = cam / "people.mp4"
        shutil_copy.write_bytes(mixed.read_bytes())
        os.utime(shutil_copy, (1_700_000_200, 1_700_000_200))
        os.environ["BOT_MEDIA_ROOT"] = str(phone)

        h.section("start from the menu");    await h.press("grp:swap"); await h.press("go:cutswap")
        h.section("text / photo / video before choosing"); await h.say("hi"); await h.photo(env.p[0]); await h.video(mixed)
        h.section("one face");               await h.press("cs:one")
        h.section("stale mode button");      await h.press("cs:two")
        h.section("video before the face");  await h.video(mixed)
        h.section("photo without a face");   await h.photo(env.p[0])
        h.section("face -> pick a video");   await h.photo(env.photo("source.jpg"))
        h.state()
        h.section("list the phone's videos"); await h.press("edit:list", "photo")
        h.section("pick the long video");    await h.press("edit:f:2", "photo")
        h.section("more than a minute together -> not allowed"); await h.say("0-0:40, 1:00-1:30")
        h.section("cancel");                 await h.press("cancel")
        await _left(h, before)

        h.section("again: the video with people -> cut -> pick -> preview -> full video")
        await h.say("/cutswap"); await h.press("cs:one"); await h.photo(env.photo("source.jpg"))
        await h.press("edit:list", "photo"); await h.press("edit:f:1", "photo")
        await h.say("0:01-0:03")
        h.state()
        h.section("confirm -> cut and scan"); await h.press("edit:go")
        h.section("mark 3 -> preview");      await h.press("vpick:3"); await h.press("vpick:done", "photo")
        h.section("continue -> full video"); await h.press("vjob:go", "photo")
        saved = sorted(p.name.split("_")[0] for p in (phone / "Movies" / "mybot").glob("*.mp4"))
        h.state(saved_in_phone=saved)
        await _left(h, before)

        h.section("2 faces, video sent in Telegram, two segments")
        await h.press("go:cutswap"); await h.press("cs:two")
        await h.photo(env.photo("source.jpg")); await h.photo(env.photo("target.jpg"))
        await h.video(mixed); await h.say("0:01-0:02, 0:02-0:03"); await h.press("edit:go")
        await h.press("vt2:1"); await h.press("vt2:done"); await h.press("vt2:2"); await h.press("vt2:done", "photo")
        await h.press("vjob:no", "photo")
        await _left(h, before)

        h.section("2 faces, but the part cut has one person")
        await h.press("go:cutswap"); await h.press("cs:two")
        await h.photo(env.photo("source.jpg")); await h.photo(env.photo("target.jpg"))
        await h.video(mixed); await h.say("0-0:01"); await h.press("edit:go")
        await _left(h, before)
    finally:
        for key, value in (("BOT_MEDIA_ROOT", old_env), ("TZ", old_tz)):
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        time.tzset()


async def body_color(h: Harness, env: Env) -> None:
    """מצב צבע 'כמו הגוף': בתמונה, בתמונה קבוצתית, בסרטון ובסרטון עם פנים שנבחרו."""
    before = temp_dirs()
    h.section("choose 'like the body'"); await h.press("menu:color"); await h.press("set:color:body")
    h.section("photo");                 await h.press("go:photo"); await h.photo(env.photo("source.jpg"))
    await h.photo(env.photo("target.jpg"))
    h.section("group photo -> pick");   await h.press("go:photo"); await h.press("src:last", "photo")
    await h.photo(env.photo("group.jpg")); await h.press("pick:1", "photo")
    h.section("video");                 await h.press("go:video"); await h.press("src:last", "photo"); await h.press("vlen:15")
    await h.video(env.photo("video.mp4")); await h.press("vjob:go", "photo")
    group = env.photos / "group.mp4"
    if group.exists():
        h.section("group video -> pick 1 -> full video")
        await h.press("go:video"); await h.press("src:last", "photo"); await h.press("vlen:15"); await h.video(group)
        await h.press("vpick:1"); await h.press("vpick:done", "photo"); await h.press("vjob:go", "photo")
    await _left(h, before)


async def story_face(h: Harness, env: Env) -> None:
    before = temp_dirs()
    h.section("start face story");      await h.press("go:story"); await h.press("story:type:face")
    h.section("face");                  await h.photo(env.photo("source.jpg"))
    h.section("photo 1 (one face)");    await h.photo(env.photo("target.jpg"), "אני בטיול")
    h.section("photo 2 (no face)");     await h.photo(env.p[0], "נוף")
    h.section("photo 3 (group)");       await h.photo(env.photo("group.jpg"))
    mid = h.ctx().user_data["story"][-1]["mid"]
    h.section("done before picking");   await h.press("story:done")
    h.section("pick 2");                await h.press(f"spick:{mid}:2", "photo")
    h.section("line for photo 3");      await h.say("כולם ביחד")
    h.section("photo 4 (group again) -> recognized"); await h.photo(env.photo("group.jpg"))
    mid4 = h.ctx().user_data["story"][-1]["mid"]
    h.section("redo");                  await h.press(f"spick:{mid4}:redo", "photo")
    h.section("pick all");              await h.press(f"spick:{mid4}:all", "photo")
    h.section("done");                  await h.press("story:done")
    h.section("make");                  await h.press("story:nomusic")
    await _left(h, before)
    h.section("2nd time uses the saved face"); await h.press("go:story"); await h.press("story:type:face")
    await h.press("src:last", "photo"); h.state()


async def chat_face(h: Harness, env: Env) -> None:
    before = temp_dirs()
    await h.press("go:chat"); await h.say("דני, מיכל")
    h.section("face = דני");            await h.press("chat:face:0")
    h.section("face photo");            await h.photo(env.photo("source.jpg"))
    h.section("msg 1");                 await h.say("היי מיכל!")
    h.section("msg 2");                 await h.say("היי דני")
    h.section("photo דני (one face)");  await h.photo(env.photo("target.jpg"), "הנה אני בטיול")
    h.section("photo מיכל (not swapped)"); await h.photo(env.photo("target.jpg"), "וזאת אני")
    h.section("group photo דני");       await h.press("chat:break"); await h.photo(env.photo("group.jpg"))
    mid = h.ctx().user_data["chat_msgs"][-1]["mid"]
    h.section("done before pick");      await h.press("chat:done")
    h.section("pick 2");                await h.press(f"cpick:{mid}:2", "photo")
    h.section("done");                  await h.press("chat:done")
    h.section("music");                 await h.press("chat:music"); await h.audio(env.music)
    await _left(h, before)


async def anime_flow(h: Harness, env: Env) -> None:
    before = temp_dirs()
    h.section("styles");                await h.press("go:anime")
    h.section("pick ghibli");           await h.press("anime:ghibli")
    h.section("photo -> result");       await h.photo(env.photo("source.jpg"))
    h.section("again (same style)");    await h.press("anime:ghibli", "photo")
    h.section("video -> result");       await h.video(env.photo("video.mp4"))
    h.section("anime: no face needed");  await h.press("anime:hayao", "video"); await h.photo(env.p[0])
    await _left(h, before)


BASIC = [menus, access, story_plain, chat_plain, chat_limit, translate_checks, video_edit, style_3d, char_flow, startup]
LOCAL = [photo_swap, two_faces, video_swap, two_faces_video, cut_swap, body_color, story_face, chat_face, char_local, anime_flow]
