"""Experiment: can this phone generate images from text, locally? (not part of the bot yet)

Step 1 - probe (small, downloads NO models, only lists what exists):
    python gen_test.py probe

Step 3 - generate a scene and put YOUR face in it (needs the face swap models):
    python gen_test.py face selfie.jpg "on a beach at sunset"

Find anime-style models (lists only, downloads nothing):
    python gen_test.py probe-anime

Turn YOUR photo into real anime style (MeinaMix, ~2.1GB download, a few minutes per image):
    python gen_test.py anime selfie.jpg
    python gen_test.py anime selfie.jpg --strength 0.6 --steps 20

Turn YOUR photo into a 3D cartoon (SD-Turbo, ~100MB extra download, 3 strengths side by side):
    python gen_test.py 3d selfie.jpg
    python gen_test.py 3d selfie.jpg --strengths 0.5,0.6 --steps 3

Step 2 - download one model and generate ONE test image (prompt in English):
    python gen_test.py run
    python gen_test.py run "an astronaut riding a horse on the moon"
    python gen_test.py run "a cat in a hat" --repo TheyCallMeHex/LCM-Dreamshaper-V7-ONNX

The image is saved as gen_test.png. Models go to gen_models/ (delete it to free space).
Output is in English because Termux shows Hebrew reversed.
"""

import gc
import gzip
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).parent
API = "https://huggingface.co/api/models"
HF = "https://huggingface.co"
MODELS = HERE / "gen_models"
DEFAULT_REPO = "jdp8/sd-turbo-onnx"
DEFAULT_PROMPT = "a photo of a man standing on a beach at sunset, palm trees, high quality"

# ---------------------------------------------------------------- probe

SEARCHES = ["sd-turbo onnx", "sdxs onnx", "sd turbo onnx", "small stable diffusion onnx", "lcm onnx"]
# anime-trained models (SD 1.5 family), for real anime style
ANIME_SEARCHES = ["anime onnx", "anything onnx", "counterfeit onnx", "meinamix onnx", "lcm anime onnx",
                  "anything-v5 onnx", "dreamshaper anime onnx", "manga onnx", "waifu onnx", "cartoon onnx"]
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


def probe(searches: list[str] = SEARCHES) -> None:
    print("Searching HuggingFace for ONNX image models...\n")
    repos = {}
    for q in searches:
        for m in search(q):
            repos.setdefault(m["id"], m.get("downloads", 0))
    if not repos:
        print("Nothing found (or no internet). Send a screenshot to Claude.")
        return

    good = []
    for repo, downloads in sorted(repos.items(), key=lambda x: -x[1])[:40]:
        sib = files(repo)
        onnx = [f for f in sib if f["rfilename"].endswith((".onnx", ".onnx_data", ".onnx.data", ".pb"))]
        has = {p: any(f["rfilename"].startswith(p + "/") for f in sib) for p in PARTS + ("vae_encoder",)}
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
    for i, (repo, downloads, total, has, onnx) in enumerate(good[:12], 1):
        missing = [p for p in ("tokenizer", "scheduler", "vae_encoder") if not has[p]]
        print(f"[{i}] {repo}")
        print(f"    downloads {downloads:,} | onnx total {total / 1e9:.2f} GB"
              + (f" | missing: {', '.join(missing)}" if missing else ""))
        for f in sorted(onnx, key=lambda f: f["rfilename"])[:8]:
            print(f"      {f['rfilename']:<55} {(f.get('size') or 0) / 1e6:8.0f} MB")
        print()
    print("Send a screenshot of this screen to Claude (you can scroll up).")


# ---------------------------------------------------------------- download

def download(repo: str, path: str, dest: Path) -> None:
    """Download one file from HuggingFace, resuming a partial download."""
    if dest.exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    url = f"{HF}/{repo}/resolve/main/{urllib.parse.quote(path)}"
    req = urllib.request.Request(url, headers={"User-Agent": "gen-test/1.0"})
    if have:
        req.add_header("Range", f"bytes={have}-")
    with urllib.request.urlopen(req, timeout=60) as r:
        if have and r.status != 206:  # server ignored the resume - start over
            have = 0
        total = have + int(r.headers.get("Content-Length", 0))
        with part.open("ab" if have else "wb") as f:
            done, last = have, 0.0
            while chunk := r.read(1 << 20):
                f.write(chunk)
                done += len(chunk)
                if total and time.time() - last > 1:
                    last = time.time()
                    print(f"\r    {path}: {done >> 20}/{total >> 20} MB ({done * 100 // total}%)", end="", flush=True)
    print(f"\r    {path}: done{' ' * 30}")
    part.rename(dest)


