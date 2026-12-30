"""Separación en pistas.

Alta:   BS-RoFormer SW saca voz, batería, bajo y melodía de una pasada.
Máxima: la voz se combina además con la de BS-RoFormer Resurrection (unwa), un modelo que solo hace eso.
Rápida: un solo pase de Demucs v4 para todo.

La instrumental y «melodía» se obtienen por resta en la frecuencia de muestreo original,
así que voz + batería + bajo + melodía suman exactamente la canción.
"""
import gc
import hashlib
import logging
import os
import threading
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np
import soxr
from scipy.ndimage import maximum_filter1d, uniform_filter1d

logging.getLogger("onnxruntime").setLevel(logging.ERROR)
ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "models"
MODELS.mkdir(exist_ok=True)
os.environ["PATH"] = str(ROOT / "bin") + os.pathsep + os.environ["PATH"]

VOICE = "BS-Roformer-Resurrection.ckpt"
VOICE_URL = "https://huggingface.co/pcunwa/BS-Roformer-Resurrection/resolve/main/" + VOICE
VOICE_SHA = "9dbfe5cb572e4ed32a15ec727d7bd06c8d7aba97509e6fda5bc008bb1e0b2dd5"
VOICE_PART = 0.65               # peso de su voz en la mezcla; medido con canciones de voz y base conocidas
SW = "BS-Roformer-SW.ckpt"
FAST = "htdemucs.yaml"
SR = 44100
SIZE = {SW: 699, VOICE: 205}     # MB, para contar por dónde va la descarga
# De versiones anteriores: ya no se usan y ocupan casi 2 GB
OLD = ("vocals_mel_band_roformer.ckpt", "vocals_mel_band_roformer.yaml",
       "model_bs_roformer_ep_317_sdr_12.9755.ckpt", "model_bs_roformer_ep_317_sdr_12.9755.yaml", "htdemucs_ft.yaml",
       "f7e0c4bc-ba3fe64a.th", "d12395a8-e57c48e6.th", "92cfc3b6-ef3bcb9c.th", "04573f0d-f3cf25b2.th")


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


def drop_old():
    for n in OLD:
        try:
            (MODELS / n).unlink(missing_ok=True)
        except OSError:
            pass


def _fetch(model, tell):
    """La primera vez descarga el modelo, contando por dónde va. La biblioteca comprueba que llega entero."""
    if (MODELS / model).exists():
        return
    done = threading.Event()

    def watch():
        while not done.wait(0.7):
            got = max((p.stat().st_size for p in MODELS.glob(f"{model}.*.partial")), default=0) / 1e6
            tell(f"Descargando el modelo, solo la primera vez: {min(99, round(100 * got / SIZE[model]))} % de {SIZE[model]} MB")

    from audio_separator.separator import Separator
    Separator.preload_onnxruntime_dependencies = lambda self: None
    threading.Thread(target=watch, daemon=True).start()
    try:
        Separator(log_level=logging.WARNING, model_file_dir=str(MODELS), output_dir=str(MODELS)).download_model_files(model)
    except (OSError, RuntimeError):         # requests avisa con OSError
        raise ValueError("No se ha podido descargar el modelo de separación. Comprueba la conexión a internet y vuelve a intentarlo.")
    finally:
        done.set()


def _fetch_voice(tell):
    """Descarga el modelo de voz de su página oficial y comprueba que es exactamente el esperado."""
    path = MODELS / VOICE
    if path.exists():
        return
    import requests
    part, sha, got = path.with_suffix(".partial"), hashlib.sha256(), 0
    try:
        with requests.get(VOICE_URL, stream=True, timeout=30) as r, open(part, "wb") as f:
            r.raise_for_status()
            for block in r.iter_content(1 << 20):
                f.write(block)
                sha.update(block)
                got += len(block)
                tell(f"Descargando el modelo de voz, solo la primera vez: {min(99, round(got / 1e4 / SIZE[VOICE]))} % de {SIZE[VOICE]} MB")
        if sha.hexdigest() != VOICE_SHA:
            raise OSError("incompleto o distinto")
        part.replace(path)
    except OSError:                         # las de requests también lo son
        part.unlink(missing_ok=True)
        raise ValueError("No se ha podido descargar el modelo de voz de la calidad máxima. Comprueba la conexión a internet y vuelve a intentarlo, o usa la calidad alta.")


