"""Hot cues para rekordbox, a través de su propio archivo de intercambio (XML).

El usuario exporta su colección, aquí se eligen canciones y se devuelve otro XML con esas canciones
tal como estaban (cuadrícula, valoración, comentarios...) y los hot cues nuevos. Al importar,
rekordbox sustituye la ficha entera, así que todo lo que no son hot cues se copia sin tocarlo.
Las canciones no se modifican nunca, y de cada exportación se guarda una copia intacta.
"""
import copy
import hashlib
import json
import re
import threading
import time
import traceback
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote

import numpy as np

from . import analysis, audioio, batch, cues, separation

COPIES = batch.OUT / "Copias de rekordbox"
RESULT = batch.OUT / "Hot cues para rekordbox.xml"
MINE = ("DJ Studio Extended", "Extended Studio")        # el nombre de ahora y el de antes
PAD = {k: n for n, (k, _, _) in enumerate(cues.PADS)}
ACTIVE = ("queued", "running")

lib: dict = {}              # la exportación con la que se trabaja
items: dict[int, dict] = {}  # canciones elegidas, por su posición en la exportación
lock = threading.RLock()
_rev = 0


# ---------- Leer la exportación ----------

def _place(el):
    """Ruta de la canción en este ordenador, o None si no es un archivo (streaming)."""
    m = re.match(r"file://localhost/(.*)", el.get("Location", ""), re.S)
    if not m:
        return None
    p = unquote(m[1])
    return Path(p if re.match(r"[A-Za-z]:|/", p) else "/" + p)


def _same(el):
    return unquote(el.get("Location", "")).casefold()


def _hot(el):
    """Hot cues de los pads A-H."""
    return [m for m in el.findall("POSITION_MARK") if 0 <= int(m.get("Num", -1)) < 8]


def parse(data: bytes):
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise ValueError("Este archivo está dañado o no es de rekordbox. Vuelve a exportar la colección.")
    if root.tag == "plist":
        raise ValueError("Este archivo es de iTunes. Hace falta el que crea rekordbox con «Exportar colección en formato xml».")
    tracks = root.findall("COLLECTION/TRACK")
    if root.tag != "DJ_PLAYLISTS" or not tracks:
        raise ValueError("Este archivo no es una colección de rekordbox. Expórtala desde rekordbox: Archivo, Exportar colección en formato xml.")
    product = root.find("PRODUCT")
    if product is not None and product.get("Name") in MINE:
        raise ValueError("Este es el archivo que crea este programa para rekordbox. Aquí hace falta el que exporta rekordbox.")
    if not any(t.find("TEMPO") is not None for t in tracks):
        raise ValueError("La exportación no incluye la cuadrícula de ritmo y al importarla se perdería. En rekordbox abre Preferencias, "
                         "Avanzado, Base de datos, marca «Exportar información de BeatGrid» (Export BeatGrid information) y vuelve a exportar.")
    return root, tracks


def _playlists(root, tracks):
    by_id = {t.get("TrackID"): i for i, t in enumerate(tracks)}
    by_place = {t.get("Location"): i for i, t in enumerate(tracks)}
    out = []

    def walk(node, path):
        for n in node.findall("NODE"):
            name = path + [n.get("Name", "")]
            if n.get("Type") == "1":
                index = by_place if n.get("KeyType") == "1" else by_id
                ids = [index[t.get("Key")] for t in n.findall("TRACK") if t.get("Key") in index]
                if ids:
                    out.append({"name": " / ".join(name), "tracks": ids})
            else:
                walk(n, name)

    for top in root.findall("PLAYLISTS/NODE"):
        walk(top, [])
    return out


def _problem(el):
    p = _place(el)
    if p is None:
        return "Es de streaming: no hay archivo que analizar"
    if el.find("TEMPO") is None:
        return "Sin analizar en rekordbox"
    try:
        return "" if p.exists() else "No encuentro el archivo"
    except OSError:
        return "No encuentro el archivo"


