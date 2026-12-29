"""Cómo le gustan los extended a quien usa el programa. Se aplica a cada canción nueva."""
import json
import os
import threading
from pathlib import Path

from . import audioio, extend

FILE = Path(os.environ.get("EXTENDED_SETTINGS") or Path(__file__).resolve().parent.parent / "data" / "ajustes.json")
BARS = (4, 8, 16, 32)
# 0 en las longitudes y "" en la calidad: que lo decida el programa
CHOICES = {
    "intro_style": extend.INTRO_STYLES, "intro_bars": BARS, "inst_len": (0, 2, 4, 8, 16),
    "outro_style": extend.OUTRO_STYLES, "outro_bars": BARS, "voice_len": (0, 4, 8, 16),
    "mix_bars": (0, 2, 4, 8), "quality": ("", "fast", "high", "max"), "fmt": ("mp3", "flac", "wav24"),
}
DEFAULTS = {"intro_style": "instrumental", "intro_bars": 16, "inst_len": 0, "outro_style": "acapella", "outro_bars": 16,
            "voice_len": 0, "mix_bars": extend.MIX_BARS, "quality": "", "fmt": "mp3"}
lock = threading.Lock()


def _valid(d):
    return {k: v for k, v in d.items() if k in CHOICES and any(v == c and type(v) is type(c) for c in CHOICES[k])}


def get():
    try:
        return {**DEFAULTS, **_valid(json.loads(FILE.read_text("utf-8")))}
    except (OSError, ValueError, AttributeError):
        return dict(DEFAULTS)


def put(new):
    if not isinstance(new, dict) or len(_valid(new)) != len(new):
        raise ValueError("Ajuste no válido")
    with lock:
        r = {**get(), **new}
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(r, ensure_ascii=False), "utf-8")
        tmp.replace(FILE)
    return r


def reset():
    FILE.unlink(missing_ok=True)
    return get()


def propose(stems, mix, sr, grid):
    """Propuesta automática para una canción, con las preferencias guardadas."""
    s = get()
    r = extend.suggest(stems, mix, sr, grid, s["intro_bars"], s["outro_bars"], s["inst_len"], s["voice_len"])
    return {**r, **{k: s[k] for k in ("intro_style", "outro_style", "mix_bars")}}