def _voice(mix, cb):
    """Voz [2, n] según el segundo modelo."""
    import torch
    from audio_separator.separator.uvr_lib_v5.roformer.bs_roformer import BSRoformer
    bands = (2,) * 24 + (4,) * 12 + (12,) * 8 + (24,) * 8 + (48,) * 8 + (128, 129)
    net = BSRoformer(dim=256, depth=12, stereo=True, num_stems=1, time_transformer_depth=1, freq_transformer_depth=1, linear_transformer_depth=0,
                     freqs_per_bands=bands, dim_head=64, heads=8, flash_attn=True, dim_freqs_in=1025,
                     stft_n_fft=2048, stft_hop_length=512, stft_win_length=2048, mask_estimator_depth=2)
    net.load_state_dict(torch.load(MODELS / VOICE, map_location="cpu", weights_only=True))
    cfg = NS(model=NS(stft_hop_length=512), inference=NS(dim_t=1536), training=NS(target_instrument="vocals"))
    peak = max(float(np.abs(mix).max()), 1e-6)
    try:
        net = net.eval().to("cuda" if torch.cuda.is_available() else "cpu")
        with torch.inference_mode():
            out = _windows(NS(model_run=net, model_data_cfgdict=cfg), mix / peak, 1.25, ("vocals",), cb)["vocals"] * peak
    finally:
        del net
        gc.collect()
        torch.cuda.empty_cache()
    if not np.isfinite(out).all():
        raise RuntimeError("El modelo ha devuelto audio no válido.")
    return out


def _windows(inst, mix, overlap, wanted, cb):
    """Pasa la canción por el modelo en ventanas que se funden entre sí. Solo guarda en memoria las pistas que hacen falta."""
    import torch
    cfg = inst.model_data_cfgdict
    size = int(cfg.model.stft_hop_length) * (int(cfg.inference.dim_t) - 1)
    target = cfg.training.target_instrument
    names = [target] if target else list(cfg.training.instruments)
    index = [[k.lower() for k in names].index(w) for w in wanted]
    n, step = mix.shape[1], int(size / overlap)
    if n < size:
        mix = np.pad(mix, ((0, 0), (0, size - n)))
    total = mix.shape[1]
    starts = sorted({*range(0, total - size, step), total - size})
    window = np.hanning(size + 2)[1:-1].astype(np.float32) + 1e-5
    out, weight = np.zeros((len(wanted), 2, total), np.float32), np.zeros(total, np.float32)
    device = next(inst.model_run.parameters()).device
    for i, a in enumerate(starts):
        y = inst.model_run(torch.from_numpy(mix[None, :, a:a + size].astype(np.float32)).to(device))[0]
        y = y.float().cpu().numpy()
        y = (y[None] if y.ndim == 2 else y)[index]
        m = min(size, y.shape[-1])
        out[..., a:a + m] += y[..., :m] * window[:m]
        weight[a:a + m] += window[:m]
        cb((i + 1) / len(starts))
    out /= weight
    return {k: out[i, :, :n] for i, k in enumerate(wanted)}


def _run(model, mix, cb, passes=1, overlap=1.25, wanted=("vocals",), **params):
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
            if model == FAST:
                inst._ensure_model_loaded()
                raw = inst.demix_demucs(mix / peak)
                # audio-separator intercambia las dos primeras: bajo, batería, otros, voz
                out = {"bass": raw[0], "drums": raw[1], "vocals": raw[3]}
            else:
                out = _windows(inst, mix / peak, overlap, wanted, cb)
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


def _quiet(x, sr, floor=48, reach=0.4):
    """Silencio de verdad donde la pista no suena: los restos que se cuelan ahí vuelven a la melodía.

    Solo actúa a más de `floor` dB por debajo de la pista; abre antes de cada sonido y espera a que se apague.
    """
    h = int(0.01 * sr)
    power = np.add.reduceat((x ** 2).mean(1), np.arange(0, len(x), h)) / h
    level = 10 * np.log10(uniform_filter1d(power, 5) + 1e-12)
    on = maximum_filter1d((level > np.percentile(level, 95) - floor).astype(float), int(reach / 0.01) | 1)
    gain = uniform_filter1d(on, 9)
    return x * np.interp(np.arange(len(x)), np.arange(len(gain)) * h + h / 2, gain).astype(np.float32)[:, None]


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

    end = 0.55 if best else 1
    mix44 = down(x).T.copy()
    _fetch(SW, lambda text: report(0, text))
    if best:
        _fetch_voice(lambda text: report(0, text))
    report(0, "Separando voz, batería, bajo y melodía")
    s = _run(SW, mix44, lambda p: report(p * end, "Separando voz, batería, bajo y melodía"),
             wanted=("vocals", "drums", "bass"))
    if best:
        v = _voice(mix44, lambda p: report(end + p * (1 - end), "Refinando la voz"))
        s["vocals"] = (1 - VOICE_PART) * s["vocals"] + VOICE_PART * v
    s = {k: up(_quiet(v.T, SR)).astype(np.float32) for k, v in s.items()}
    instrumental = x - s["vocals"]
    return {**s, "instrumental": instrumental, "other": (instrumental - s["drums"] - s["bass"]).astype(np.float32)}