def fetch_model(repo: str, parts=("text_encoder", "unet", "vae_decoder")) -> Path:
    root = MODELS / repo.replace("/", "__")
    sib = [f["rfilename"] for f in files(repo)]
    if not sib:
        raise SystemExit(f"Could not list files of {repo} (no internet?)")
    want = [p for p in sib if p.split("/")[0] in parts
            and p.endswith((".onnx", ".onnx_data", ".onnx.data", ".pb"))]
    want += [p for p in sib if p in ("scheduler/scheduler_config.json", "tokenizer/tokenizer_config.json",
                                      "vae_decoder/config.json", "unet/config.json", "model_index.json")]
    print(f"Downloading {repo} ({len(want)} files) - resumes if interrupted:")
    for p in want:
        download(repo, p, root / p)
    return root


# ---------------------------------------------------------------- CLIP tokenizer
# Same algorithm as OpenAI's CLIP simple_tokenizer (MIT), without the ftfy/regex packages.

@lru_cache()
def _bytes_to_unicode() -> dict:
    bs = list(range(ord("!"), ord("~") + 1)) + list(range(ord("¡"), ord("¬") + 1)) + list(range(ord("®"), ord("ÿ") + 1))
    cs = bs[:]
    n = 0
    for b in range(256):
        if b not in bs:
            bs.append(b)
            cs.append(256 + n)
            n += 1
    return dict(zip(bs, map(chr, cs)))


class ClipTokenizer:
    BOS, EOS = 49406, 49407

    def __init__(self, bpe_path: Path = HERE / "clip_bpe_vocab.txt.gz"):
        merges = gzip.open(bpe_path).read().decode("utf-8").split("\n")[1:49152 - 256 - 2 + 1]
        merges = [tuple(m.split()) for m in merges]
        vocab = list(_bytes_to_unicode().values())
        vocab = vocab + [v + "</w>" for v in vocab] + ["".join(m) for m in merges] + ["<|startoftext|>", "<|endoftext|>"]
        self.encoder = {v: i for i, v in enumerate(vocab)}
        self.ranks = {m: i for i, m in enumerate(merges)}
        self.byte_encoder = _bytes_to_unicode()
        # CLIP's pattern ([\p{L}]+ | [\p{N}] | other) written with the standard re module
        self.pat = re.compile(r"<\|startoftext\|>|<\|endoftext\|>|'s|'t|'re|'ve|'m|'ll|'d|[^\W\d_]+|\d|(?:[^\s\w]|_)+",
                              re.IGNORECASE)
        self.special = {"<|startoftext|>": self.BOS, "<|endoftext|>": self.EOS}
        self.cache: dict = {}

    def _bpe(self, token: str) -> str:
        if token in self.cache:
            return self.cache[token]
        word = tuple(token[:-1]) + (token[-1] + "</w>",)
        while len(word) > 1:
            pairs = {(word[i], word[i + 1]) for i in range(len(word) - 1)}
            best = min(pairs, key=lambda p: self.ranks.get(p, float("inf")))
            if best not in self.ranks:
                break
            first, second = best
            new, i = [], 0
            while i < len(word):
                if i < len(word) - 1 and word[i] == first and word[i + 1] == second:
                    new.append(first + second)
                    i += 2
                else:
                    new.append(word[i])
                    i += 1
            word = tuple(new)
        out = " ".join(word)
        self.cache[token] = out
        return out

    def encode(self, text: str) -> list[int]:
        text = html.unescape(html.unescape(text))
        text = re.sub(r"\s+", " ", text).strip().lower()
        ids = []
        for tok in self.pat.findall(text):
            if tok in self.special:
                ids.append(self.special[tok])
                continue
            tok = "".join(self.byte_encoder[b] for b in tok.encode("utf-8"))
            ids.extend(self.encoder[t] for t in self._bpe(tok).split(" "))
        return ids

    def __call__(self, text: str, pad_id: int, length: int = 77) -> list[int]:
        ids = [self.BOS] + self.encode(text)[: length - 2] + [self.EOS]
        return ids + [pad_id] * (length - len(ids))


# ---------------------------------------------------------------- generation

def peak_mb() -> int:
    try:
        for line in open("/proc/self/status"):
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) // 1024
    except OSError:
        pass
    return 0


def np_dtype(ort_type: str):
    import numpy as np
    return {"tensor(float16)": np.float16, "tensor(float)": np.float32, "tensor(double)": np.float64,
            "tensor(int64)": np.int64, "tensor(int32)": np.int32}[ort_type]


