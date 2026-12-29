"""Compara el corte directo con la unión suave en canciones ya separadas (carpeta data).

Mide el nivel pulso a pulso, en graves, medios y agudos, y da el mayor salto entre un tiempo y el siguiente
alrededor de cada unión. Uso: python tests/check_joints.py [id ...]
"""
import json
import sys
from pathlib import Path

import numpy as np
from scipy.signal import butter, sosfilt

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")
from app import audioio, extend  # noqa: E402

ids = sys.argv[1:] or [p.parent.name for p in (ROOT / "data").glob("*/vocals.flac")]


def jump(y, sr, t, bar):
    """Media de 4 tiempos antes y después de cada tiempo: ignora los golpes sueltos y ve los escalones."""
    i0, beat = int((t - 3 * bar) * sr), bar / 4 * sr
    z = y[max(0, i0):int((t + 5 * bar) * sr)].mean(1)
    n = int(len(z) / beat)
    worst = []
    for f, kind in ((150, "lowpass"), ((150, 2500), "bandpass"), (2500, "highpass")):
        e = sosfilt(butter(4, f, kind, fs=sr, output="sos"), z) ** 2
        lv = np.array([e[int(k * beat):int((k + 1) * beat)].mean() for k in range(n)])
        db = lambda a: 10 * np.log10(a.mean() + 1e-5)
        worst.append(max(abs(db(lv[k:k + 4]) - db(lv[k - 4:k])) for k in range(9, min(n - 4, 16))))
    return worst


for pid in ids:
    f = ROOT / "data" / pid
    m = json.loads((f / "meta.json").read_text("utf-8"))
    x, sr = audioio.read(f / "decoded.wav" if (f / "decoded.wav").exists() else f / m["file"])
    st = {k: audioio.read_internal(f / f"{k}.flac")[0] for k in ("vocals", "drums", "bass")}
    st["instrumental"] = x - st["vocals"]
    st["other"] = st["instrumental"] - st["drums"] - st["bass"]
    s = extend.suggest(st, x, sr, m["grid"])
    print(m["name"][:40])
    for label, mb in (("directo", 0), ("suave", 4)):
        y, info = extend.render(x, st, sr, m["grid"], dict(s, auto_exit=s["exit"], mix_bars=mb))
        o, q = info["original"], info["sections"]
        assert np.isfinite(y).all() and np.abs(y).max() <= max(1, np.abs(x).max()) + 1e-6
        bar = q[0]["end"] / q[0]["bars"]
        a, b = q[1]["start"], q[2]["start"]
        # entre las dos zonas de transición, el original sigue idéntico muestra a muestra
        lo, hi = o["out_start"] + int(4.2 * bar * sr), o["out_start"] + o["length"] - int(2.2 * bar * sr)
        d = o["src_start"] - o["out_start"]
        assert np.array_equal(y[lo:hi], x[lo + d:hi + d]), "el original ha cambiado"
        fmt = lambda v: "/".join(f"{k:4.1f}" for k in v)
        print(f"  {label:8s} entrada {fmt(jump(y, sr, a, bar))}   salida {fmt(jump(y, sr, b, q[2]['bar']))}   (dB graves/medios/agudos)")
