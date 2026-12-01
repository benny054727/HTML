"""Experiment: can this phone generate images from text, locally? (not part of the bot yet)

Step 1 - probe (small, downloads NO models, only lists what exists):
    python gen_test.py probe

Output is in English because Termux shows Hebrew reversed.
"""

import json
import sys
import urllib.parse
import urllib.request

API = "https://huggingface.co/api/models"

# Small/fast text-to-image models, distilled for 1-4 steps. We look for ONNX versions.
SEARCHES = ["sd-turbo onnx", "sdxs onnx", "sd turbo onnx", "small stable diffusion onnx", "lcm onnx"]
# The pipeline parts we need, in the usual ONNX export layout
PARTS = ("text_encoder", "unet", "vae_decoder", "tokenizer", "scheduler")


def get_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "gen-test/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def search(query: str) -> list[dict]:
    q = urllib.parse.urlencode({"search": query, "limit": 15, "sort": "downloads", "direction": -1})
    try:
        return get_json(f"{API}?{q}")
    except Exception as e:
        print(f"  ! search '{query}' failed: {e}")
        return []


def files(repo: str) -> list[dict]:
    try:
        info = get_json(f"{API}/{repo}?blobs=true")
    except Exception as e:
        print(f"  ! {repo}: {e}")
        return []
    return info.get("siblings", [])


def probe() -> None:
    print("Searching HuggingFace for small ONNX text-to-image models...\n")
    repos = {}
    for q in SEARCHES:
        for m in search(q):
            repos.setdefault(m["id"], m.get("downloads", 0))
    if not repos:
        print("Nothing found (or no internet). Send a screenshot to Claude.")
        return

    good = []
    for repo, downloads in sorted(repos.items(), key=lambda x: -x[1])[:25]:
        sib = files(repo)
        onnx = [f for f in sib if f["rfilename"].endswith((".onnx", ".onnx_data", ".onnx.data", ".pb"))]
        has = {p: any(f["rfilename"].startswith(p + "/") for f in sib) for p in PARTS}
        if not onnx or not (has["unet"] and has["text_encoder"] and has["vae_decoder"]):
            continue
        total = sum(f.get("size") or 0 for f in onnx)
        good.append((repo, downloads, total, has, onnx))

    if not good:
        print("Found models, but none with the full ONNX layout (text_encoder + unet + vae_decoder).")
        print("Candidates seen:", ", ".join(list(repos)[:15]))
        print("\nSend a screenshot to Claude.")
        return

    print(f"Found {len(good)} usable model(s):\n")
    for i, (repo, downloads, total, has, onnx) in enumerate(good[:8], 1):
        missing = [p for p in ("tokenizer", "scheduler") if not has[p]]
        print(f"[{i}] {repo}")
        print(f"    downloads {downloads:,} | onnx total {total / 1e9:.2f} GB"
              + (f" | missing: {', '.join(missing)}" if missing else ""))
        for f in sorted(onnx, key=lambda f: f["rfilename"])[:8]:
            print(f"      {f['rfilename']:<55} {(f.get('size') or 0) / 1e6:8.0f} MB")
        print()
    print("Send a screenshot of this screen to Claude (you can scroll up).")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "probe":
        probe()
    else:
        print(__doc__)