def session(path: Path):
    import onnxruntime as ort
    o = ort.SessionOptions()
    o.log_severity_level = 3
    o.enable_cpu_mem_arena = False  # less memory kept around between steps
    o.enable_mem_pattern = False
    return ort.InferenceSession(str(path), o, providers=["CPUExecutionProvider"])


def find_onnx(root: Path, part: str) -> Path:
    for name in ("model.onnx", "model.ort"):
        if (root / part / name).exists():
            return root / part / name
    found = sorted((root / part).glob("*.onnx"))
    if not found:
        raise SystemExit(f"No ONNX file in {root / part}")
    return found[0]


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def alphas_cumprod(cfg: dict):
    import numpy as np
    n = cfg.get("num_train_timesteps", 1000)
    b0, b1 = cfg.get("beta_start", 0.00085), cfg.get("beta_end", 0.012)
    if cfg.get("beta_schedule", "scaled_linear") == "scaled_linear":
        betas = np.linspace(b0 ** 0.5, b1 ** 0.5, n, dtype=np.float64) ** 2
    else:
        betas = np.linspace(b0, b1, n, dtype=np.float64)
    return np.cumprod(1.0 - betas)


def generate(root: Path, prompt: str, steps: int | None, seed: int, out: Path) -> None:
    import numpy as np

    sched = read_json(root / "scheduler/scheduler_config.json")
    is_lcm = "LCM" in sched.get("_class_name", "") or "lcm" in str(root).lower()
    pred = sched.get("prediction_type", "epsilon")
    ac = alphas_cumprod(sched)
    tok_cfg = read_json(root / "tokenizer/tokenizer_config.json")
    pad = tok_cfg.get("pad_token")
    pad = pad.get("content") if isinstance(pad, dict) else pad
    print(f"\nModel type: {'LCM' if is_lcm else 'Turbo'}, prediction={pred}")
    t_all = time.time()

    # 1. text -> embeddings
    t = time.time()
    tok = ClipTokenizer()
    enc = session(find_onnx(root, "text_encoder"))
    inp = enc.get_inputs()[0]
    if pad is None:  # no tokenizer settings: SD2-family (1024-dim text encoder, e.g. SD-Turbo) pads with "!"
        dim = enc.get_outputs()[0].shape[-1]
        pad = "!" if dim == 1024 else "<|endoftext|>"
    pad_id = 0 if pad == "!" else ClipTokenizer.EOS
    ids = np.array([tok(prompt, pad_id)], dtype=np_dtype(inp.type))
    cond = enc.run(None, {inp.name: ids})[0]
    del enc
    gc.collect()
    print(f"  text encoder: {time.time() - t:5.1f}s  (peak memory {peak_mb()} MB)")

    # 2. denoise
    t = time.time()
    unet = session(find_onnx(root, "unet"))
    ins = {i.name: i for i in unet.get_inputs()}
    print("  unet inputs:", ", ".join(f"{i.name}:{i.type[7:-1]}{i.shape}" for i in ins.values()))
    f_dtype = np_dtype(ins["sample"].type)
    t_dtype = np_dtype(ins["timestep"].type)
    rng = np.random.default_rng(seed)
    latents = rng.standard_normal((1, 4, 64, 64))
    feed_extra = {}
    if "timestep_cond" in ins:  # LCM guidance embedding (guidance 8 -> w = 7)
        dim = ins["timestep_cond"].shape[-1] if isinstance(ins["timestep_cond"].shape[-1], int) else 256
        w = 7.0 * 1000.0
        half = dim // 2
        freq = np.exp(np.arange(half) * -(np.log(10000.0) / (half - 1)))
        emb = np.concatenate([np.sin(w * freq), np.cos(w * freq)])[None]
        feed_extra["timestep_cond"] = emb.astype(np_dtype(ins["timestep_cond"].type))

    def run_unet(x, ts):
        feed = {"sample": x.astype(f_dtype), "timestep": np.array([ts], dtype=t_dtype),
                "encoder_hidden_states": cond.astype(np_dtype(ins["encoder_hidden_states"].type)), **feed_extra}
        if len(ins["timestep"].shape) == 0:
            feed["timestep"] = np.array(ts, dtype=t_dtype)
        return unet.run(None, feed)[0].astype(np.float64)

    def to_x0(x, model_out, a):
        if pred == "v_prediction":
            return np.sqrt(a) * x - np.sqrt(1 - a) * model_out
        return (x - np.sqrt(1 - a) * model_out) / np.sqrt(a)

    if is_lcm:
        n = steps or 4
        origin = np.arange(1, 51) * (1000 // 50) - 1
        times = origin[::-1][:: 50 // n][:n]
        for i, ts in enumerate(times):
            a = ac[ts]
            x0 = to_x0(latents, run_unet(latents, int(ts)), a)
            st = ts * 10.0
            c_skip, c_out = 0.25 / (st ** 2 + 0.25), st / np.sqrt(st ** 2 + 0.25)
            denoised = c_out * x0 + c_skip * latents
            if i < len(times) - 1:
                a_prev = ac[times[i + 1]]
                latents = np.sqrt(a_prev) * denoised + np.sqrt(1 - a_prev) * rng.standard_normal(latents.shape)
            else:
                latents = denoised
            print(f"    step {i + 1}/{len(times)}  ({time.time() - t:.1f}s)")
    else:
        n = steps or 1
        times = np.linspace(999, 0, n + 1)[:-1].round().astype(int)  # "trailing" spacing
        sig = lambda ts: np.sqrt((1 - ac[ts]) / ac[ts])
        sigma = sig(times[0])
        x = latents * np.sqrt(sigma ** 2 + 1)
        for i, ts in enumerate(times):
            sigma = sig(ts)
            model_in = x / np.sqrt(sigma ** 2 + 1)
            x0 = to_x0(model_in, run_unet(model_in, int(ts)), ac[ts])
            if i < len(times) - 1:
                nxt = sig(times[i + 1])
                x = x0 + nxt * (x - x0) / sigma  # Euler step
            else:
                x = x0
            print(f"    step {i + 1}/{len(times)}  ({time.time() - t:.1f}s)")
        latents = x
    del unet
    gc.collect()
    print(f"  unet:         {time.time() - t:5.1f}s  (peak memory {peak_mb()} MB)")

    # 3. latents -> image
    t = time.time()
    vae = session(find_onnx(root, "vae_decoder"))
    scale = read_json(root / "vae_decoder/config.json").get("scaling_factor", 0.18215)
    vin = vae.get_inputs()[0]
    img = vae.run(None, {vin.name: (latents / scale).astype(np_dtype(vin.type))})[0][0].astype(np.float32)
    del vae
    print(f"  vae decoder:  {time.time() - t:5.1f}s  (peak memory {peak_mb()} MB)")

    from PIL import Image
    arr = ((img.transpose(1, 2, 0) + 1) * 127.5).clip(0, 255).astype(np.uint8)
    Image.fromarray(arr).save(out)
    print(f"\nDONE in {time.time() - t_all:.0f}s, peak memory {peak_mb()} MB")
    print(f"Image saved: {out}")


def run(args: list[str]) -> None:
    repo, steps, prompt = DEFAULT_REPO, None, DEFAULT_PROMPT
    rest = []
    i = 0
    while i < len(args):
        if args[i] == "--repo":
            repo, i = args[i + 1], i + 2
        elif args[i] == "--steps":
            steps, i = int(args[i + 1]), i + 2
        else:
            rest.append(args[i])
            i += 1
    if rest:
        prompt = " ".join(rest)
    if any("֐" <= c <= "׿" for c in prompt):
        raise SystemExit("The prompt must be in English for now (the model does not understand Hebrew).")
    root = Path(repo) if Path(repo).is_dir() else fetch_model(repo)
    print(f"Prompt: {prompt}")
    generate(root, prompt, steps, seed=42, out=HERE / "gen_test.png")
    print("\nSend a screenshot of this screen to Claude, and send the image gen_test.png too:")
    print("  termux-share gen_test.png   (or copy it: cp gen_test.png ~/storage/downloads/)")


# ---------------------------------------------------------------- photo -> real anime (img2img)

ANIME_REPO = "softwareweaver/Meinamix-Olive-Onnx"
ANIME_PROMPT = ("anime style portrait, masterpiece, best quality, detailed eyes, clean line art, "
                "vibrant colors, cel shading, fully clothed")
ANIME_NEGATIVE = ("nsfw, nude, naked, cleavage, underwear, lowres, bad anatomy, bad hands, extra fingers, "
                  "worst quality, low quality, blurry, realistic, photo, 3d")


def anime_img2img(root: Path, photo: Path, out: Path, strength: float = 0.55, steps: int = 20,
                  guidance: float = 7.0, seed: int = 42, prompt: str = ANIME_PROMPT,
                  negative: str = ANIME_NEGATIVE) -> None:
    """Redraws the photo in anime style: encode -> add noise -> denoise with the anime model."""
    import numpy as np
    from PIL import Image, ImageOps

    sched = read_json(root / "scheduler/scheduler_config.json")
    ac = alphas_cumprod(sched)
    pred = sched.get("prediction_type", "epsilon")
    t_all = time.time()

    # the photo, 512 on the short side (SD 1.5 size), multiple of 8
    img = ImageOps.exif_transpose(Image.open(photo)).convert("RGB")
    sc = 512 / min(img.size)
    w, h = (round(img.width * sc) // 8 * 8, round(img.height * sc) // 8 * 8)
    w, h = min(w, 768), min(h, 768)
    img = ImageOps.fit(img, (w, h))
    print(f"Photo {w}x{h}, strength {strength}, steps {steps}, guidance {guidance}")

    # 1. prompt + negative prompt -> embeddings
    t = time.time()
    tok = ClipTokenizer()
    enc = session(find_onnx(root, "text_encoder"))
    inp = enc.get_inputs()[0]
    embs = [enc.run(None, {inp.name: np.array([tok(p, ClipTokenizer.EOS)], dtype=np_dtype(inp.type))})[0]
            for p in (negative, prompt)]
    del enc
    gc.collect()
    print(f"  text encoder: {time.time() - t:5.1f}s  (peak memory {peak_mb()} MB)")

    # 2. photo -> latents
    t = time.time()
    venc = session(find_onnx(root, "vae_encoder"))
    vin = venc.get_inputs()[0]
    x = (np.asarray(img, np.float32) / 127.5 - 1.0).transpose(2, 0, 1)[None]
    scale = read_json(root / "vae_decoder/config.json").get("scaling_factor", 0.18215)
    latents0 = venc.run(None, {vin.name: x.astype(np_dtype(vin.type))})[0].astype(np.float64) * scale
    del venc
    gc.collect()
    print(f"  vae encoder:  {time.time() - t:5.1f}s  (peak memory {peak_mb()} MB)")

    # 3. add noise, then denoise in anime style (Euler, classifier-free guidance)
    t = time.time()
    unet = session(find_onnx(root, "unet"))
    ins = {i.name: i for i in unet.get_inputs()}
    print("  unet inputs:", ", ".join(f"{i.name}:{i.type[7:-1]}{i.shape}" for i in ins.values()))
    f_dtype, t_dtype = np_dtype(ins["sample"].type), np_dtype(ins["timestep"].type)
    e_dtype = np_dtype(ins["encoder_hidden_states"].type)
    batch_ok = not isinstance(ins["sample"].shape[0], int) or ins["sample"].shape[0] == 2

    def eps(x_in, ts):
        ts_arr = np.array([ts], dtype=t_dtype) if len(ins["timestep"].shape) else np.array(ts, dtype=t_dtype)
        if batch_ok:  # both prompts in one run
            feed = {"sample": np.concatenate([x_in, x_in]).astype(f_dtype),
                    "timestep": np.concatenate([ts_arr, ts_arr]) if len(ins["timestep"].shape) else ts_arr,
                    "encoder_hidden_states": np.concatenate(embs).astype(e_dtype)}
            out = unet.run(None, feed)[0].astype(np.float64)
            uncond, cond = out[0:1], out[1:2]
        else:
            uncond, cond = (unet.run(None, {"sample": x_in.astype(f_dtype), "timestep": ts_arr,
                                            "encoder_hidden_states": e.astype(e_dtype)})[0].astype(np.float64)
                            for e in embs)
        return uncond + guidance * (cond - uncond)

    times = np.linspace(999, 0, steps + 1)[:-1].round().astype(int)
    start = min(int(steps * (1 - strength)), steps - 1)
    times = times[start:]
    sig = lambda ts: np.sqrt((1 - ac[ts]) / ac[ts])
    rng = np.random.default_rng(seed)
    x = latents0 + sig(times[0]) * rng.standard_normal(latents0.shape)
    for i, ts in enumerate(times):
        sigma = sig(ts)
        model_in = x / np.sqrt(sigma ** 2 + 1)
        e = eps(model_in, int(ts))
        if pred == "v_prediction":
            a = ac[ts]
            x0 = np.sqrt(a) * model_in - np.sqrt(1 - a) * e
        else:
            x0 = x - sigma * e
        x = x0 + sig(times[i + 1]) * (x - x0) / sigma if i < len(times) - 1 else x0
        print(f"    step {i + 1}/{len(times)}  ({time.time() - t:.0f}s)", flush=True)
    del unet
    gc.collect()
    print(f"  unet:         {time.time() - t:5.1f}s  (peak memory {peak_mb()} MB)")

    # 4. latents -> image
    t = time.time()
    vae = session(find_onnx(root, "vae_decoder"))
    vin = vae.get_inputs()[0]
    im = vae.run(None, {vin.name: (x / scale).astype(np_dtype(vin.type))})[0][0].astype(np.float32)
    del vae
    print(f"  vae decoder:  {time.time() - t:5.1f}s  (peak memory {peak_mb()} MB)")
    Image.fromarray(((im.transpose(1, 2, 0) + 1) * 127.5).clip(0, 255).astype(np.uint8)).save(out)
    print(f"\nDONE in {time.time() - t_all:.0f}s, peak memory {peak_mb()} MB")


def anime_cmd(args: list[str]) -> None:
    if not args:
        raise SystemExit("Usage: python gen_test.py anime selfie.jpg [--strength 0.55] [--steps 20]")
    photo = Path(args[0]).expanduser()
    if not photo.is_file():
        raise SystemExit(f"Photo not found: {photo}")
    opts = {"--strength": 0.55, "--steps": 20.0, "--guidance": 7.0}
    for i, a in enumerate(args[1:], 1):
        if a in opts and i + 1 < len(args):
            opts[a] = float(args[i + 1])
    root = fetch_model(ANIME_REPO, ("text_encoder", "unet", "vae_decoder", "vae_encoder"))
    try:
        anime_img2img(root, photo, HERE / "gen_anime.png", opts["--strength"], int(opts["--steps"]), opts["--guidance"])
    except Exception as e:
        if "NOT_IMPLEMENTED" in str(e) or "Could not find an implementation" in str(e):
            raise SystemExit(f"This model uses operations the phone CPU cannot run:\n{str(e)[:300]}\n"
                             "Send a screenshot to Claude.")
        raise
    print("Saved: gen_anime.png  ->  cp gen_anime.png ~/storage/downloads/")


# ---------------------------------------------------------------- photo -> 3D cartoon (SD-Turbo img2img)

STYLE_3D_PROMPT = ("3d animated movie character, cute 3d cartoon style, smooth stylized skin, big expressive eyes, "
                   "soft studio lighting, vibrant colors, highly detailed 3d render, fully clothed")
STRENGTHS_3D = (0.4, 0.55, 0.7)


def turbo_img2img(root: Path, photo: Path, strengths, prompt: str = STYLE_3D_PROMPT, steps: int = 2,
                  seed: int = 42, size: int = 512) -> list:
    """Redraws the photo with SD-Turbo in a style: encode -> add noise -> few denoise steps.

    strength 0..1 = how much is redrawn (low: close to the photo, high: more style, less likeness).
    Returns one PIL image per strength. Each model is loaded once and freed before the next.
    """
    import numpy as np
    from PIL import Image, ImageOps

    sched = read_json(root / "scheduler/scheduler_config.json")
    ac = alphas_cumprod(sched)
    pred = sched.get("prediction_type", "epsilon")
    t_all = time.time()

    # the photo, square 512 (SD-Turbo's size). Crop keeps the upper part, where the face usually is
    img = ImageOps.fit(ImageOps.exif_transpose(Image.open(photo)).convert("RGB"), (size, size),
                       Image.LANCZOS, centering=(0.5, 0.35))
    print(f"Photo {size}x{size}, strengths {list(strengths)}, {steps} steps each")

    # 1. prompt -> embeddings (SD-Turbo needs no negative prompt / guidance)
    t = time.time()
    tok_cfg = read_json(root / "tokenizer/tokenizer_config.json")
    pad = tok_cfg.get("pad_token")
    pad = pad.get("content") if isinstance(pad, dict) else pad
    enc = session(find_onnx(root, "text_encoder"))
    inp = enc.get_inputs()[0]
    if pad is None:
        pad = "!" if enc.get_outputs()[0].shape[-1] == 1024 else "<|endoftext|>"
    ids = np.array([ClipTokenizer()(prompt, 0 if pad == "!" else ClipTokenizer.EOS)], dtype=np_dtype(inp.type))
    cond = enc.run(None, {inp.name: ids})[0]
    del enc
    gc.collect()
    print(f"  text encoder: {time.time() - t:5.1f}s  (peak memory {peak_mb()} MB)")

    # 2. photo -> latents
    t = time.time()
    venc = session(find_onnx(root, "vae_encoder"))
    vin = venc.get_inputs()[0]
    x = (np.asarray(img, np.float32) / 127.5 - 1.0).transpose(2, 0, 1)[None]
    scale = read_json(root / "vae_decoder/config.json").get("scaling_factor", 0.18215)
    latents0 = venc.run(None, {vin.name: x.astype(np_dtype(vin.type))})[0].astype(np.float64)
    latents0 = latents0[:, :4] * scale  # some exports output mean+logvar (8 channels): take the mean
    del venc
    gc.collect()
    print(f"  vae encoder:  {time.time() - t:5.1f}s  (peak memory {peak_mb()} MB)")

    # 3. for each strength: add noise, then a few Euler steps
    t = time.time()
    unet = session(find_onnx(root, "unet"))
    ins = {i.name: i for i in unet.get_inputs()}
    f_dtype, t_dtype = np_dtype(ins["sample"].type), np_dtype(ins["timestep"].type)
    e = cond.astype(np_dtype(ins["encoder_hidden_states"].type))
    sig = lambda ts: np.sqrt((1 - ac[ts]) / ac[ts])
    finals = []
    for strength in strengths:
        start = int(round(999 * strength))
        times = np.linspace(start, 0, steps + 1)[:-1].round().astype(int)
        rng = np.random.default_rng(seed)
        x = latents0 + sig(times[0]) * rng.standard_normal(latents0.shape)
        for i, ts in enumerate(times):
            sigma = sig(ts)
            model_in = x / np.sqrt(sigma ** 2 + 1)
            ts_arr = np.array([ts] if len(ins["timestep"].shape) else ts, dtype=t_dtype)
            out = unet.run(None, {"sample": model_in.astype(f_dtype), "timestep": ts_arr,
                                  "encoder_hidden_states": e})[0].astype(np.float64)
            if pred == "v_prediction":
                a = ac[ts]
                x0 = (np.sqrt(a) * model_in - np.sqrt(1 - a) * out) / np.sqrt(a)
            else:
                x0 = x - sigma * out
            x = x0 + sig(times[i + 1]) * (x - x0) / sigma if i < len(times) - 1 else x0
        finals.append(x)
        print(f"    strength {strength}: done ({time.time() - t:.0f}s)", flush=True)
    del unet
    gc.collect()
    print(f"  unet:         {time.time() - t:5.1f}s  (peak memory {peak_mb()} MB)")

    # 4. latents -> images
    t = time.time()
    vae = session(find_onnx(root, "vae_decoder"))
    vin = vae.get_inputs()[0]
    images = []
    for x in finals:
        im = vae.run(None, {vin.name: (x / scale).astype(np_dtype(vin.type))})[0][0].astype(np.float32)
        images.append(Image.fromarray(((im.transpose(1, 2, 0) + 1) * 127.5).clip(0, 255).astype(np.uint8)))
    del vae
    print(f"  vae decoder:  {time.time() - t:5.1f}s  (peak memory {peak_mb()} MB)")
    print(f"\nDONE in {time.time() - t_all:.0f}s, peak memory {peak_mb()} MB")
    return [img] + images


def style3d_cmd(args: list[str]) -> None:
    if not args:
        raise SystemExit("Usage: python gen_test.py 3d selfie.jpg [--strengths 0.4,0.55,0.7] [--steps 2]")
    photo = Path(args[0]).expanduser()
    if not photo.is_file():
        raise SystemExit(f"Photo not found: {photo}")
    strengths, steps = STRENGTHS_3D, 2
    for i, a in enumerate(args[1:], 1):
        if a == "--strengths" and i + 1 < len(args):
            strengths = tuple(float(s) for s in args[i + 1].split(","))
        elif a == "--steps" and i + 1 < len(args):
            steps = int(args[i + 1])
    root = fetch_model(DEFAULT_REPO, ("text_encoder", "unet", "vae_decoder", "vae_encoder"))
    images = turbo_img2img(root, photo, strengths, steps=steps)

    # one comparison sheet: original | each strength
    from PIL import Image, ImageDraw
    sheet = Image.new("RGB", (512 * len(images), 552), "white")
    d = ImageDraw.Draw(sheet)
    for i, (im, label) in enumerate(zip(images, ["original"] + [f"strength {s}" for s in strengths])):
        sheet.paste(im, (i * 512, 40))
        d.text((i * 512 + 10, 12), label, fill="black")
    sheet.save(HERE / "gen_3d.jpg", quality=92)
    print("Saved: gen_3d.jpg  ->  cp gen_3d.jpg ~/storage/downloads/")


# ---------------------------------------------------------------- scene + your face

FACE_PROMPT = ("close-up portrait photo of a person, {scene}, face clearly visible, looking at the camera, "
               "detailed face, sharp focus, high quality")
FACE_TRIES = 3


def _generate_child(root: str, prompt: str, seed: int, out: str) -> None:
    """Runs in a separate process, so all its memory goes back to the phone when it ends."""
    generate(Path(root), prompt, None, seed, Path(out))


def ai_label(img):
    """Small 'AI generated' mark in the corner."""
    from PIL import ImageDraw
    img = img.convert("RGB")
    d = ImageDraw.Draw(img)
    text = "AI generated"
    x0, y0, x1, y1 = d.textbbox((0, 0), text)
    w, h = x1 - x0, y1 - y0
    X, Y = img.width - w - 10, img.height - h - 10
    d.rectangle([X - 4, Y - 3, X + w + 4, Y + h + 4], fill=(0, 0, 0))
    d.text((X - x0, Y - y0), text, fill=(255, 255, 255))
    return img


def face(args: list[str]) -> None:
    import multiprocessing as mp
    import numpy as np
    from PIL import Image

    if len(args) < 2:
        raise SystemExit('Usage: python gen_test.py face selfie.jpg "on a beach at sunset"')
    selfie, scene = Path(args[0]).expanduser(), " ".join(args[1:])
    if not selfie.is_file():
        raise SystemExit(f"Selfie not found: {selfie}")
    if any("\u0590" <= c <= "\u05ff" for c in scene):
        raise SystemExit("The description must be in English for now (the model does not understand Hebrew).")
    root = fetch_model(DEFAULT_REPO)
    prompt = FACE_PROMPT.format(scene=scene)
    print(f"Prompt: {prompt}")
    t_all = time.time()

    import faceswap as fs  # the bot's face swap (models/ folder)
    scene_path = HERE / "gen_scene.png"
    ctx = mp.get_context("spawn")
    faces, img = None, None
    for attempt in range(1, FACE_TRIES + 1):
        t = time.time()
        p = ctx.Process(target=_generate_child, args=(str(root), prompt, 1000 + attempt, str(scene_path)))
        p.start()
        p.join()
        if p.exitcode != 0:
            raise SystemExit(f"Generation failed (exit code {p.exitcode}) - maybe out of memory.")
        img = Image.open(scene_path).convert("RGB")
        if fs_swapper is None:
            _load_swapper()
        faces = fs_swapper.detect(np.asarray(img))
        size = int(faces[0][0][2] - faces[0][0][0]) if faces else 0
        print(f"Attempt {attempt}: scene in {time.time() - t:.0f}s, face found: {bool(faces)}"
              + (f" ({size}px wide)" if faces else ""))
        if faces and size >= 48:
            break
    else:
        raise SystemExit("No clear face in the generated scenes. Try a description where the person is closer.")

    t = time.time()
    out, _ = fs_swapper.swap_faces(selfie.read_bytes(), scene_path.read_bytes(), False, "gpen", 0.6, True)
    from io import BytesIO
    result = ai_label(Image.open(BytesIO(out)))
    result.save(HERE / "gen_face.png")
    print(f"Face swap: {time.time() - t:.0f}s (peak memory of this process {peak_mb()} MB)")
    print(f"\nDONE in {time.time() - t_all:.0f}s")
    print("Saved: gen_scene.png (the generated scene) and gen_face.png (with your face)")
    print("Send both to Claude:  cp gen_scene.png gen_face.png ~/storage/downloads/")


fs_swapper = None


def _load_swapper() -> None:
    global fs_swapper
    import faceswap as fs
    fs_swapper = fs.FaceSwapper()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "probe":
        probe()
    elif len(sys.argv) > 1 and sys.argv[1] == "probe-anime":
        probe(ANIME_SEARCHES)
    elif len(sys.argv) > 1 and sys.argv[1] == "run":
        run(sys.argv[2:])
    elif len(sys.argv) > 1 and sys.argv[1] == "face":
        face(sys.argv[2:])
    elif len(sys.argv) > 1 and sys.argv[1] == "anime":
        anime_cmd(sys.argv[2:])
    elif len(sys.argv) > 1 and sys.argv[1] == "3d":
        style3d_cmd(sys.argv[2:])
    elif len(sys.argv) > 5 and sys.argv[1] == "_3d":  # used by the bot (style3d.py): root photo out strength
        root3d = Path(sys.argv[2])
        if not (root3d / "vae_encoder").is_dir():  # first time: download the part that reads photos (~100MB)
            fetch_model(DEFAULT_REPO, ("text_encoder", "unet", "vae_decoder", "vae_encoder"))
        turbo_img2img(root3d, Path(sys.argv[3]), (float(sys.argv[5]),))[1].save(sys.argv[4])
    elif len(sys.argv) > 5 and sys.argv[1] == "_gen":  # used by the bot (aigen.py): root seed out prompt...
        generate(Path(sys.argv[2]), " ".join(sys.argv[5:]), None, int(sys.argv[3]), Path(sys.argv[4]))
    else:
        print(__doc__)
