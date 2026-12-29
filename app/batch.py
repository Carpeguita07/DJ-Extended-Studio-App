"""Varias canciones seguidas, sin tener que estar delante.

Cada canción pasa por análisis y separación (de una en una) y, mientras se separa la
siguiente, se monta su extended y se guardan los archivos en la carpeta de Música.
"""
import ctypes
import os
import re
import shutil
import threading
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import analysis, audioio, extend

LOW_DISK = 3 * 2 ** 30


def _music():
    """Carpeta Música del usuario, aunque la haya movido a otro sitio."""
    if os.environ.get("EXTENDED_OUT"):
        return Path(os.environ["EXTENDED_OUT"])
    try:
        guid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID("4BD8D571-6D19-48D3-BE97-422220080E43").bytes_le)
        path = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(path)) == 0:
            return _named(Path(path.value))
    except (AttributeError, OSError):
        pass
    return _named(Path.home() / "Music")


def _named(music):
    """Si ya hay archivos en la carpeta con el nombre antiguo se sigue usando: rekordbox los busca ahí."""
    old = music / "Extended Studio"
    try:
        used = old.is_dir() and any(old.iterdir())
    except OSError:
        used = False
    return old if used else music / "DJ Studio Extended"


OUT = _music()
items: list[dict] = []
lock = threading.Lock()
ACTIVE = ("queued", "running")


def clean(o):
    """Comprueba las opciones que llegan de la página."""
    r = {"extended": bool(o["extended"]), "stems": bool(o["stems"]), "keep": bool(o.get("keep")),
         "quality": o["quality"], "fmt": o["fmt"], "intro_style": o["intro_style"], "outro_style": o["outro_style"],
         "intro_bars": int(o["intro_bars"]), "outro_bars": int(o["outro_bars"]), "mix_bars": int(o["mix_bars"])}
    if not (r["extended"] or r["stems"]) or r["quality"] not in ("fast", "high", "max") or r["fmt"] not in audioio.FORMATS \
            or r["intro_style"] not in extend.INTRO_STYLES or r["outro_style"] not in extend.OUTRO_STYLES:
        raise ValueError
    return r


def state():
    with lock:
        return {"folder": str(OUT), "items": [{k: v for k, v in i.items() if k != "options"} for i in items]}


def pending():
    return sum(i["state"] in ACTIVE for i in list(items))


def owns(pid):
    return any(i["id"] == pid and i["state"] in ACTIVE for i in list(items))


def add(meta, options):
    from . import server
    item = {"id": meta["id"], "name": meta["name"], "state": "queued", "progress": 0, "message": "En cola",
            "note": "", "kept": True, "options": options}
    with lock:
        items.append(item)
    server.worker.submit(lambda: _heavy(item), 1)
    return {"id": meta["id"]}


def cancel():
    """Quita lo que aún no ha empezado; la canción en curso termina."""
    with lock:
        gone = [i for i in items if i["state"] == "queued"]
        for i in gone:
            i.update(state="cancelled", message="Cancelada")
    for i in gone:
        _drop(i)
    return state()


def clear():
    with lock:
        items[:] = [i for i in items if i["state"] in ACTIVE]
    return state()


def _drop(item):
    from . import server
    with server.lock:
        if server._cache.get("pid") == item["id"]:
            server._cache.clear()
        shutil.rmtree(server.DATA / item["id"], ignore_errors=True)
    item["kept"] = False


def _fail(item, e):
    traceback.print_exc()
    item.update(state="error", message=(str(e) if isinstance(e, ValueError) else f"No se ha podido completar: {type(e).__name__}: {e}")[:300])


def _heavy(item):
    from . import server
    with lock:
        if item["state"] != "queued":
            return
        item.update(state="running", message="Analizando BPM y compases", progress=0.02)
    pid, o = item["id"], item["options"]
    try:
        if shutil.disk_usage(server.DATA).free < LOW_DISK:
            raise ValueError("Queda poco espacio en el disco (hacen falta al menos 3 GB libres).")
        g = analysis.analyse(*server.source(pid))
        server.update(pid, grid=g, auto_grid=g)
        if o["extended"] and (g["bar_confidence"] < .8 or g["free"] or g["beat_confidence"] < .7):
            item["note"] = "Compases dudosos: escúchala antes de usarla"
        server.split(pid, o["quality"], lambda p, m: item.update(progress=round(0.08 + 0.8 * p, 4), message=m))
        item.update(progress=0.88, message="Esperando para guardar")
        server.montage.submit(_finish, item)
    except Exception as e:
        _fail(item, e)


def _free(path):
    """No pisa archivos de otra vez: añade (2), (3)..."""
    k, p = 2, path
    while p.exists():
        p = path.with_name(f"{path.stem} ({k}){path.suffix}")
        k += 1
    return p


def _finish(item):
    from . import server
    pid, o = item["id"], item["options"]
    try:
        f, meta, ext = server.folder(pid), server.load(pid), audioio.FORMATS[o["fmt"]][0]
        base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", meta["name"]).strip(". ") or "Canción"
        OUT.mkdir(parents=True, exist_ok=True)
        if o["extended"]:
            item.update(progress=0.9, message="Montando la extended")
            server.assemble(pid, {k: o[k] for k in ("intro_style", "intro_bars", "outro_style", "outro_bars", "mix_bars")})
            x, sr = audioio.read(f / "extended.wav")
            bpm = meta["grid"]["bpm"]
            _write(_free(OUT / f"{base} (Extended) {bpm:g} BPM.{ext}"), x, sr, o["fmt"], f"{meta['name']} (Extended)", bpm)
        if o["stems"]:
            d = _free(OUT / f"{base} (Pistas)")
            d.mkdir()
            item.update(progress=0.95, message="Guardando las pistas")

            def save(kv):
                x, sr = audioio.read_internal(server.ensure(pid, f"{kv[0]}.flac"))
                _write(d / f"{base} ({kv[1]}).{ext}", x, sr, o["fmt"], f"{meta['name']} ({kv[1]})")

            with ThreadPoolExecutor(3) as pool:     # el MP3 en máxima calidad es lento: varios a la vez
                list(pool.map(save, server.STEMS.items()))
        # Las dudosas se conservan siempre, para poder corregirlas
        if not o["keep"] and not item["note"]:
            _drop(item)
        else:
            server.update(pid, saved=o["keep"], exported=True)
            server.tidy.submit(lambda: server.shrink(pid))
        item.update(state="done", progress=1, message="Lista")
    except Exception as e:
        _fail(item, e)


def _write(path, x, sr, fmt, title, bpm=None):
    """Solo aparece en la carpeta cuando está entero."""
    tmp = path.with_name(f"~{uuid.uuid4().hex}{path.suffix}")
    try:
        audioio.export(tmp, x, sr, fmt, title, bpm)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
