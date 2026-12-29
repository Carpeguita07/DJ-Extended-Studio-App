"""Lo que no se guarda desaparece al cerrar; lo guardado se reduce y se reconstruye idéntico.

Con la aplicación en marcha: python tests/test_storage.py <canción>
"""
import hashlib
import io
import sys
import time
from pathlib import Path

import requests
import soundfile as sf

ROOT = Path(__file__).resolve().parent.parent
B = "http://127.0.0.1:8765/api"
U = B + "/projects"
for _ in range(120):
    try:
        requests.get(U, timeout=2)
        break
    except requests.ConnectionError:
        time.sleep(0.5)


def wait(pid):
    while (m := requests.get(f"{U}/{pid}").json())["job"]["state"] in ("queued", "running"):
        time.sleep(0.3)
    assert m["job"]["state"] == "done", m["job"]
    return m


def sizes(pid):
    return round(sum(f.stat().st_size for f in (ROOT / "data" / pid).iterdir()) / 1e6)


def grab(pid):
    urls = [f"audio/{n}" for n in ("mix", "extended", "vocals", "drums", "bass", "other", "instrumental")] + ["export/extended?fmt=wav24", "export/extended?fmt=wav32", "export/other?fmt=wav24"]
    out = {}
    for u in urls:
        r = requests.get(f"{U}/{pid}/{u}")
        assert r.ok and len(r.content) > 10000 and r.headers["cache-control"] == "no-store", (u, r.status_code)
        x, sr = sf.read(io.BytesIO(r.content), dtype="float32")   # el audio: la cabecera lleva la hora
        out[u] = sr, hashlib.md5(x.tobytes()).hexdigest()
    return out


def new():
    with open(sys.argv[1], "rb") as f:
        pid = requests.post(U, files={"file": f}).json()["id"]
    wait(pid)
    requests.post(f"{U}/{pid}/separate", json={"quality": "fast"})
    m = wait(pid)
    requests.post(f"{U}/{pid}/render", json={"intro_style": "progresiva", "outro_style": "voz_bateria"})
    return pid, wait(pid)


others = {p["id"] for p in requests.get(U).json()}
a, m = new()
assert m["saved"] is False
assert m["name"] in requests.get(B + "/busy").json()["names"]
before = grab(a)
assert m["name"] not in requests.get(B + "/busy").json()["names"], "ya se ha descargado: no hay que avisar"
full = sizes(a)
requests.put(f"{U}/{a}/saved", json={"saved": True})
b, _ = new()                                    # esta no se guarda
requests.post(B + "/close")
assert not (ROOT / "data" / b).exists() and requests.get(f"{U}/{b}").status_code == 404
small = sizes(a)
print(f"guardada: de {full} MB a {small} MB; sin guardar: borrada")
assert small < full / 3
# tocar el grid después no debe cambiar la extended ya hecha
g = requests.get(f"{U}/{a}").json()["grid"]
requests.put(f"{U}/{a}/grid", json={**g, "beats": [t + 0.01 for t in g["beats"]], "resuggest": True})
after = grab(a)
assert after == before, [k for k in before if before[k] != after[k]]
print("reconstruida identica:", len(after), "archivos")
assert requests.delete(f"{U}/{a}").ok and {p["id"] for p in requests.get(U).json()} == others
print("TODO OK")
