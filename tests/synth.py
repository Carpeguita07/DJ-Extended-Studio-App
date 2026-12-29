"""Genera un tema urbano sintético con BPM, fase, compases y pistas conocidos."""
import subprocess
from pathlib import Path

import numpy as np
import scipy.signal as ss
import soundfile as sf
import soxr


def tts(path):
    """Voz de prueba con el sintetizador de Windows."""
    if not path.exists():
        text = ("Dale que la noche es larga, baila conmigo hasta que salga el sol. "
                "Suena el bajo, sube el calor, muevete lento, siente el tambor. ") * 2
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Add-Type -A System.Speech; $s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
                        f"$s.SetOutputToWaveFile('{path}'); $s.Speak('{text}'); $s.Dispose()"], check=True)
    v, sr = sf.read(path, dtype="float32", always_2d=True)
    return v.mean(1), sr


def make(bpm, offset, bars, sr=44100, voice=None, pattern="dembow", drift=0.0, seed=0):
    """offset: segundos hasta el primer tiempo del compás 1. drift: variación lenta de tempo."""
    rng = np.random.default_rng(seed)
    nbeat = bars * 4 + 1
    k = np.arange(nbeat)
    per = 60 / bpm * (1 + drift * np.sin(2 * np.pi * k / 64))
    beats = offset + np.concatenate([[0], np.cumsum(per[:-1])])
    n = int((beats[-1] + 1.0) * sr)
    drums, bass, mel, vox = (np.zeros(n) for _ in range(4))

    def put(dst, t, s, g=1.0):
        i = int(round(t * sr))
        if 0 <= i < n:
            m = min(len(s), n - i)
            dst[i:i + m] += g * s[:m]

    t = np.arange(int(0.25 * sr)) / sr
    kick = np.sin(2 * np.pi * (48 * t + 6 * (1 - np.exp(-t * 35)))) * np.exp(-t * 14)
    snare = (rng.normal(size=len(t)) * np.exp(-t * 28) * 0.5 + np.sin(2 * np.pi * 190 * t) * np.exp(-t * 25) * 0.5)
    hat = ss.lfilter([1, -0.95], 1, rng.normal(size=int(0.05 * sr))) * np.exp(-np.arange(int(0.05 * sr)) / sr * 90)
    at = lambda b: np.interp(b, k, beats)
    roots = [45, 41, 48, 43]
    f = lambda m: 440 * 2 ** ((m - 69) / 12)
    for b in range(bars):
        full = 4 <= b < bars - 2 or pattern == "plain"
        for q in range(4):
            if full:
                if pattern == "trap":
                    if q == 0: put(drums, at(b * 4 + q), kick, 0.8)
                    if q == 2: put(drums, at(b * 4 + q), snare, 0.6)
                else:
                    put(drums, at(b * 4 + q), kick, 0.8)
            for h in range(2 if pattern != "trap" else 4):
                put(drums, at(b * 4 + q + h / (2 if pattern != "trap" else 4)), hat, 0.2)
        if full and pattern == "dembow":
            for s in (0.75, 1.5, 2.75, 3.5):
                put(drums, at(b * 4 + s), snare, 0.5)
        r = roots[b % 4]
        dur = 60 / bpm * 4
        tb = np.arange(int(dur * 0.95 * sr)) / sr
        env = np.minimum(1, tb * 200) * np.minimum(1, (tb[-1] - tb) * 50)
        if full:
            put(bass, at(b * 4), np.tanh(2 * np.sin(2 * np.pi * f(r - 12) * tb)) * env, 0.22)
        for m in (r + 12, r + 15 + (r in (41, 48, 43)), r + 19):
            put(mel, at(b * 4), ss.sawtooth(2 * np.pi * f(m) * tb) * env * np.exp(-tb * 0.8), 0.04)
    if voice is not None:
        v, vsr = voice
        v = soxr.resample(v, vsr, sr)
        v = v / np.abs(v).max()
        for start in range(8, bars - 8, 16):
            L = int((at(min(start + 12, bars) * 4) - at(start * 4)) * sr)
            put(vox, at(start * 4), v[:L], 0.6)
    parts = {"drums": drums, "bass": bass, "other": mel, "vocals": vox}
    mix = sum(parts.values())
    g = 0.95 / np.abs(mix).max()
    st = lambda a: np.repeat((a * g).astype(np.float32)[:, None], 2, 1)
    return st(mix), {p: st(a) for p, a in parts.items()}, beats
