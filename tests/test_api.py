"""Descargas y formatos contra la aplicación en marcha. Uso: test_api.py <id de una canción separada>"""
import io
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import numpy as np
import requests
import soundfile as sf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from synth import make  # noqa: E402

U = "http://127.0.0.1:8765/api/projects"
for _ in range(60):
    try:
        requests.get(U, timeout=2)
        break
    except requests.ConnectionError:
        time.sleep(0.5)
pid = sys.argv[1]
m = requests.get(f"{U}/{pid}").json()
src, sr = sf.read(ROOT / "data" / pid / m["file"], dtype="float32", always_2d=True)
r = requests.post(f"{U}/{pid}/render", json={"intro_style": "progresiva", "outro_style": "acapella", "mix_bars": 0}).json()
seen = []
while r["job"]["state"] in ("queued", "running"):
    seen.append(r["job"]["progress"])
    time.sleep(0.05)
    r = requests.get(f"{U}/{pid}").json()
print("progreso:", sorted(set(seen)), r["job"]["state"])
assert r["job"]["state"] == "done" and len(set(seen)) >= 4 and seen == sorted(seen)
o = r["extended"]["original"]
d = requests.get(f"{U}/{pid}/export/extended", params={"fmt": "mp3"})
(tmpf := Path(tempfile.mkdtemp()) / "e.mp3").write_bytes(d.content)
probe = subprocess.run([ROOT / "bin" / "ffmpeg.exe", "-hide_banner", "-i", tmpf], capture_output=True, text=True, errors="replace").stderr
line = next(l.strip() for l in probe.splitlines() if "Audio:" in l)
y, _ = sf.read(tmpf, dtype="float32")
seg = y[o["out_start"] + 44100 * 20:][:44100 * 5].mean(1)
ref = src[o["src_start"] + 44100 * 20 - 3000:][:44100 * 5 + 6000].mean(1)
c = np.fft.irfft(np.fft.rfft(ref, 2 ** 19) * np.conj(np.fft.rfft(seg, 2 ** 19)))
print("mp3:", line, "| desfase", int(c[:6000].argmax()) - 3000, "muestras |", [l.strip() for l in probe.splitlines() if "TBPM" in l or "title" in l])
assert "320 kb/s" in line and abs(int(c[:6000].argmax()) - 3000) < 50
for fmt in ("wav24", "flac", "wav32"):
    d = requests.get(f"{U}/{pid}/export/extended", params={"fmt": fmt})
    y, ysr = sf.read(io.BytesIO(d.content), dtype="float32")
    n = o["length"] - 700
    g = 10 ** (float(d.headers["X-Gain-Db"]) / 20)
    err = np.abs(y[o["out_start"]:o["out_start"] + n] / g - src[o["src_start"]:o["src_start"] + n]).max()
    print(fmt, sf.info(io.BytesIO(d.content)).subtype, ysr, f"ganancia {d.headers['X-Gain-Db']} dB, diferencia maxima con el original {err:.1e}",
          d.headers["content-disposition"][-60:])
    assert ysr == sr and err < 3e-4
z = zipfile.ZipFile(io.BytesIO(requests.get(f"{U}/{pid}/export/all", params={"fmt": "wav32"}).content))
print(z.namelist())
p = [sf.read(io.BytesIO(z.read(n)), dtype="float32")[0] for n in z.namelist() if "Instrumental" not in n]
print("suma de pistas - original:", np.abs(sum(p) - src).max())
assert np.abs(sum(p) - src).max() < 1e-4 and not list((ROOT / "data" / pid).glob("tmp_*"))

tmp = Path(tempfile.mkdtemp())
x, _, _ = make(100, 0.2, 20)
sf.write(tmp / "a.wav", x, 44100, subtype="PCM_16")
for ext in ("mp3", "m4a", "aiff"):
    f = tmp / f"prueba ñ.{ext}"
    subprocess.run([ROOT / "bin" / "ffmpeg.exe", "-v", "error", "-i", tmp / "a.wav", f], check=True)
    q = requests.post(U, files={"file": (f.name, f.open("rb"))}).json()
    while q["job"]["state"] in ("queued", "running"):
        time.sleep(0.3)
        q = requests.get(f"{U}/{q['id']}").json()
    print(ext, q["job"]["state"], q["grid"]["bpm"], q["grid"]["constant"])
    assert abs(q["grid"]["bpm"] - 100) < 0.05
    assert requests.delete(f"{U}/{q['id']}").ok
bad = requests.post(U, files={"file": ("x.mp3", b"no soy audio")})
print("archivo no valido:", bad.status_code, bad.json()["detail"])
assert bad.status_code == 400 and requests.get(f"{U}/../../x").status_code == 404
print("TODO OK")