def _use(data, name, when):
    global _rev
    root, tracks = parse(data)
    rows = []
    for i, t in enumerate(tracks):
        rows.append({"i": i, "name": t.get("Name", "") or Path(unquote(t.get("Location", ""))).stem, "artist": t.get("Artist", ""),
                     "bpm": t.get("AverageBpm", ""), "duration": int(float(t.get("TotalTime") or 0)), "hot": len(_hot(t)), "problem": _problem(t)})
    with lock:
        for it in items.values():
            if it["state"] == "queued":
                it["state"] = "cancelled"
        items.clear()
        _rev += 1
        lib.clear()
        lib.update(root=root, tracks=tracks, rows=rows, lists=_playlists(root, tracks), copy=name, when=when)


def open_export(data: bytes):
    """Carga una exportación y guarda una copia intacta, si no estaba ya guardada."""
    parse(data)
    COPIES.mkdir(parents=True, exist_ok=True)
    mark = hashlib.sha256(data).digest()
    for old in sorted(COPIES.glob("*.xml")):
        if old.stat().st_size == len(data) and hashlib.sha256(old.read_bytes()).digest() == mark:
            _use(data, old.name, old.stat().st_mtime)
            return library()
    path = batch._free(COPIES / f"rekordbox {time.strftime('%Y-%m-%d %H.%M.%S')}.xml")
    tmp = path.with_suffix(".parte")
    tmp.write_bytes(data)
    if tmp.read_bytes() != data:
        raise ValueError("No se ha podido guardar la copia de seguridad. Comprueba el espacio del disco.")
    tmp.replace(path)
    _use(data, path.name, path.stat().st_mtime)
    return library()


def library():
    with lock:
        if not lib:
            return {"loaded": False, "copies": copies(), "result": str(RESULT)}
        return {"loaded": True, "copy": lib["copy"], "when": lib["when"], "tracks": lib["rows"], "lists": lib["lists"],
                "copies": copies(), "result": str(RESULT), "pads": [{"key": k, "name": n, "color": c} for k, n, c in cues.PADS]}


_counts: dict = {}


def copies():
    """Copias guardadas, de la más antigua a la más reciente."""
    out = []
    for p in sorted(COPIES.glob("*.xml"), key=lambda p: p.stat().st_mtime) if COPIES.exists() else []:
        st = p.stat()
        key = (p.name, st.st_size, st.st_mtime)
        if key not in _counts:
            try:
                _, tracks = parse(p.read_bytes())
                _counts[key] = (len(tracks), sum(bool(_hot(t)) for t in tracks))
            except (ValueError, OSError):
                continue
        out.append({"name": p.name, "when": st.st_mtime, "songs": _counts[key][0], "with": _counts[key][1]})
    return out


def _copy(name):
    p = COPIES / Path(str(name)).name
    if p.suffix != ".xml" or not p.exists():
        raise ValueError("Esa copia ya no está en la carpeta.")
    return p


def reopen(name):
    p = _copy(name)
    _use(p.read_bytes(), p.name, p.stat().st_mtime)
    return library()


# ---------- Encajar en la cuadrícula de rekordbox ----------

def beats(el, end):
    """Tiempos y posición en el compás (1-4) según la cuadrícula de rekordbox."""
    marks = sorted((float(t.get("Inizio")), float(t.get("Bpm")), int(t.get("Battito") or 1), int((t.get("Metro") or "4/4").split("/")[0] or 4))
                   for t in el.findall("TEMPO") if float(t.get("Bpm") or 0) > 0)
    times, pos = [], []
    for n, (start, bpm, beat, meter) in enumerate(marks):
        step = 60 / bpm
        stop = marks[n + 1][0] - step / 2 if n + 1 < len(marks) else end
        first = -int(max(0, start) / step + 1e-6) if n == 0 else 0
        k = np.arange(first, max(first, int(np.ceil((stop - start) / step))))
        times.append(start + k * step)
        pos.append((beat - 1 + k) % meter + 1)
    return (np.concatenate(times), np.concatenate(pos)) if times else (np.zeros(0), np.zeros(0, int))


