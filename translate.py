"""Hebrew -> English translation that runs on the phone (Marian / OPUS-MT model, ONNX). Used by 'AI create'.

Download the model once (~100-300MB) and translate a test sentence:
    python translate.py get

Only check which models exist (downloads nothing):
    python translate.py check

Translate:
    python translate.py "על חוף הים בשקיעה"

No new packages needed: onnxruntime + numpy (already installed for the bot).
Output is in English because Termux shows Hebrew reversed.
"""

import json
import re
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

import imagegen

MODEL_DIR = imagegen.MODELS / "translate_he_en"
INFO = MODEL_DIR / "info.json"
# Repos tried in this order. The first one that has ONNX files is used.
CANDIDATES = ["sivelsguy/opus-mt-tc-big-he-en-onnx",   # the "big" model, quantized (~350MB) - best translation
              "R4kSo1997/opus-mt-he-en-onnx-int8",     # the base model, quantized (~350MB)
              "Linguonnx/opus-mt-tc-big-he-en-onnx"]   # has an int8/ folder
TOKENIZER_REPOS = ["Helsinki-NLP/opus-mt-he-en", "Helsinki-NLP/opus-mt-tc-big-he-en"]
SEARCHES = ["opus-mt-he-en", "opus-mt-tc-big-he-en"]
# smaller / faster first
VARIANTS = ["_quantized", "_int8", "_uint8", "", "_fp16"]
MAX_NEW_TOKENS = 160
TIMEOUT = 180  # seconds, for the bot


class ModelMissing(Exception):
    """The translation model was not downloaded yet."""


class TranslateError(Exception):
    """Translation failed."""


def has_hebrew(text: str) -> bool:
    return any("֐" <= c <= "׿" for c in text)


def model_ready() -> bool:
    return INFO.exists()


# ---------------------------------------------------------------- SentencePiece (unigram), no extra packages

def _varint(buf: bytes, i: int) -> tuple[int, int]:
    n = shift = 0
    while True:
        b = buf[i]
        i += 1
        n |= (b & 0x7F) << shift
        if b < 0x80:
            return n, i
        shift += 7


def _fields(buf: bytes):
    """Minimal protobuf reader: yields (field number, wire type, value)."""
    import struct
    i = 0
    while i < len(buf):
        key, i = _varint(buf, i)
        num, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _varint(buf, i)
        elif wt == 1:
            v, i = buf[i:i + 8], i + 8
        elif wt == 2:
            n, i = _varint(buf, i)
            v, i = buf[i:i + n], i + n
        elif wt == 5:
            v, i = struct.unpack("<f", buf[i:i + 4])[0], i + 4
        else:
            raise ValueError(f"unsupported protobuf wire type {wt}")
        yield num, wt, v


class SentencePiece:
    """Unigram SentencePiece segmentation (same algorithm as the sentencepiece library)."""

    NORMAL, UNKNOWN, CONTROL, USER_DEFINED, UNUSED, BYTE = 1, 2, 3, 4, 5, 6

    def __init__(self, path: Path):
        self.pieces: dict[str, float] = {}
        self.unk = "<unk>"
        scores = []
        for num, _, v in _fields(path.read_bytes()):
            if num != 1:  # 1 = pieces; the rest (trainer/normalizer specs) is not needed
                continue
            piece, score, kind = "", 0.0, self.NORMAL
            for n2, _, v2 in _fields(v):
                if n2 == 1:
                    piece = v2.decode("utf-8")
                elif n2 == 2:
                    score = v2
                elif n2 == 3:
                    kind = v2
            if kind == self.UNKNOWN:
                self.unk = piece
            elif kind in (self.NORMAL, self.USER_DEFINED):
                self.pieces[piece] = 0.0 if kind == self.USER_DEFINED else score
                scores.append(score)
        self.unk_score = min(scores) - 10.0  # same penalty as sentencepiece
        self.max_len = max(len(p) for p in self.pieces)

    @staticmethod
    def normalize(text: str) -> str:
        text = unicodedata.normalize("NFKC", text)
        text = " ".join(text.split())  # trims and collapses whitespace
        return "▁" + text.replace(" ", "▁") if text else ""

    def encode(self, text: str) -> list[str]:
        s = self.normalize(text)
        n = len(s)
        best = [(-1e30, -1, False)] * (n + 1)  # (score, start, is_unknown)
        best[0] = (0.0, -1, False)
        for i in range(n):
            if best[i][0] <= -1e29:
                continue
            for j in range(i + 1, min(n, i + self.max_len) + 1):
                sc = self.pieces.get(s[i:j])
                if sc is not None:
                    if best[i][0] + sc > best[j][0]:
                        best[j] = (best[i][0] + sc, i, False)
            if s[i] not in self.pieces:  # no piece for this character: unknown (like sentencepiece)
                sc = best[i][0] + self.unk_score
                if sc > best[i + 1][0]:
                    best[i + 1] = (sc, i, True)
        out, j = [], n
        while j > 0:
            _, i, unk = best[j]
            out.append((s[i:j], unk))
            j = i
        out.reverse()
        merged = []  # consecutive unknown characters become one <unk>, like sentencepiece
        for piece, unk in out:
            if unk and merged and merged[-1][1]:
                merged[-1] = (merged[-1][0] + piece, True)
            else:
                merged.append((piece, unk))
        return [self.unk if unk else p for p, unk in merged]


