"""Calidad (SDR frente a las pistas reales) y tiempo de separación. Uso: test_separation.py high|max"""
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from app import separation  # noqa: E402
from synth import make, tts  # noqa: E402

q = sys.argv[1] if len(sys.argv) > 1 else "high"
x, ref, _ = make(95, 0.3, 17, sr=48000, voice=tts(Path(tempfile.gettempdir()) / "voz_prueba.wav"))
print(f"clip de {len(x) / 48000:.0f} s", flush=True)
last = [0, time.time()]


def rep(p, m):
    if m != last[0]:
        print(f"  {time.time() - last[1]:.0f}s {m}", flush=True)
        last[0] = m


t = time.time()
out = separation.separate(x, 48000, q, rep)
print(f"{q}: {time.time() - t:.0f}s")
ref["instrumental"] = x - ref["vocals"]
x_active = np.abs(ref["vocals"]).max()
assert x_active > 0.1, "el clip de prueba no tiene voz"
sdr = lambda r, e: 10 * np.log10((r ** 2).sum() / (((r - e) ** 2).sum() + 1e-12))
for k, v in out.items():
    print(f"  {k:13s} SDR {sdr(ref[k], v):5.1f} dB")
total = out["vocals"] + out["drums"] + out["bass"] + out["other"]
err = np.abs(total - x).max()
print(f"  suma de pistas - original: error maximo {20 * np.log10(err + 1e-12):.0f} dBFS")
assert err < 1e-5 and sdr(ref["drums"], out["drums"]) > 0 and sdr(ref["bass"], out["bass"]) > 0 and sdr(ref["vocals"], out["vocals"]) > 5