def align(found, grid, el, end):
    """Lleva los puntos a los tiempos de rekordbox. -> (puntos, aviso)

    rekordbox y otros programas no empiezan a contar un MP3 en la misma muestra: hay hasta 50 ms de diferencia.
    """
    t, pos = beats(el, end)
    mine = np.asarray(grid["beats"])
    if len(t) < 8:
        return found, "Cuadrícula de rekordbox incompleta"
    near = lambda x: t[np.abs(t - np.asarray(x)[..., None]).argmin(-1)]
    ratio = float(np.median(np.diff(mine)) / np.median(np.diff(t)))
    ref = mine[analysis._positions(len(mine), grid["marks"]) == 0]      # sirve también si rekordbox cuenta a la mitad o al doble
    gap = near(ref) - ref
    shift = float(np.median(gap))
    solid = any(abs(ratio / r - 1) < 0.02 for r in (0.5, 1, 2)) and abs(shift) < 0.08 and np.mean(np.abs(gap - shift) < 0.03) > 0.8
    out, odd = [], 0
    for c in found:
        q = float(near(c["time"] + shift))
        ok = abs(q - c["time"] - shift) < 0.05 and abs(shift) < 0.08
        odd += not ok
        out.append({**c, "time": round(max(0.0, q if ok else c["time"]), 3)})
    if not solid or odd:
        return out, "La cuadrícula de rekordbox no encaja del todo: revísala en esta canción"
    first = pos[np.abs(t - (ref + shift)[:, None]).argmin(1)]
    if abs(ratio - 1) < 0.02 and np.mean(first == 1) < 0.5:
        return out, "rekordbox empieza a contar el compás en otro tiempo: escúchala antes de usarla"
    return out, ""


# ---------- Analizar ----------

def _touch(it, **kw):
    global _rev
    with lock:
        _rev += 1
        it.update(kw, rev=_rev)


def _stored(el, path):
    from . import server
    st = path.stat()
    key = hashlib.sha256(f"{_same(el)}|{st.st_size}|{st.st_mtime_ns}|{cues.ALGO}".encode()).hexdigest()[:24]
    return server.DATA / "hotcues" / f"{key}.json"


def _borrow_bars(grid, el, end):
    """Si el compás 1 no está claro, se usa el de rekordbox, que puede estar corregido a mano."""
    t, pos = beats(el, end)
    if len(t) < 8:
        return grid
    mine = np.asarray(grid["beats"])
    k = np.abs(t - mine[:, None]).argmin(1)
    ones = np.flatnonzero((pos[k] == 1) & (np.abs(t[k] - mine) < 0.08))
    if len(ones) < 4:
        return grid
    phase = int(np.bincount(ones % 4, minlength=4).argmax())
    return {**grid, "marks": [phase]} if np.mean(ones % 4 == phase) > 0.8 else grid


def _study(it, el):
    """Análisis de una canción, guardado para no repetirlo."""
    path = _place(el)
    note = _stored(el, path)
    tempo = hashlib.sha256(repr([sorted(t.items()) for t in el.findall("TEMPO")]).encode()).hexdigest()[:16]
    if note.exists():
        try:
            r = json.loads(note.read_text("utf-8"))
            if r["tempo"] in (None, tempo):
                return r
        except (ValueError, KeyError, OSError):
            pass
    _touch(it, message="Leyendo la canción", progress=0.03)
    from . import server
    work = server.DATA / "hotcues"
    work.mkdir(parents=True, exist_ok=True)
    native = audioio.to_native(path, work)
    try:
        x, sr = audioio.read(native)
    finally:
        (work / "decoded.wav").unlink(missing_ok=True)
    if len(x) < 20 * sr:
        raise ValueError("Es demasiado corta (mínimo 20 segundos).")
    if len(x) > 20 * 60 * sr:
        raise ValueError("Es demasiado larga (máximo 20 minutos): parece una sesión, no una canción.")
    _touch(it, message="Buscando compases", progress=0.08)
    grid = analysis.analyse(x, sr)
    borrowed = grid["bar_confidence"] < 0.8
    if borrowed:
        grid = _borrow_bars(grid, el, len(x) / sr)
    st = separation.separate(x, sr, "fast", lambda p, m: _touch(it, message="Localizando voz y ritmo", progress=round(0.15 + 0.75 * p, 3)))
    _touch(it, message="Eligiendo los puntos", progress=0.92)
    r = {"cues": cues.find(st, x, sr, grid), "grid": {k: grid[k] for k in ("beats", "marks", "bpm")},
         "duration": len(x) / sr, "tempo": tempo if borrowed else None}
    tmp = note.with_suffix(".parte")
    tmp.write_text(json.dumps(r), "utf-8")
    tmp.replace(note)
    return r


