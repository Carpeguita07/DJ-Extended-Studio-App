"""Lo que se descarga: siempre en la carpeta de Música, cada cosa en su sitio.

    DJ Studio Extended / Extended / Canción (Extended) 100 BPM.mp3
    DJ Studio Extended / Pistas separadas / Canción / Canción (Voz).mp3

El programa no se queda ninguna copia de lo descargado.
"""
import ctypes
import os
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import audioio, tags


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
EXTENDED, STEMS = OUT / "Extended", OUT / "Pistas separadas"
lock = threading.Lock()


def safe(name):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(". ")[:120].strip(". ") or "Canción"


def free(path):
    """No pisa archivos ajenos: añade (2), (3)..."""
    k, p = 2, path
    while p.exists():
        p = path.with_name(f"{path.stem} ({k}){path.suffix}")
        k += 1
    return p


def mark(meta, what):
    """Identifica el contenido: si no ha cambiado, no hay que volver a escribirlo."""
    if what == "extended":
        key = (meta.get("key") or {}).get("camelot")
        return f"{meta['extended']['version']}_{meta['grid']['bpm']:g}" + (f"_{key}" if key else "") + "_datos"
    return f"{meta['separated']}_{meta.get('split_at', 0)}"


def saved(meta, what, fmt):
    """Ruta de lo ya descargado, si sigue en la carpeta y es lo de ahora."""
    f = (meta.get("files") or {}).get(f"{what}|{fmt}")
    return Path(f["path"]) if f and f["mark"] == mark(meta, what) and Path(f["path"]).is_file() else None


def write(pid, what, fmt, report=lambda p: None):
    """Deja en la carpeta la extended o una pista. -> (ruta, "nueva" | "igual" | "cambiada")"""
    from . import server
    meta = server.load(pid)
    done = saved(meta, what, fmt)
    if done:
        return done, "igual"
    base, ext = safe(meta["name"]), audioio.FORMATS[fmt][0]
    if what == "extended":
        bpm, key = meta["grid"]["bpm"], (meta.get("key") or {}).get("camelot")
        path, title = EXTENDED / f"{base} (Extended) {bpm:g} BPM.{ext}", f"{meta['name']} (Extended)"
        x, sr = audioio.read(server.ensure(pid, "extended.wav"))
    else:
        bpm, key, label = None, None, server.STEMS[what]
        path, title = STEMS / base / f"{base} ({label}).{ext}", f"{meta['name']} ({label})"
        x, sr = audioio.read_internal(server.ensure(pid, f"{what}.flac"))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"~{uuid.uuid4().hex}.{ext}")
    try:
        audioio.export(tmp, x, sr, fmt, title, bpm, report, plain=what == "extended", key=key)
        if what == "extended":
            src = server.folder(pid) / meta["file"]
            tags.put(tmp, fmt, src, tags.extended(src, meta["name"], bpm, key))
        with lock:
            before = (server.load(pid).get("files") or {}).get(f"{what}|{fmt}")
            old = Path(before["path"]) if before else None
            mine = bool(old and old.parent == path.parent and old.exists()
                        and re.fullmatch(re.escape(path.stem) + r"( \(\d+\))?" + re.escape(path.suffix), old.name))
            try:
                path = old if mine else free(path)
                tmp.replace(path)           # solo sustituye lo que escribió esta misma canción
                how = "cambiada" if mine else "nueva"
            except PermissionError:         # está abierta en otro programa
                path, how = free(path), "nueva"
                tmp.replace(path)
            now = server.load(pid)
            server.update(pid, exported=True, files={**(now.get("files") or {}), f"{what}|{fmt}": {"path": str(path), "mark": mark(meta, what)}})
        return path, how
    finally:
        tmp.unlink(missing_ok=True)


def write_stems(pid, fmt, report=lambda p: None):
    from . import server
    got = dict.fromkeys(server.STEMS, 0.0)

    def one(k):
        def tell(p):
            got[k] = p
            report(sum(got.values()) / len(got))
        r = write(pid, k, fmt, tell)
        tell(1)
        return r

    with ThreadPoolExecutor(3) as pool:     # el MP3 en máxima calidad es lento: varios a la vez
        return list(pool.map(one, server.STEMS))
