"""Analiza una lista de canciones y marca las dudosas (solo lectura).

Uso: check_library.py lista.txt salida.jsonl
Para cada sección mide si los golpes reales siguen el grid (desfase por tramos de 12 s).
"""
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import soxr

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import analysis as A, audioio  # noqa: E402


def tag_bpm(p):
    r = subprocess.run([str(audioio.FFMPEG), "-v", "error", "-i", str(p), "-f", "ffmetadata", "-"], capture_output=True)
    m = re.search(r"^(?:TBPM|BPM|tmpo)=([\d.]+)", r.stdout.decode("utf-8", "replace"), re.M | re.I)
    n = re.search(r"\b(\d{2,3}(?:\.\d+)?)\s?BPM", p.stem, re.I)
    return float(n[1]) if n else float(m[1]) if m else None


def drift(env, g):
    """Desfase (ms) de cada tramo respecto al grid, y contraste de los golpes en el grid."""
    e = A._smooth(env, 4)
    b = np.array(g["beats"]) - A.ONSET_LEAD
    out, con = [], []
    for w in np.array_split(b, max(1, len(b) // 24)):
        offs = np.arange(-0.045, 0.0451, 0.003)
        idx = np.clip(np.rint((w[None] + offs[:, None]) * A.SR / A.HOP).astype(int), 0, len(e) - 1)
        s = e[idx].mean(1)
        loc = e[idx.min():idx.max() + 1].mean()
        con.append(float(s.max() / loc))
        if s.max() > 1.35 * loc:
            out.append(round(float(offs[s.argmax()] * 1000)))
    return out, round(float(np.median(con)), 2)


if __name__ == "__main__":
    tmp = Path(tempfile.mkdtemp())
    with open(sys.argv[2], "w", encoding="utf-8") as f:
        for line in Path(sys.argv[1]).read_text("utf-8-sig").splitlines():
            p = Path(line)
            t = time.time()
            try:
                x, sr = audioio.read(audioio.to_native(p, tmp))
                g = A.analyse(x, sr)
                m = x.mean(1)
                env = A.onset_envelope(m if sr == A.SR else soxr.resample(m, sr, A.SR))
                d, c = drift(env, g)
                r = dict(name=p.stem, dur=round(len(x) / sr), sr=sr, bpm=g["bpm"], tag=tag_bpm(p), free=g["free"],
                         sections=[(round(s["start"], 1), s["bpm"]) for s in g["sections"]], marks=g["marks"],
                         conf=[g["beat_confidence"], g["bar_confidence"]], drift=d, contrast=c, t=round(time.time() - t, 1))
            except Exception as e:
                r = dict(name=p.stem, error=f"{type(e).__name__}: {e}")
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
            f.flush()
