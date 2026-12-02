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

Turn YOUR photo into a 3D cartoon, same picture and size (SD-Turbo, ~100MB extra download):
    python gen_test.py 3d selfie.jpg
    python gen_test.py 3d selfie.jpg --strengths 0.4,0.5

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
# Goal: the SAME photo (person, clothes, background, framing, size) - only drawn in 3D style.
#   pass 1: the whole photo (padded to a square, no crop) at 512 -> consistent 3D style
#   pass 2: back to the photo's size, fine details from the original added back, then refined
#           in overlapping 512x512 tiles with a low strength -> sharp, full resolution
#   colours: the original's colours (eyes, hair, clothes, sky) are put back at the end

STYLE_3D_PROMPT = ("3d animated movie still, stylized 3d cartoon render, smooth shading, soft global illumination, "
                   "vibrant colors, highly detailed, fully clothed")
STRENGTHS_3D = (0.35, 0.45, 0.55)
TILE, OVERLAP = 512, 128
MAX_SIDE_3D = 1280       # result size: like the photo, up to this on the long side
REFINE_STRENGTH = 0.3    # pass 2: adds detail without changing the picture
DETAIL = 0.4             # how much of the original's fine detail goes into pass 2
COLOR_KEEP = 0.8         # how much of the original's colours to put back (0 = none, 1 = all)


def _text_embedding(root: Path, prompt: str):
    import numpy as np
    tok_cfg = read_json(root / "tokenizer/tokenizer_config.json")
    pad = tok_cfg.get("pad_token")
    pad = pad.get("content") if isinstance(pad, dict) else pad
    enc = session(find_onnx(root, "text_encoder"))
    inp = enc.get_inputs()[0]
    if pad is None:  # SD2-family (SD-Turbo) pads with "!"
        pad = "!" if enc.get_outputs()[0].shape[-1] == 1024 else "<|endoftext|>"
    ids = np.array([ClipTokenizer()(prompt, 0 if pad == "!" else ClipTokenizer.EOS)], dtype=np_dtype(inp.type))
    cond = enc.run(None, {inp.name: ids})[0]
    del enc
    gc.collect()
    return cond


def _vae_encode(root: Path, images: list) -> list:
    """512x512 float RGB arrays (0..255) -> latents. The encoder is loaded once and freed."""
    import numpy as np
    venc = session(find_onnx(root, "vae_encoder"))
    vin = venc.get_inputs()[0]
    scale = read_json(root / "vae_decoder/config.json").get("scaling_factor", 0.18215)
    out = []
    for im in images:
        x = (im / 127.5 - 1.0).transpose(2, 0, 1)[None]
        lat = venc.run(None, {vin.name: x.astype(np_dtype(vin.type))})[0].astype(np.float64)
        out.append(lat[:, :4] * scale)  # some exports output mean+logvar (8 channels): take the mean
    del venc
    gc.collect()
    return out


def _denoise(root: Path, latents: list, cond, strength: float, steps: int = 2, seed: int = 42) -> list:
    """Adds noise for this strength, then a few Euler steps toward the prompt (SD-Turbo: no guidance)."""
    import numpy as np
    sched = read_json(root / "scheduler/scheduler_config.json")
    ac = alphas_cumprod(sched)
    pred = sched.get("prediction_type", "epsilon")
    unet = session(find_onnx(root, "unet"))
    ins = {i.name: i for i in unet.get_inputs()}
    f_dtype, t_dtype = np_dtype(ins["sample"].type), np_dtype(ins["timestep"].type)
    e = cond.astype(np_dtype(ins["encoder_hidden_states"].type))
    sig = lambda ts: np.sqrt((1 - ac[ts]) / ac[ts])
    times = np.linspace(int(round(999 * strength)), 0, steps + 1)[:-1].round().astype(int)
    out = []
    for n, lat in enumerate(latents):
        rng = np.random.default_rng(seed)
        x = lat + sig(times[0]) * rng.standard_normal(lat.shape)
        for i, ts in enumerate(times):
            sigma = sig(ts)
            model_in = x / np.sqrt(sigma ** 2 + 1)
            ts_arr = np.array([ts] if len(ins["timestep"].shape) else ts, dtype=t_dtype)
            o = unet.run(None, {"sample": model_in.astype(f_dtype), "timestep": ts_arr,
                                "encoder_hidden_states": e})[0].astype(np.float64)
            if pred == "v_prediction":
                a = ac[ts]
                x0 = (np.sqrt(a) * model_in - np.sqrt(1 - a) * o) / np.sqrt(a)
            else:
                x0 = x - sigma * o
            x = x0 + sig(times[i + 1]) * (x - x0) / sigma if i < len(times) - 1 else x0
        out.append(x)
        print(f"    {n + 1}/{len(latents)} done", flush=True)
    del unet
    gc.collect()
    return out


def _vae_decode(root: Path, latents: list) -> list:
    import numpy as np
    vae = session(find_onnx(root, "vae_decoder"))
    vin = vae.get_inputs()[0]
    scale = read_json(root / "vae_decoder/config.json").get("scaling_factor", 0.18215)
    out = []
    for x in latents:
        im = vae.run(None, {vin.name: (x / scale).astype(np_dtype(vin.type))})[0][0].astype(np.float64)
        out.append(((im.transpose(1, 2, 0) + 1) * 127.5).clip(0, 255))
    del vae
    gc.collect()
    return out


def _resize(arr, size):
    """float RGB array -> (w, h)."""
    import numpy as np
    from PIL import Image
    return np.asarray(Image.fromarray(arr.clip(0, 255).astype(np.uint8)).resize(size, Image.LANCZOS), np.float64)


