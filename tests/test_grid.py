"""Precisión del grid contra canciones sintéticas de tempo conocido."""
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from app import analysis  # noqa: E402
from synth import make  # noqa: E402

CASES = [
    dict(bpm=95, offset=0.0, bars=48),
    dict(bpm=98, offset=0.337, bars=64, sr=48000),
    dict(bpm=89.5, offset=1.21, bars=48),
    dict(bpm=104.37, offset=0.05, bars=48),
    dict(bpm=122, offset=0.5, bars=64),
    dict(bpm=140, offset=0.2, bars=64, pattern="trap"),
    dict(bpm=96, offset=0.4, bars=48, drift=0.02),
]
bad = 0
for c in CASES:
    x, _, beats = make(**c)
    t = time.time()
    g = analysis.analyse(x, c.get("sr", 44100))
    got = np.array(g["beats"])
    err = np.array([got[np.abs(got - b).argmin()] - b for b in beats[:-1]]) * 1000
    downs = analysis.bar_edges(g)
    derr = np.array([np.abs(downs - b).min() for b in beats[:-1:4]]) * 1000
    ok = np.percentile(np.abs(err), 95) < 8 and np.median(derr) < 8
    bad += not ok
    print(f"{'OK ' if ok else 'MAL'} real {c['bpm']:7.2f}{' variable' if c.get('drift') else ''} -> {g['bpm']:7.3f} "
          f"const={g['constant']} | error tiempos media {err.mean():+.1f} ms, p95 {np.percentile(np.abs(err), 95):.1f} ms | "
          f"compas {np.median(derr):.1f} ms | conf {g['beat_confidence']}/{g['bar_confidence']} | {time.time() - t:.1f}s", flush=True)
sys.exit(bad)
