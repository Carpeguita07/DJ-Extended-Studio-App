"""Lo que ya se sabe de cada canción: cuadrícula, tonalidad, hot cues y opciones, con lo corregido a mano.

Se reconoce la canción por su sonido, así que da igual que cambie de nombre, de carpeta o de etiquetas.
No guarda audio: son unos pocos KB por canción, y no se borra al cerrar el programa.
"""
import gzip
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path

import numpy as np

FOLDER = Path(os.environ.get("EXTENDED_MEMORY") or Path(__file__).resolve().parent.parent / "data" / "analisis")
VERSION = 1             # si un día el análisis mejora, los que no se han tocado a mano se rehacen
KEEP = ("grid", "auto_grid", "key", "hot")


def fingerprint(x):
    """Huella del sonido, con la precisión de un CD."""
    h = hashlib.sha1(str(x.shape).encode())
    for i in range(0, len(x), 1 << 20):
        h.update(np.rint(np.clip(x[i:i + (1 << 20)], -1, 1) * 32767).astype("<i2").tobytes())
    return h.hexdigest()


def _file(audio):
    if not re.fullmatch(r"[0-9a-f]{40}", audio or ""):
        raise ValueError
    return FOLDER / f"{audio}.json.gz"


def _touched(m):
    return m["grid"] != m.get("auto_grid") or bool((m.get("key") or {}).get("own") or (m.get("hot") or {}).get("own") or m.get("options"))


def options(meta):
    """Opciones de la extended que se han cambiado en esta canción respecto a la propuesta automática."""
    p, s = meta.get("params"), meta.get("suggest")
    if p and s and any(p[k] != s[k] for k in p if k in s and k != "vocal_bars"):
        return {"params": p, "grid": meta["grid"]}
    return None


def remember(meta, params=False):
    """Apunta lo que se sabe ahora. Las opciones solo cambian si `params`: al volver a separar se vacían, y no es que se hayan quitado."""
    if not meta.get("audio") or not meta.get("grid"):
        return
    p = _file(meta["audio"])
    old = recall(meta["audio"]) or {}
    new = {"version": VERSION, "name": meta["name"], **{k: meta.get(k) for k in KEEP}, "options": options(meta) if params else old.get("options")}
    if new == {k: v for k, v in old.items() if k != "at"}:
        return
    tmp = p.with_name(f"{uuid.uuid4().hex}.tmp")
    try:
        FOLDER.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(gzip.compress(json.dumps({**new, "at": time.time()}, ensure_ascii=False).encode(), 6))
        tmp.replace(p)
    except OSError:                     # sin espacio o sin permiso: la canción sigue igual, solo que no se recordará
        tmp.unlink(missing_ok=True)


def recall(audio):
    """-> lo apuntado de esa canción, o None"""
    try:
        m = json.loads(gzip.decompress(_file(audio).read_bytes()))
        if len(m["grid"]["beats"]) < 8 or not m["grid"]["marks"] or not m["grid"]["bpm"]:
            return None
        return m if m["version"] == VERSION or _touched(m) else None
    except (OSError, EOFError, ValueError, KeyError, TypeError, gzip.zlib.error):
        return None


def size():
    try:
        l = [f.stat().st_size for f in FOLDER.glob("*.json.gz")]
    except OSError:
        l = []
    return {"songs": len(l), "bytes": sum(l)}


def forget():
    for f in FOLDER.glob("*.json.gz"):
        f.unlink(missing_ok=True)
    return size()