def _work(it, el):
    with lock:
        if it["state"] != "queued":
            return
        _touch(it, state="running", message="Abriendo", progress=0.01)
    try:
        r = _study(it, el)
        found, warn = align(r["cues"], r["grid"], el, r["duration"])
        _touch(it, state="done", progress=1, message="Lista", note=warn, cues=found, off=[])
    except Exception as e:
        traceback.print_exc()
        text = str(e) if isinstance(e, ValueError) else f"No se ha podido analizar: {type(e).__name__}"
        _touch(it, state="error", message=text[:200])


def start(ids):
    from . import server
    with lock:
        if not lib:
            raise ValueError("Primero carga la colección exportada de rekordbox.")
        for i in dict.fromkeys(int(i) for i in ids):
            if not 0 <= i < len(lib["tracks"]) or (items.get(i) or {}).get("state") in (*ACTIVE, "done"):
                continue
            el = lib["tracks"][i]
            it = items[i] = {"i": i, "state": "queued", "progress": 0, "message": "En cola", "note": "", "cues": [], "off": []}
            why = _problem(el)
            _touch(it, **({"state": "error", "message": why} if why else {}))
            if not why:
                server.worker.submit(lambda it=it, el=el: _work(it, el), 1)
    return state()


def cancel():
    with lock:
        for i in [i for i, it in items.items() if it["state"] == "queued"]:
            _touch(items[i], state="cancelled", message="Cancelada")
    return state()


def pending():
    return sum(it["state"] in ACTIVE for it in list(items.values()))


def state(since=0):
    with lock:
        return {"rev": _rev, "pending": pending(), "total": len(items), "done": sum(it["state"] == "done" for it in items.values()),
                "items": [it for it in items.values() if it["rev"] > since]}


def toggle(i, key, on):
    """Quita o devuelve un punto propuesto."""
    with lock:
        it = items.get(int(i))
        if not it or it["state"] != "done" or key not in PAD:
            raise ValueError("Esa canción ya no está en la lista.")
        _touch(it, off=sorted(set(it["off"]) - {key} if on else set(it["off"]) | {key}))
    return state()


