"""קבצי בדיקה מלאכותיים: תמונות צבעוניות פשוטות ומודל AI "מזויף" וקטן (בלי הורדות, בלי תמונות אישיות).

המודל המזויף בנוי כמו SD-Turbo (אותם שמות כניסות/יציאות), אבל מחשב חשבון פשוט - כך אפשר לבדוק
את כל המסלול של 'יצירה עם AI' ו-'תמונה ל-3D' בשניות.
"""

import json
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw


def photo(path: Path, seed: int, size=(480, 640)) -> Path:
    """תמונה מלאכותית קבועה (אותו seed = אותה תמונה בדיוק)."""
    rng = np.random.default_rng(seed)
    w, h = size
    x = np.linspace(0, 1, w)[None, :, None]
    y = np.linspace(0, 1, h)[:, None, None]
    c0, c1 = rng.uniform(40, 215, 3), rng.uniform(40, 215, 3)
    arr = (c0 * (1 - x) * (1 - y) + c1 * x * y + 60 * y).clip(0, 255).astype(np.uint8)
    im = Image.fromarray(arr)
    d = ImageDraw.Draw(im)
    for _ in range(6):
        x0, y0 = int(rng.integers(0, w - 60)), int(rng.integers(0, h - 60))
        d.ellipse((x0, y0, x0 + 60, y0 + 60), fill=tuple(int(v) for v in rng.integers(0, 255, 3)))
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, quality=92)
    return path


def audio(path: Path, seconds: float = 3.0) -> Path:
    """צליל קצר (בשביל 'הוסף מוזיקה')."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                    "-c:a", "libmp3lame", str(path)], check=True)
    return path


def video(path: Path, seconds: float = 1.0) -> Path:
    """סרטון קצר בלי פנים."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=10:duration={seconds}",
                    "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


def _save(graph, path: Path) -> None:
    import onnx
    from onnx import helper
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)])
    model.ir_version = 8
    path.parent.mkdir(parents=True, exist_ok=True)
    onnx.save(model, str(path))


def sd_model(root: Path) -> Path:
    """מודל דמוי SD-Turbo זעיר (text_encoder, unet, vae_encoder, vae_decoder). צריך את ספריית onnx."""
    from onnx import TensorProto as T
    from onnx import helper as H
    from onnx import numpy_helper as N

    f = lambda name, arr: N.from_array(np.asarray(arr, np.float32), name)  # noqa: E731
    i64 = lambda name, arr: N.from_array(np.asarray(arr, np.int64), name)  # noqa: E731

    # text_encoder: input_ids [1,77] -> [1,77,1024]
    _save(H.make_graph(
        [H.make_node("Cast", ["input_ids"], ["f"], to=T.FLOAT),
         H.make_node("Unsqueeze", ["f", "ax"], ["u"]),
         H.make_node("Mul", ["u", "w"], ["last_hidden_state"])],
        "text", [H.make_tensor_value_info("input_ids", T.INT32, [1, 77])],
        [H.make_tensor_value_info("last_hidden_state", T.FLOAT, [1, 77, 1024])],
        [i64("ax", [2]), f("w", np.linspace(-1e-4, 1e-4, 1024))]), root / "text_encoder/model.onnx")

    # unet: out = sample * 0.5 (+ tiny use of the other inputs so they are real inputs)
    _save(H.make_graph(
        [H.make_node("Mul", ["sample", "half"], ["m"]),
         H.make_node("ReduceMean", ["encoder_hidden_states"], ["e"], keepdims=0),
         H.make_node("Mul", ["timestep", "tiny"], ["t"]),
         H.make_node("Add", ["e", "t"], ["et"]),
         H.make_node("Add", ["m", "et"], ["out_sample"])],
        "unet", [H.make_tensor_value_info("sample", T.FLOAT, [1, 4, "h", "w"]),
                 H.make_tensor_value_info("timestep", T.FLOAT, [1]),
                 H.make_tensor_value_info("encoder_hidden_states", T.FLOAT, [1, 77, 1024])],
        [H.make_tensor_value_info("out_sample", T.FLOAT, [1, 4, "h", "w"])],
        [f("half", 0.5), f("tiny", 1e-6)]), root / "unet/model.onnx")

    # vae_encoder: [1,3,H,W] -> [1,8,H/8,W/8] (mean + logvar, like some exports)
    _save(H.make_graph(
        [H.make_node("AveragePool", ["sample"], ["p"], kernel_shape=[8, 8], strides=[8, 8]),
         H.make_node("Slice", ["p", "s0", "s1", "sax"], ["p1"]),
         H.make_node("Concat", ["p", "p1", "p", "p1"], ["latent_sample"], axis=1)],
        "venc", [H.make_tensor_value_info("sample", T.FLOAT, [1, 3, "H", "W"])],
        [H.make_tensor_value_info("latent_sample", T.FLOAT, [1, 8, "h", "w"])],
        [i64("s0", [0]), i64("s1", [1]), i64("sax", [1])]), root / "vae_encoder/model.onnx")

    # vae_decoder: [1,4,h,w] -> [1,3,8h,8w]
    _save(H.make_graph(
        [H.make_node("Slice", ["latent_sample", "s0", "s3", "sax"], ["x"]),
         H.make_node("Mul", ["x", "k"], ["xk"]),
         H.make_node("Resize", ["xk", "", "scales"], ["r"], mode="nearest"),
         H.make_node("Tanh", ["r"], ["sample"])],
        "vdec", [H.make_tensor_value_info("latent_sample", T.FLOAT, [1, 4, "h", "w"])],
        [H.make_tensor_value_info("sample", T.FLOAT, [1, 3, "H", "W"])],
        [i64("s0", [0]), i64("s3", [3]), i64("sax", [1]), f("k", 0.18),
         f("scales", [1, 1, 8, 8])]), root / "vae_decoder/model.onnx")

    for name, data in (("scheduler/scheduler_config.json",
                        {"_class_name": "EulerDiscreteScheduler", "beta_start": 0.00085, "beta_end": 0.012,
                         "beta_schedule": "scaled_linear", "num_train_timesteps": 1000,
                         "prediction_type": "epsilon"}),
                       ("tokenizer/tokenizer_config.json", {"pad_token": "!"})):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(json.dumps(data))
    return root


def has_onnx() -> bool:
    try:
        import onnx  # noqa: F401
        return True
    except ImportError:
        return False
