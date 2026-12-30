"""Varias canciones a la vez, en dos pasos.

1. Se analizan todas y quedan listas para revisar su BPM y su cuadrícula como una canción suelta.
2. Al dar la orden se separan de una en una y, mientras se separa la siguiente, se monta la
   extended y se guarda lo pedido en la carpeta de Música.

Las canciones siguen abiertas hasta cerrar el programa, para poder retocarlas.
"""
import shutil
import threading
import traceback

from . import analysis, audioio, extend, exports

LOW_DISK = 3 * 2 ** 30
ACTIVE = ("queued", "running")
RANK = {"fast": 0, "high": 1, "max": 2}
items: list[dict] = []
lock = threading.RLock()


def clean(o):
    """Comprueba las opciones que llegan de la página."""
    r = {k: bool(o.get(k)) for k in ("extended", "stems", "cues", "review", "keep")}
    r.update(quality=o["quality"], fmt=o["fmt"])
    if not (r["extended"] or r["stems"] or r["cues"]) or r["quality"] not in RANK or r["fmt"] not in audioio.FORMATS:
        raise ValueError
    return r


def state():
    with lock:
        return {"folder": str(exports.OUT), "items": [{k: v for k, v in i.items() if k != "options"} for i in items]}


def pending():
    return sum(i["state"] in ACTIVE for i in list(items))


def owns(pid):
    return any(i["id"] == pid and i["state"] in ACTIVE for i in list(items))


def has(pid):
    return any(i["id"] == pid for i in list(items))


def touched(pid, bpm):
    """Se ha corregido el BPM o la cuadrícula a mano."""
    for i in list(items):
        if i["id"] == pid:
            i.update(bpm=bpm, note="", known=False)


def keyed(pid, key):
    for i in list(items):
        if i["id"] == pid:
            i.update(key=key and key["camelot"])


def _missing():
    """Quita de la lista las canciones que se han eliminado desde otro sitio."""
    from . import server
    items[:] = [i for i in items if (server.DATA / i["id"] / "meta.json").exists()]


def add(meta, options):
    from . import server
    item = {"id": meta["id"], "name": meta["name"], "stage": "analysis", "state": "queued", "progress": 0, "message": "Esperando",
            "note": "", "bpm": None, "key": None, "options": options}
    with lock:
        items.append(item)
    server.worker.submit(lambda: _analyse(item), 1)
    return {"id": meta["id"]}


def start(ids, options):
    """Pone en marcha las elegidas, con el BPM y la cuadrícula que tengan ahora."""
    from . import server
    with lock:
        _missing()
        for i in items:
            if i["id"] in ids and i["state"] not in ACTIVE and i["bpm"]:
                i.update(stage="make", state="queued", progress=0, message="En cola", options=options)
                server.worker.submit(lambda i=i: _make(i), 2)
    return state()


def cancel():
    """Para lo que aún no ha empezado; la canción en curso termina."""
    with lock:
        gone = [i for i in items if i["state"] == "queued" and i["stage"] == "analysis"]
        for i in items:
            if i["state"] == "queued" and i["stage"] == "make":
                i.update(state="ready", message="Sin empezar")
        items[:] = [i for i in items if i not in gone]
    for i in gone:
        i["state"] = "cancelled"
        _drop(i)
    return state()


def remove(ids):
    """Quita canciones de la lista. Las que no se han guardado en el programa se borran de él."""
    from . import server
    with lock:
        gone = [i for i in items if i["id"] in ids and i["state"] not in ACTIVE]
        gone = [i for i in gone if (server.jobs.get(i["id"]) or {}).get("state") not in ACTIVE]
        items[:] = [i for i in items if i not in gone]
    for i in gone:
        try:
            if not server.load(i["id"])["saved"]:
                _drop(i)
        except (server.HTTPException, OSError, ValueError):
            pass
    return state()