def sound(i):
    with lock:
        if not lib or not 0 <= i < len(lib["tracks"]):
            return None
        p = _place(lib["tracks"][i])
    return p if p and p.is_file() and p.suffix.lower() in (".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".aif", ".aiff") else None


# ---------- Crear el archivo para rekordbox ----------

def _merge(el, new, keep):
    """Copia de la ficha con los hot cues nuevos. keep: conserva los que ya tenía y solo llena pads libres."""
    el = copy.deepcopy(el)
    old = _hot(el)
    if not keep:
        for m in old:
            el.remove(m)
        old = []
    taken, near = {int(m.get("Num")) for m in old}, [float(m.get("Start")) for m in old]
    for c in new:
        n = PAD[c["key"]]
        if n in taken or any(abs(c["time"] - s) < 1.0 for s in near):       # ese punto ya lo tiene marcado
            continue
        r, g, b = c["color"]
        ET.SubElement(el, "POSITION_MARK", {"Name": c["name"], "Type": "0", "Start": f"{c['time']:.3f}", "Num": str(n),
                                            "Red": str(r), "Green": str(g), "Blue": str(b)})
    return el


def _write(tracks, title):
    root = ET.Element("DJ_PLAYLISTS", {"Version": "1.0.0"})
    ET.SubElement(root, "PRODUCT", {"Name": MINE[0], "Version": "1.0.0", "Company": ""})
    col = ET.SubElement(root, "COLLECTION", {"Entries": str(len(tracks))})
    top = ET.SubElement(ET.SubElement(root, "PLAYLISTS"), "NODE", {"Type": "0", "Name": "ROOT", "Count": "1"})
    node = ET.SubElement(top, "NODE", {"Name": title, "Type": "1", "KeyType": "0", "Entries": str(len(tracks))})
    for t in tracks:
        t.tail = None
        col.append(t)
        ET.SubElement(node, "TRACK", {"Key": t.get("TrackID", "")})
    ET.indent(root)
    data = b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8") + b"\n"
    ET.fromstring(data)         # se comprueba antes de sustituir el anterior
    RESULT.parent.mkdir(parents=True, exist_ok=True)
    tmp = RESULT.with_suffix(".parte")
    tmp.write_bytes(data)
    tmp.replace(RESULT)
    return title


def _log():
    from . import server
    return server.DATA / "hotcues" / "escritas.json"


def _written():
    try:
        return set(json.loads(_log().read_text("utf-8")))
    except (OSError, ValueError):
        return set()


def save(ids, keep):
    """Escribe el XML con las canciones elegidas que ya están listas."""
    with lock:
        ready = [items[i] for i in dict.fromkeys(int(i) for i in ids) if (items.get(i) or {}).get("state") == "done"]
        out = []
        for it in ready:
            new = [c for c in it["cues"] if c["key"] not in it["off"]]
            el = _merge(lib["tracks"][it["i"]], new, keep)
            if [sorted(m.items()) for m in _hot(el)] != [sorted(m.items()) for m in _hot(lib["tracks"][it["i"]])]:
                out.append(el)
        if not out:
            raise ValueError("No hay hot cues nuevos que guardar en las canciones elegidas.")
        log = _log()
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(json.dumps(sorted(_written() | {_same(t) for t in out}), ensure_ascii=False), "utf-8")
        title = _write(out, f"Hot cues nuevos {time.strftime('%d-%m-%Y %H.%M')}")
    return {"path": str(RESULT), "playlist": title, "songs": len(out)}


def restore(name):
    """Escribe el XML que devuelve los hot cues de una copia a las canciones que han cambiado desde entonces."""
    p = _copy(name)
    _, old = parse(p.read_bytes())
    with lock:
        newer = lib and lib["when"] > p.stat().st_mtime
        now = {_same(t): t for t in lib["tracks"]} if newer else {}
        touched, marks = _written(), lambda t: sorted(repr(sorted(m.items())) for m in _hot(t))
        out, empty = [], []
        for t in old:
            current = now.get(_same(t))
            if _same(t) not in touched and (current is None or marks(current) == marks(t)):
                continue
            if current is not None:         # valoración, cuadrícula y demás, como están ahora
                el = copy.deepcopy(current)
                for m in _hot(el):
                    el.remove(m)
                for m in _hot(t):
                    el.append(copy.deepcopy(m))
            else:
                el = copy.deepcopy(t)
            out.append(el)
            if not _hot(t):
                empty.append(t.get("Name", ""))
        if not out:
            raise ValueError("Los hot cues de esa copia son los mismos que tienes ahora: no hay nada que devolver.")
        title = _write(out, f"Hot cues de antes {time.strftime('%d-%m-%Y %H.%M', time.localtime(p.stat().st_mtime))}")
    return {"path": str(RESULT), "playlist": title, "songs": len(out), "empty": empty}