def _tile_starts(length: int) -> list[int]:
    if length <= TILE:
        return [0]
    n = -(-(length - OVERLAP) // (TILE - OVERLAP))  # ceil
    return sorted({int(round(v / 8)) * 8 for v in [i * (length - TILE) / (n - 1) for i in range(n)]})


def _ramp(n: int):
    import numpy as np
    i = np.arange(n)
    return np.clip(np.minimum(i + 1, n - i) / OVERLAP, 1e-3, 1.0)


def _keep_colors(result, orig, amount: float):
    """Puts back the original's colours (soft, so the 3D shading stays): LAB, low frequencies only."""
    import numpy as np
    from scipy import ndimage
    from faceswap import _lab2rgb, _rgb2lab
    sigma = max(1.5, max(orig.shape[:2]) / 400)
    lab_r, lab_o = _rgb2lab(result), _rgb2lab(orig)
    blur = lambda a: ndimage.gaussian_filter(a, (sigma, sigma, 0))
    low_r, low_o = blur(lab_r), blur(lab_o)
    w = np.array([0.3 * amount, amount, amount])  # brightness only a little, colour mostly
    return _lab2rgb(lab_r + w * (low_o - low_r))


def stylize_full(root: Path, photo: Path, out: Path, strength: float, prompt: str = STYLE_3D_PROMPT,
                 steps: int = 2, seed: int = 42) -> None:
    import numpy as np
    from PIL import Image, ImageOps
    from scipy import ndimage

    t_all = time.time()
    img = ImageOps.exif_transpose(Image.open(photo)).convert("RGB")
    sc = min(1.0, MAX_SIDE_3D / max(img.size))
    W, H = max(8, int(img.width * sc) // 8 * 8), max(8, int(img.height * sc) // 8 * 8)
    orig = np.asarray(img.resize((W, H), Image.LANCZOS), np.float64)
    print(f"Photo {W}x{H}, strength {strength}")
    cond = _text_embedding(root, prompt)

    # pass 1: whole photo, padded (not cropped) to a square, at 512
    side = max(W, H)
    top, left = (side - H) // 2, (side - W) // 2
    pads = ((top, side - H - top), (left, side - W - left), (0, 0))
    mode = "reflect" if max(top, left) < min(W, H) else "edge"
    square = _resize(np.pad(orig, pads, mode=mode), (TILE, TILE))
    t = time.time()
    styled = _vae_decode(root, _denoise(root, _vae_encode(root, [square]), cond, strength, steps, seed))[0]
    base = _resize(styled, (side, side))[top:top + H, left:left + W]
    print(f"  pass 1: {time.time() - t:5.1f}s  (peak memory {peak_mb()} MB)")

    # pass 2: back to full size + the original's fine detail, refined tile by tile
    blur_sigma = max(1.0, side / TILE)
    detail = orig - ndimage.gaussian_filter(orig, (blur_sigma, blur_sigma, 0))
    base = (base + DETAIL * detail).clip(0, 255)
    boxes = [(x, y) for y in _tile_starts(H) for x in _tile_starts(W)]
    tiles = []
    for x, y in boxes:
        tile = base[y:y + TILE, x:x + TILE]
        ph, pw = TILE - tile.shape[0], TILE - tile.shape[1]
        if ph or pw:  # photo smaller than a tile: pad (cut off again after)
            tile = np.pad(tile, ((0, ph), (0, pw), (0, 0)), mode="edge")
        tiles.append(tile)
    t = time.time()
    print(f"  pass 2: {len(tiles)} tiles")
    done = _vae_decode(root, _denoise(root, _vae_encode(root, tiles), cond, REFINE_STRENGTH, steps, seed + 1))
    acc, wsum = np.zeros((H, W, 3)), np.zeros((H, W, 1))
    for (x, y), tile in zip(boxes, done):
        h, w = min(TILE, H - y), min(TILE, W - x)
        wt = (_ramp(TILE)[:, None] * _ramp(TILE)[None, :])[:h, :w, None]
        acc[y:y + h, x:x + w] += tile[:h, :w] * wt
        wsum[y:y + h, x:x + w] += wt
    result = acc / wsum
    print(f"  pass 2: {time.time() - t:5.1f}s  (peak memory {peak_mb()} MB)")

    result = _keep_colors(result, orig, COLOR_KEEP)
    Image.fromarray(result.clip(0, 255).astype(np.uint8)).save(out)
    print(f"\nDONE in {time.time() - t_all:.0f}s, peak memory {peak_mb()} MB -> {out}")


def style3d_cmd(args: list[str]) -> None:
    if not args:
        raise SystemExit("Usage: python gen_test.py 3d photo.jpg [--strengths 0.35,0.45,0.55]")
    photo = Path(args[0]).expanduser()
    if not photo.is_file():
        raise SystemExit(f"Photo not found: {photo}")
    strengths = STRENGTHS_3D
    for i, a in enumerate(args[1:], 1):
        if a == "--strengths" and i + 1 < len(args):
            strengths = tuple(float(s) for s in args[i + 1].split(","))
    root = fetch_model(DEFAULT_REPO, ("text_encoder", "unet", "vae_decoder", "vae_encoder"))
    for s in strengths:
        stylize_full(root, photo, HERE / f"gen_3d_{int(s * 100)}.jpg", s)
    print("Saved: " + " ".join(f"gen_3d_{int(s * 100)}.jpg" for s in strengths))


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
        stylize_full(root3d, Path(sys.argv[3]), Path(sys.argv[4]), float(sys.argv[5]))
    elif len(sys.argv) > 5 and sys.argv[1] == "_gen":  # used by the bot (aigen.py): root seed out prompt...
        generate(Path(sys.argv[2]), " ".join(sys.argv[5:]), None, int(sys.argv[3]), Path(sys.argv[4]))
    else:
        print(__doc__)
