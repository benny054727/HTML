"""מריץ את כל בדיקות הבוט ומשווה לתמלילים השמורים.

    python tests/run_all.py            # בדיקה: מה השתנה?
    python tests/run_all.py --update   # שמירת התמלילים הנוכחיים כ"נכונים" (רק אחרי שבדקת שהשינוי רצוי!)
    python tests/run_all.py -k chat    # רק תרחישים שהשם שלהם מכיל chat

בדיקות עם החלפת פנים אמיתית (LOCAL) רצות רק כשיש תמונות בדיקה שלך:
    BOT_TEST_PHOTOS=~/testphotos python tests/run_all.py
בתיקייה: source.jpg (סלפי), target.jpg (אדם אחד), group.jpg (כמה אנשים), video.mp4 (סרטון קצר עם פנים)
ואם רוצים גם: noface.mp4, group.mp4. המודלים נלקחים מ-models (או מ-BOT_MODELS).
"""

import argparse
import asyncio
import difflib
import logging
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import harness  # noqa: E402  (מוסיף את תיקיית הבוט ל-path)
import scenarios  # noqa: E402

GOLDEN, GOLDEN_LOCAL = HERE / "golden", HERE / "golden_local"


def _use_models(models: Path) -> None:
    """מפנה את טעינת המודלים לתיקייה אחרת (בלי לגעת בקוד הבוט)."""
    import anime
    import faceswap
    faceswap.FaceSwapper.__init__.__defaults__ = (models,)
    anime.Anime.__init__.__defaults__ = (models,)


def _check(name: str, lines: list[str], golden: Path, update: bool) -> bool:
    path = golden / f"{name}.txt"
    text = "\n".join(lines) + "\n"
    if update or not path.exists():
        golden.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(f"  📝 {name}: saved ({len(lines)} lines)")
        return True
    old = path.read_text(encoding="utf-8")
    if old == text:
        print(f"  ✅ {name}")
        return True
    print(f"  ❌ {name}: changed!")
    for line in difflib.unified_diff(old.splitlines(), lines, "expected", "now", lineterm="", n=1):
        print("     " + line)
    return False


async def _run(scenario, env, golden, update, exact) -> bool:
    h = harness.Harness(env.work)
    started = time.monotonic()
    try:
        await scenario(h, env)
    except Exception as e:  # תרחיש שקרס = כישלון, עם הפרטים
        import traceback
        h.t.note(f"CRASH: {type(e).__name__}: {e}")
        traceback.print_exc()
    ok = True
    if golden is GOLDEN:  # תמליל שעולה לגיטהאב: בלי md5
        ok = _check(scenario.__name__, h.t.lines, golden, update)
    if exact:  # אצלך: גם md5 של כל תמונה (אותו מחשב = אותה תמונה בדיוק)
        ok = _check(scenario.__name__, h.t.exact, GOLDEN_LOCAL, update) and ok
    print(f"     ({time.monotonic() - started:.0f}s)")
    return ok


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--update", action="store_true", help="save the current transcripts as the expected ones")
    ap.add_argument("-k", default="", help="only scenarios whose name contains this")
    args = ap.parse_args()
    logging.disable(logging.CRITICAL)

    photos = os.environ.get("BOT_TEST_PHOTOS")
    photos = Path(photos).expanduser() if photos else None
    models = os.environ.get("BOT_MODELS")
    if models:
        _use_models(Path(models).expanduser())

    work = Path(tempfile.mkdtemp(prefix="bottest_"))
    try:
        env = scenarios.Env(work, photos, models)
        todo = [(s, GOLDEN) for s in scenarios.BASIC]
        if photos:
            todo += [(s, GOLDEN_LOCAL) for s in scenarios.LOCAL]
        todo = [(s, g) for s, g in todo if args.k in s.__name__]
        print(f"🧪 {len(todo)} scenarios" + ("" if photos else " (no BOT_TEST_PHOTOS - face-swap scenarios skipped)"))

        async def run_all():
            return [await _run(s, env, g, args.update, photos is not None) for s, g in todo]
        results = asyncio.run(run_all())
    finally:
        shutil.rmtree(work, ignore_errors=True)
    failed = results.count(False)
    print(f"\n{'✅ all passed' if not failed else f'❌ {failed} failed'} ({len(results)} scenarios)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
