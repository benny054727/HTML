"""מוריד את מודלי החלפת הפנים לתיקייה models/ (בערך 2.7GB להורדה).

הרצה:  python download_models.py
"""

import hashlib
import sys
import urllib.request
import zipfile
from pathlib import Path

MODELS_DIR = Path(__file__).parent / "models"

BUFFALO_URL = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"
ASSETS = "https://github.com/facefusion/facefusion-assets/releases/download/models-3.0.0/"
INSWAPPER_URL = ASSETS + "inswapper_128.onnx"
SWAPPER_URL = "https://github.com/facefusion/facefusion-assets/releases/download/models-3.3.0/hyperswap_1a_256.onnx"
GFPGAN_URL = ASSETS + "gfpgan_1.4.onnx"
GPEN_URL = ASSETS + "gpen_bfr_512.onnx"
GPEN1024_URL = ASSETS + "gpen_bfr_1024.onnx"
RESTORE_URL = ASSETS + "restoreformer_plus_plus.onnx"
UPSCALE_URL = ASSETS + "real_esrgan_x2.onnx"  # הגדלה פי 2 (לדמות AI)
ANIME_URLS = {
    "AnimeGANv3_Hayao_36.onnx": "https://github.com/TachibanaYoshino/AnimeGANv3/releases/download/v1.1.0/AnimeGANv3_Hayao_36.onnx",
    "AnimeGANv3_Shinkai_37.onnx": "https://github.com/TachibanaYoshino/AnimeGANv3/releases/download/v1.1.0/AnimeGANv3_Shinkai_37.onnx",
    "AnimeGANv3_large_Ghibli_c1_e299.onnx": "https://github.com/TachibanaYoshino/AnimeGANv3_Portrait_Inference/releases/download/1.0/AnimeGANv3_large_Ghibli_c1_e299.onnx",
}
PARSER_URL = "https://github.com/facefusion/facefusion-assets/releases/download/models-3.1.0/bisenet_resnet_18.onnx"

# שם קובץ -> sha256 (לוודא שההורדה תקינה ושזה בדיוק הקובץ שנבדק)
HASHES = {
    "det_10g.onnx": "5838f7fe053675b1c7a08b633df49e7af5495cee0493c7dcf6697200b85b5b91",
    "w600k_r50.onnx": "4c06341c33c2ca1f86781dab0e829f88ad5b64be9fba56e56bc9ebdefc619e43",
    "inswapper_128.onnx": "a290273ed497312095dac48cdef20feec9d5208298223dd01288ab202b54bea7",
    "hyperswap_1a_256.onnx": "c0e98a8a03a238f461ed3d2570e426b49f46745ee400854a60dceeb70c246add",
    "gfpgan_1.4.onnx": "accc4757b26bdb89b32b4d3500d4f79c9dff97c1dd7c7104bf9dcb95e3311385",
    "gpen_bfr_512.onnx": "d5f066b9068a8b74217f9712e28e875a6144629b108a6f7355acbdb3a2832c54",
    "gpen_bfr_1024.onnx": "bcd31aa52110a2005efc96abbab4546d57e42482648f08715b552423d96b381b",
    "restoreformer_plus_plus.onnx": "164818b70d1745da4108a45c9263b05452236d14ac0ffab2202af0ac4a438195",
    "bisenet_resnet_18.onnx": "2218b6183c26ca5c83303232d682a536c670c13ea9695f716c777d1f244eefe9",
    "real_esrgan_x2.onnx": "5be2d62ab3b0357986efb20a19638334c0e7a2a055ccbc52c77063da0482b3bb",
    "AnimeGANv3_Hayao_36.onnx": "95ba7b219073fd5b12f569bc38056ffd3019cf4caf15b1feb9f73d1286c9f69d",
    "AnimeGANv3_Shinkai_37.onnx": "8dc4d789c44db472447806583c56809e155280225b991bd79f9e2cb20793dcb9",
    "AnimeGANv3_large_Ghibli_c1_e299.onnx": "ad950eabe2a556424b1cacf0f4b7847777ea44033482e673771da878054c1e37",
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ok(name: str) -> bool:
    path = MODELS_DIR / name
    return path.exists() and sha256(path) == HASHES[name]


def download(url: str, dest: Path) -> None:
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url) as r, tmp.open("wb") as f:
        total = int(r.headers.get("Content-Length", 0))
        done = 0
        while chunk := r.read(1 << 20):
            f.write(chunk)
            done += len(chunk)
            if total:
                print(f"\r  {done >> 20}/{total >> 20} MB ({done * 100 // total}%)", end="", flush=True)
    print()
    tmp.rename(dest)


