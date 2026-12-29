"""Separación en pistas.

Voz:   Mel-Band RoFormer (Kimberley Jensen). En calidad máxima se promedia con BS-RoFormer.
Resto: Demucs v4 fine-tuned sobre el instrumental ya limpio de voz.
Rápida: un solo pase de Demucs v4 para todo.

La instrumental y «melodía» se obtienen por resta en la frecuencia de muestreo original,
así que voz + batería + bajo + melodía suman exactamente la canción.
"""
import gc
import logging
import os
from pathlib import Path

import numpy as np
import soxr

logging.getLogger("onnxruntime").setLevel(logging.ERROR)
ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "models"
MODELS.mkdir(exist_ok=True)
os.environ["PATH"] = str(ROOT / "bin") + os.pathsep + os.environ["PATH"]

KIM = "vocals_mel_band_roformer.ckpt"
BS = "model_bs_roformer_ep_317_sdr_12.9755.ckpt"
DEMUCS = "htdemucs_ft.yaml"
FAST = "htdemucs.yaml"
SR = 44100


class _Progress:
    """Sustituye a tqdm para llevar el progreso real a la interfaz."""
    callback = None
    passes = 1
    done = 0

    def __init__(self, iterable=None, *a, **k):
        self.items = list(iterable)

    def __iter__(self):
        n = max(len(self.items), 1)
        for i, item in enumerate(self.items):
            yield item
            if _Progress.callback:
                _Progress.callback(min(1.0, (_Progress.done + (i + 1) / n) / _Progress.passes))
        _Progress.done += 1


def _run(model, mix, cb, passes, **params):
    """mix [2, n] a 44,1 kHz -> dict de pistas [2, n] a la misma escala."""
    import torch
    from audio_separator.separator import Separator
    from audio_separator.separator.architectures import mdxc_separator
    from audio_separator.separator.uvr_lib_v5.demucs import apply as demucs_apply

    Separator.preload_onnxruntime_dependencies = lambda self: None  # aqui no se usan modelos ONNX
    mdxc_separator.tqdm = _Progress
    demucs_apply.tqdm = type("T", (), {"tqdm": _Progress})
    _Progress.callback, _Progress.passes, _Progress.done = cb, passes, 0

    # Precisión completa: las GTX 16xx producen NaN en media precisión.
    sep = Separator(log_level=logging.WARNING, model_file_dir=str(MODELS), output_dir=str(MODELS),
                    use_autocast=False, normalization_threshold=1.0, **params)
    sep.load_model(model)
    inst = sep.model_instance
    peak = max(float(np.abs(mix).max()), 1e-6)
    try:
        with torch.inference_mode():
            if model in (DEMUCS, FAST):
                inst._ensure_model_loaded()
                raw = inst.demix_demucs(mix / peak)
                # audio-separator intercambia las dos primeras: bajo, batería, otros, voz
                out = {"bass": raw[0], "drums": raw[1], "vocals": raw[3]}
            else:
                res = inst.demix(mix / peak)
                out = {"vocals": next(v for k, v in res.items() if k.lower() == "vocals")}
        out = {k: np.asarray(v, np.float32) * peak for k, v in out.items()}
    finally:
        del inst, sep
        gc.collect()
        torch.cuda.empty_cache()
    if not all(np.isfinite(v).all() for v in out.values()):
        raise RuntimeError("El modelo ha devuelto audio no válido.")
    return out


def _fit(x, n):
    return x[:n] if len(x) >= n else np.pad(x, ((0, n - len(x)), (0, 0)))


def separate(x, sr, quality, report):
    """x [n, 2] -> dict de pistas [n, 2] a la frecuencia original. report(fracción, texto)."""
    n = len(x)
    down = lambda a: a if sr == SR else soxr.resample(a, sr, SR, quality="VHQ")
    up = lambda a: _fit(a if sr == SR else soxr.resample(a, SR, sr, quality="VHQ"), n)
    best = quality == "max"

    if quality == "fast":
        s = _run(FAST, down(x).T.copy(), lambda p: report(p, "Separando las pistas"), 1,
                 demucs_params={"segment_size": "Default", "shifts": 0, "overlap": 0.25, "segments_enabled": True})
        s = {k: up(v.T).astype(np.float32) for k, v in s.items()}
        return {**s, "instrumental": x - s["vocals"], "other": x - s["vocals"] - s["drums"] - s["bass"]}

    v_end = 0.7 if best else 0.45
    kim_end = 0.25 if best else v_end
    mix44 = down(x).T.copy()
    report(0, "Separando la voz")
    voc = _run(KIM, mix44, lambda p: report(p * kim_end, "Separando la voz"), 1,
               mdxc_params={"segment_size": 256, "override_model_segment_size": False,
                            "batch_size": 1, "overlap": 4 if best else 2, "pitch_shift": 0})["vocals"]
    if best:
        v2 = _run(BS, mix44, lambda p: report(kim_end + p * (v_end - kim_end), "Refinando la voz"), 1,
                  mdxc_params={"segment_size": 256, "override_model_segment_size": False,
                               "batch_size": 1, "overlap": 2, "pitch_shift": 0})["vocals"]
        voc = (voc + v2) / 2
    vocals = up(voc.T).astype(np.float32)
    instrumental = x - vocals

    shifts = 2 if best else 1
    rest = _run(DEMUCS, down(instrumental).T.copy(),
                lambda p: report(v_end + p * (1 - v_end), "Separando batería, bajo y melodía"), 4 * shifts,
                demucs_params={"segment_size": "Default", "shifts": shifts, "overlap": 0.25,
                               "segments_enabled": True})
    drums, bass = up(rest["drums"].T), up(rest["bass"].T)
    return {
        "vocals": vocals,
        "instrumental": instrumental,
        "drums": drums.astype(np.float32),
        "bass": bass.astype(np.float32),
        "other": (instrumental - drums - bass).astype(np.float32),
    }