# ---------------------------------------------------------------- the model

class Translator:
    def __init__(self, root: Path = MODEL_DIR):
        info = json.loads((root / "info.json").read_text())
        cfg = json.loads((root / "config.json").read_text())
        self.vocab: dict[str, int] = json.loads((root / "vocab.json").read_text(encoding="utf-8"))
        self.inv = {i: p for p, i in self.vocab.items()}
        self.sp = SentencePiece(root / "source.spm")
        self.eos = cfg.get("eos_token_id", self.vocab.get("</s>", 0))
        self.pad = cfg.get("pad_token_id", self.vocab.get("<pad>"))
        self.start = cfg.get("decoder_start_token_id", self.pad)
        self.unk = self.vocab.get("<unk>", 1)
        self.heads = cfg.get("decoder_attention_heads", 8)
        self.head_dim = cfg.get("d_model", 512) // self.heads
        self.enc = imagegen.session(root / info["encoder"])
        self.dec = imagegen.session(root / info["decoder"])

    def ids(self, text: str) -> list[int]:
        return [self.vocab.get(p, self.unk) for p in self.sp.encode(text)] + [self.eos]

    def text(self, ids: list[int]) -> str:
        special = {self.eos, self.pad, self.start}
        pieces = [self.inv.get(i, "") for i in ids if i not in special]
        return "".join(pieces).replace("▁", " ").strip()

    def _feed(self, sess, values: dict):
        """Fills every input of the model by its name (export tools name things a bit differently)."""
        import numpy as np
        feed = {}
        for inp in sess.get_inputs():
            name = inp.name
            if name in values:
                feed[name] = values[name].astype(imagegen.np_dtype(inp.type))
            elif name == "use_cache_branch":
                feed[name] = np.array([False])
            elif name.startswith("past_key_values"):
                batch = values["input_ids"].shape[0]
                if ".encoder." in name:
                    seq = values["encoder_hidden_states"].shape[1]
                else:
                    seq = 0
                feed[name] = np.zeros((batch, self.heads, seq, self.head_dim), imagegen.np_dtype(inp.type))
            else:
                raise TranslateError(f"unknown model input: {name}")
        return feed

    def __call__(self, text: str) -> str:
        import numpy as np
        src = np.array([self.ids(text)], dtype=np.int64)
        mask = np.ones_like(src)
        hidden = self.enc.run(None, self._feed(self.enc, {"input_ids": src, "attention_mask": mask}))[0]
        out = [self.start]
        dec_names = [o.name for o in self.dec.get_outputs()]
        li = dec_names.index("logits") if "logits" in dec_names else 0
        for _ in range(MAX_NEW_TOKENS):
            feed = self._feed(self.dec, {"input_ids": np.array([out], dtype=np.int64),
                                         "encoder_hidden_states": hidden, "encoder_attention_mask": mask})
            logits = self.dec.run(None, feed)[li][0, -1].astype(np.float64)
            if self.pad is not None and self.pad != self.eos:
                logits[self.pad] = -np.inf  # Marian never outputs <pad>
            nxt = int(logits.argmax())
            if nxt == self.eos:
                break
            out.append(nxt)
        return self.text(out[1:])


def translate_text(text: str, root: Path = MODEL_DIR) -> str:
    """Splits into sentences/lines (the model works best on one sentence at a time)."""
    tr = Translator(root)
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+|\n+", text) if p.strip()]
    return " ".join(tr(p) if has_hebrew(p) else p for p in parts)


