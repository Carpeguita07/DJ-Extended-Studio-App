"""Datos de la canción (portada, artista, género, álbum...) para que la extended los conserve, cada uno en su casilla.

Lo que no sirve para otra duración o es de otro programa (marcas de Serato o Traktor, duración, ganancia) no se copia.
"""
import os
import re
import struct
import subprocess
import uuid
from pathlib import Path

from .audioio import FFMPEG

KEEP = ("artist", "album_artist", "album", "genre", "date", "track", "disc", "composer", "publisher", "copyright", "comment", "grouping",
        "language", "TPE4", "TOPE", "TEXT", "TIT3")
# otros nombres de lo mismo, según el formato de la canción
SAME = {"albumartist": "album_artist", "year": "date", "tyer": "date", "label": "publisher", "organization": "publisher", "tracknumber": "track",
        "discnumber": "disc", "remixer": "TPE4", "mixartist": "TPE4", "lyricist": "TEXT", "description": "comment", "tit1": "grouping",
        "subtitle": "TIT3"}
NAMES = {k.lower(): k for k in ("title", *KEEP)} | SAME


def _run(args, **kw):
    return subprocess.run([str(FFMPEG), "-v", "error", "-y", *map(str, args)], capture_output=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **kw)


def _parse(text):
    """Formato ffmetadata: clave=valor, con \\ delante de los caracteres especiales."""
    out, key, cur, esc = [], None, "", False
    for c in text + "\n":
        if esc:
            cur, esc = cur + c, False
        elif c == "\\":
            esc = True
        elif c == "=" and key is None:
            key, cur = cur, ""
        elif c == "\n":
            if key is not None:
                out.append((key, cur))
            key, cur = None, ""
        else:
            cur += c
    return out


def read(src, name):
    """Datos de la canción `src`. Si le falta el artista o el título salen de su nombre, «Artista - Canción»."""
    got = {}
    try:
        r = _run(["-i", src, "-map", "0:a:0", "-c", "copy", "-f", "ffmetadata", "-"], timeout=60)
        for k, v in _parse(r.stdout.decode("utf-8", "replace").replace("\r\n", "\n")):
            k, v = NAMES.get(k.lower()), re.sub(r"[\x00-\x08\x0b-\x1f]", "", v).strip()
            if k and v:
                got.setdefault(k, v)
    except (OSError, subprocess.SubprocessError):
        pass
    who, dash, what = name.partition(" - ")
    if not dash:
        who, what = "", name
    got.setdefault("title", what.strip() or name)
    if who.strip():
        got.setdefault("artist", who.strip())
    return got


def _meta(d):
    return [q for k, v in d.items() if v for q in ("-metadata", f"{k}={v}")]


def _with_cover(src, args, out):
    """Ejecuta ffmpeg con la portada de `src`; si no tiene o no se puede copiar, sin ella."""
    pic = ["-map", "1:v:0", "-c:v", "copy", "-disposition:v:0", "attached_pic", "-metadata:s:v", "title=Album cover", "-metadata:s:v", "comment=Cover (front)"]
    covers = [pic] if _cover(src) else []
    for extra in [*covers, []]:
        r = _run([*args[0], *(["-i", src] if extra else []), "-map", "0:a:0", *extra, "-map_metadata", "-1", *args[1], out])
        if not r.returncode:
            return
    raise RuntimeError("No se han podido guardar los datos de la canción: " + r.stderr.decode(errors="replace")[-200:])


def _cover(src):
    """¿Lleva portada? Un vídeo no cuenta."""
    try:
        r = subprocess.run([str(FFMPEG), "-hide_banner", "-i", str(src)], capture_output=True, timeout=60,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return False
    first = next((l for l in r.stderr.decode(errors="replace").splitlines() if re.search(r"Stream #0:.*Video: ", l)), "")
    return bool(re.search(r"Video: (mjpeg|png)\b.*attached pic", first))


def id3(src, data):
    """Etiqueta ID3v2.3 completa, con la portada. Es la que mejor leen rekordbox y Serato."""
    tmp = Path(os.environ.get("TEMP") or ".") / f"{uuid.uuid4().hex}.mp3"
    try:
        _with_cover(src, (["-f", "lavfi", "-t", "0.1", "-i", "anullsrc=r=44100"],
                          ["-c:a", "libmp3lame", "-id3v2_version", "3", "-write_id3v1", "0", *_meta(data), "-f", "mp3"]), tmp)
        b = tmp.read_bytes()
    finally:
        tmp.unlink(missing_ok=True)
    return b[:_size(b)]


def _size(b):
    """Lo que ocupa la etiqueta del principio de un MP3."""
    if b[:3] != b"ID3":
        return 0
    return 10 + (b[6] << 21 | b[7] << 14 | b[8] << 7 | b[9]) + (10 if b[5] & 16 else 0)


def put(path, fmt, src, data):
    """Escribe los datos en un archivo ya creado, sin tocar su sonido."""
    path = Path(path)
    tmp = path.with_name(f"~{uuid.uuid4().hex}{path.suffix}")
    try:
        if fmt == "flac":
            own = {"TBPM": "BPM", "TKEY": "INITIALKEY", "publisher": "LABEL", "TPE4": "REMIXER", "TEXT": "LYRICIST", "TIT3": "SUBTITLE", "TOPE": "ORIGINALARTIST"}
            _with_cover(src, (["-i", path], ["-c:a", "copy", *_meta({own.get(k, k): v for k, v in data.items()}), "-f", "flac"]), tmp)
        else:
            tag, b = id3(src, data), path.read_bytes()
            if fmt == "mp3":
                tmp.write_bytes(tag + b[_size(b):])
            else:                       # WAV: la etiqueta va en un bloque propio, al final
                b += b"\0" * (len(b) % 2) + b"id3 " + struct.pack("<I", len(tag)) + tag + b"\0" * (len(tag) % 2)
                tmp.write_bytes(b[:4] + struct.pack("<I", len(b) - 8) + b[8:])
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def extended(src, name, bpm=None, key=None):
    """Datos de la extended de una canción."""
    d = read(src, name)
    return {**d, "title": f"{d['title']} (Extended)", "TBPM": f"{bpm:g}" if bpm else "", "TKEY": key or ""}
