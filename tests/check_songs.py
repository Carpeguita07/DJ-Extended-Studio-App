"""Diagnóstico del grid en canciones reales (solo lectura). Uso: check_songs.py archivo|carpeta ...

Sin respuesta conocida, compara el grid con los ataques reales por tramos: si el desfase
cambia de un tramo a otro, el tempo no es correcto; si hay votos en otra fase, el compás es dudoso.
"""
import sys
import tempfile
from pathlib import Path

import numpy as np
import soxr

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import analysis, audioio  # noqa: E402

files = []
for a in map(Path, sys.argv[1:]):
    files += sorted(p for p in a.iterdir() if p.suffix.lower() in (".wav", ".mp3", ".flac", ".m4a", ".aiff")) if a.is_dir() else [a]
tmp = Path(tempfile.mkdtemp())
for p in files:
    x, sr = audioio.read(audioio.to_native(p, tmp))
    try:
        g = analysis.analyse(x, sr)
    except ValueError as e:
        print(p.name, "->", e)
        continue
    b = np.array(g["beats"])
    mono = x.mean(1)
    env = analysis._smooth(analysis.onset_envelope(mono if sr == 44100 else soxr.resample(mono, sr, 44100)), 2.5)
    w = int(.03 * 44100 / 64)
    off, s = [], []
    for t in b:
        c = int((t - analysis.ONSET_LEAD) * 44100 / 64)
        seg = env[max(0, c - w):c + w + 1]
        if c > w and len(seg) == 2 * w + 1:
            off.append((int(seg.argmax()) - w) * 64 / 44.1)
            s.append(seg.max())
    off, s = np.array(off), np.array(s)
    parts = [np.median(o[q >= np.median(s)]) if (q >= np.median(s)).any() else 0 for o, q in zip(np.array_split(off, 6), np.array_split(s, 6))]
    beats, downs = analysis._track(mono, sr)
    edges = analysis.bar_edges(g)
    pos = [int(round(((d - edges[max(0, np.searchsorted(edges, d + .05) - 1)]) / np.median(np.diff(b))))) % 4 for d in downs]
    votes = [np.bincount(q, minlength=4).tolist() for q in np.array_split(np.array(pos, int), 6)]
    print(f"{p.name}: {len(x) / sr:.0f}s {sr} Hz | bpm {g['bpm']} const={g['constant']} conf {g['beat_confidence']}/{g['bar_confidence']} | "
          f"desfase por tramos ms {np.round(parts, 1).tolist()} | votos de compas {votes}", flush=True)