def main() -> None:
    MODELS_DIR.mkdir(exist_ok=True)

    if not (ok("det_10g.onnx") and ok("w600k_r50.onnx")):
        print("⬇️  מוריד מודלים לזיהוי פנים (~290MB)...")
        zip_path = MODELS_DIR / "buffalo_l.zip"
        download(BUFFALO_URL, zip_path)
        with zipfile.ZipFile(zip_path) as z:
            for name in ("det_10g.onnx", "w600k_r50.onnx"):
                (MODELS_DIR / name).write_bytes(z.read(name))
        zip_path.unlink()
    else:
        print("✅ מודלי זיהוי פנים כבר קיימים")

    if not ok("inswapper_128.onnx"):
        print("⬇️  מוריד את מודל ההחלפה הראשון inswapper (~555MB)...")
        download(INSWAPPER_URL, MODELS_DIR / "inswapper_128.onnx")
    else:
        print("✅ מודל inswapper כבר קיים")

    if not ok("hyperswap_1a_256.onnx"):
        print("⬇️  מוריד את מודל החלפת הפנים HyperSwap (~400MB)...")
        download(SWAPPER_URL, MODELS_DIR / "hyperswap_1a_256.onnx")
    else:
        print("✅ מודל החלפת הפנים כבר קיים")

    if not ok("gfpgan_1.4.onnx"):
        print("⬇️  מוריד את מודל שחזור הפנים GFPGAN (~340MB)...")
        download(GFPGAN_URL, MODELS_DIR / "gfpgan_1.4.onnx")
    else:
        print("✅ מודל שחזור הפנים כבר קיים")

    if not ok("gpen_bfr_512.onnx"):
        print("⬇️  מוריד את מודל החידוד GPEN (~285MB)...")
        download(GPEN_URL, MODELS_DIR / "gpen_bfr_512.onnx")
    else:
        print("✅ מודל החידוד GPEN כבר קיים")

    if not ok("gpen_bfr_1024.onnx"):
        print("⬇️  מוריד את מודל החידוד GPEN 1024 - איכות מקסימלית (~285MB)...")
        download(GPEN1024_URL, MODELS_DIR / "gpen_bfr_1024.onnx")
    else:
        print("✅ מודל החידוד GPEN 1024 כבר קיים")

    if not ok("restoreformer_plus_plus.onnx"):
        print("⬇️  מוריד את מודל החידוד RestoreFormer++ (~295MB)...")
        download(RESTORE_URL, MODELS_DIR / "restoreformer_plus_plus.onnx")
    else:
        print("✅ מודל החידוד RestoreFormer++ כבר קיים")

    if not ok("bisenet_resnet_18.onnx"):
        print("⬇️  מוריד את מודל זיהוי המשקפיים (~53MB)...")
        download(PARSER_URL, MODELS_DIR / "bisenet_resnet_18.onnx")
    else:
        print("✅ מודל זיהוי המשקפיים כבר קיים")

    if not ok("real_esrgan_x2.onnx"):
        print("⬇️  מוריד את מודל ההגדלה Real-ESRGAN (~70MB)...")
        download(UPSCALE_URL, MODELS_DIR / "real_esrgan_x2.onnx")
    else:
        print("✅ מודל ההגדלה כבר קיים")

    for name, url in ANIME_URLS.items():
        if not ok(name):
            print(f"⬇️  מוריד את מודל האנימה {name} (~5MB)...")
            download(url, MODELS_DIR / name)
        else:
            print(f"✅ מודל האנימה {name} כבר קיים")

    print("🔎 בודק שהקבצים תקינים...")
    bad = [n for n in HASHES if not ok(n)]
    if bad:
        sys.exit(f"❌ קבצים פגומים: {', '.join(bad)}. מחק אותם והרץ שוב.")
    print("✅ כל המודלים מוכנים!")


if __name__ == "__main__":
    main()