def translate(text: str, cancel=None) -> str:
    """For the bot: runs as a separate program, so all its memory goes back to the phone at the end."""
    if not model_ready():
        raise ModelMissing()
    p = subprocess.Popen([sys.executable, str(Path(__file__)), "_tr", str(MODEL_DIR)], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        out, err = p.communicate(text.encode("utf-8"), timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        p.kill()
        p.communicate()
        raise TranslateError("translation took too long")
    if p.returncode != 0:
        raise TranslateError(err.decode(errors="replace")[-300:])
    result = json.loads(out.decode("utf-8").strip().splitlines()[-1])["text"]
    if not result or has_hebrew(result):
        raise TranslateError(f"bad translation: {result!r}")
    return result


# ---------------------------------------------------------------- download

def _pick(paths: list[str], kind: str) -> str | None:
    """kind = encoder / decoder. Prefers a small (quantized) file, and the decoder without past."""
    for v in VARIANTS:
        for name in ((f"{kind}_model{v}.onnx",) if kind == "encoder" else
                     (f"decoder_model{v}.onnx", f"decoder_model_merged{v}.onnx")):
            for p in sorted(paths, key=lambda q: "int8/" not in q):  # an int8/ folder = the small files
                if p == name or p.endswith("/" + name):
                    return p
    return None


def find() -> list[tuple[str, str, str, int, list[str]]]:
    """[(repo, encoder file, decoder file, total MB, all files)] of the repos that can be used."""
    repos = list(CANDIDATES)
    for q in SEARCHES:
        try:
            import urllib.parse
            query = {"search": q, "filter": "onnx", "limit": 50}
            for m in imagegen.get_json(f"{imagegen.API}?" + urllib.parse.urlencode(query)):
                if m["id"] not in repos:
                    repos.append(m["id"])
        except Exception as e:
            print(f"  ! search '{q}' failed: {e}")
    found = []
    for repo in repos:
        sib = imagegen.files(repo)
        paths = [f["rfilename"] for f in sib]
        size = {f["rfilename"]: f.get("size") or 0 for f in sib}
        enc, dec = _pick(paths, "encoder"), _pick(paths, "decoder")
        if enc and dec:
            found.append((repo, enc, dec, (size[enc] + size[dec]) >> 20, paths))
    return found


def check() -> None:
    print("Looking for Hebrew -> English models that can run on the phone...\n")
    found = find()
    if not found:
        print("No ONNX translation model found. Send a screenshot to Claude.")
        return
    for repo, enc, dec, mb, paths in found:
        extra = [p for p in ("source.spm", "vocab.json", "config.json") if p in paths]
        print(f"- {repo}\n    {enc}\n    {dec}\n    {mb} MB | has: {', '.join(extra) or 'no tokenizer files'}")
    print(f"\nWill use: {found[0][0]}")


def get() -> None:
    found = find()
    if not found:
        raise SystemExit("No ONNX translation model found (or no internet). Send a screenshot to Claude.")
    repo, enc, dec, mb, paths = found[0]
    print(f"Model: {repo} ({mb} MB) - resumes if interrupted")
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    for p in (enc, dec):
        imagegen.download(repo, p, MODEL_DIR / p)
    for name in ("config.json", "source.spm", "vocab.json"):
        dest = MODEL_DIR / name
        if dest.exists():
            continue
        for r in [repo] + TOKENIZER_REPOS:
            if r == repo and name not in paths:
                continue
            try:
                imagegen.download(r, name, dest)
                break
            except Exception as e:
                print(f"  ! {r}/{name}: {e}")
        if not dest.exists():
            raise SystemExit(f"Could not download {name}. Send a screenshot to Claude.")
    INFO.write_text(json.dumps({"repo": repo, "encoder": enc, "decoder": dec}))
    for test in ("שלום עולם", "על חוף הים בשקיעה", "אסטרונאוט רוכב על סוס על הירח"):
        t = time.time()
        print(f"Test: {translate_text(test)!r}  ({time.time() - t:.1f}s)")
    print("\nReady! Restart the bot: ./stop.sh  then  ./run.sh --background")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "check":
        check()
    elif len(sys.argv) > 1 and sys.argv[1] == "get":
        get()
    elif len(sys.argv) > 2 and sys.argv[1] == "_tr":  # used by the bot: text comes on stdin
        text = sys.stdin.buffer.read().decode("utf-8")
        print(json.dumps({"text": translate_text(text, Path(sys.argv[2]))}))
    elif len(sys.argv) > 1:
        if not model_ready():
            raise SystemExit("The model is not downloaded yet: python translate.py get")
        print(translate_text(" ".join(sys.argv[1:])))
    else:
        print(__doc__)