def _drop(item):
    from . import server
    with server.lock:
        if server._cache.get("pid") == item["id"]:
            server._cache.clear()
        shutil.rmtree(server.DATA / item["id"], ignore_errors=True)


def _fail(item, e):
    traceback.print_exc()
    item.update(state="error", message=(str(e) if isinstance(e, ValueError) else f"No se ha podido completar: {type(e).__name__}: {e}")[:300])


def _doubt(g):
    return g["bar_confidence"] < .8 or g["free"] or g["beat_confidence"] < .7


def _analyse(item):
    from . import server
    with lock:
        if item["state"] != "queued":
            return
        item.update(state="running", message="Buscando BPM y compases", progress=0.1)
    pid = item["id"]
    try:
        if shutil.disk_usage(server.DATA).free < LOW_DISK:
            raise ValueError("Queda poco espacio en el disco (hacen falta al menos 3 GB libres).")
        meta = server.load(pid)
        g, known = meta["grid"], bool(meta["grid"])
        if not known:
            x, sr = server.source(pid)
            g = analysis.analyse(x, sr)
        item.update(message="Buscando la tonalidad", progress=0.8)
        keyed(pid, meta.get("key") or server.find_key(pid, *(() if known else (x, sr))))
        if not known:
            server.update(pid, grid=g, auto_grid=g)
        checked = known and g != meta["auto_grid"]              # ya la corregiste: no hay nada que avisar
        item.update(bpm=g["bpm"], note="Recuperada con tus cambios" if checked else "Compases dudosos: revísala" if _doubt(g) else "Ya analizada" if known else "", known=known)
        with lock:
            if item["options"]["review"]:
                item.update(state="ready", progress=1, message="Lista para revisar")
            else:
                item.update(stage="make", state="queued", progress=0, message="En cola")
                server.worker.submit(lambda: _make(item), 2)
    except Exception as e:
        _fail(item, e)


def _make(item):
    from . import server
    with lock:
        if item["state"] != "queued":
            return
        item.update(state="running", message="Preparando", progress=0.02)
    pid, o = item["id"], item["options"]
    try:
        if shutil.disk_usage(server.DATA).free < LOW_DISK:
            raise ValueError("Queda poco espacio en el disco (hacen falta al menos 3 GB libres).")
        meta = server.load(pid)
        report = lambda p, m: item.update(progress=round(0.02 + 0.85 * p, 4), message=m)
        if o["extended"] or o["stems"]:
            if not meta["separated"] or RANK[meta["separated"]] < RANK[o["quality"]]:
                server.split(pid, o["quality"], report)
        elif not meta.get("hot"):
            server.mark_cues(pid, report)
        item.update(progress=0.88, message="Esperando para guardar")
        server.montage.submit(_finish, item)
    except Exception as e:
        _fail(item, e)


def _finish(item):
    from . import server
    pid, o = item["id"], item["options"]
    try:
        meta = server.load(pid)
        if o["extended"]:
            ext, made = meta["extended"], (meta["extended"] or {}).get("made") or {}
            if not ext or ext.get("algo") != extend.ALGO or made.get("grid") != meta["grid"] or made.get("params") != meta["params"]:
                item.update(progress=0.9, message="Montando la extended")
                server.assemble(pid, meta["params"] or {})
            item.update(progress=0.94, message="Guardando la extended")
            exports.write(pid, "extended", o["fmt"])
        if o["stems"]:
            item.update(progress=0.96, message="Guardando las pistas")
            exports.write_stems(pid, o["fmt"])
        if o["keep"]:
            server.update(pid, saved=True)
            server.tidy.submit(lambda: server.shrink(pid))
        with server.lock:                   # con muchas canciones, lo que se puede rehacer ocuparía demasiado
            for n in server.DERIVED[1:]:
                try:
                    (server.folder(pid) / n).unlink(missing_ok=True)
                except OSError:
                    pass
        item.update(state="done", progress=1, message="Lista")
    except Exception as e:
        _fail(item, e)
