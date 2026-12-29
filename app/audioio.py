"""Lectura y escritura de audio sin remuestrear ni recomprimir."""
import subprocess
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parent.parent
FFMPEG = ROOT / "bin" / "ffmpeg.exe"

# Los archivos internos van a -6,02 dB (un bit exacto) para que los picos
# por encima de 0 dBFS, habituales al decodificar MP3, no se recorten.
HEADROOM = 0.5


def to_native(src: Path, folder: Path) -> Path:
    """Devuelve un archivo que libsndfile pueda leer (convierte M4A/AAC/etc. a WAV float)."""
    try:
        sf.info(str(src))
        return src
    except Exception:
        out = folder / "decoded.wav"
        r = subprocess.run(
            [str(FFMPEG), "-v", "error", "-y", "-i", str(src), "-vn", "-map", "0:a:0",
             "-c:a", "pcm_f32le", str(out)],
            capture_output=True, text=True, errors="replace")
        if r.returncode:
            raise ValueError("No se puede leer este archivo de audio.")
        return out


def read(path: Path):
    """-> (float32 [muestras, 2], frecuencia de muestreo)"""
    x, sr = sf.read(str(path), dtype="float32", always_2d=True)
    if x.shape[1] == 1:
        x = np.repeat(x, 2, axis=1)
    return x[:, :2], sr


def write_internal(path: Path, x, sr, bits=24):
    """Con bits=20 las pistas ocupan un 30 % menos: el error queda a -120 dB, muy por debajo del de la separación."""
    y = np.clip(x * HEADROOM, -1, 1 - 2 ** (1 - bits))
    if bits < 24:
        y = np.round(y * 2.0 ** (bits - 1)) / 2.0 ** (bits - 1)
    tmp = path.with_suffix(".parte")        # nunca se ve un archivo a medias
    sf.write(str(tmp), y, sr, format="FLAC", subtype="PCM_24")
    tmp.replace(path)


def read_internal(path: Path):
    x, sr = read(path)
    return x / HEADROOM, sr


FORMATS = {
    "wav24": ("wav", "WAV", "PCM_24"),
    "wav32": ("wav", "WAV", "FLOAT"),
    "flac": ("flac", "FLAC", "PCM_24"),
    "mp3": ("mp3", None, None),
}


def _mp3(path: Path, x, sr, title, bpm, report):
    """MP3 a 320 kbps constantes con LAME.

    Nivel 3: a 320 kbps da menos error medido que los niveles 0 a 2 y tarda la tercera parte.
    """
    rate = sr if sr in (32000, 44100, 48000) else 44100 if sr % 11025 == 0 else 48000
    cmd = [str(FFMPEG), "-v", "error", "-y", "-f", "f32le", "-ar", str(sr), "-ac", "2", "-i", "pipe:0",
           "-c:a", "libmp3lame", "-b:a", "320k", "-compression_level", "3", "-ar", str(rate), "-id3v2_version", "3"]
    for k, v in (("title", title), ("TBPM", bpm)):
        if v:
            cmd += ["-metadata", f"{k}={v}"]
    r = subprocess.Popen(cmd + ["-f", "mp3", str(path)], stdin=subprocess.PIPE, stderr=subprocess.PIPE,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        for i in range(0, len(x), 5 * sr):          # por trozos, para saber por dónde va
            r.stdin.write(np.ascontiguousarray(x[i:i + 5 * sr], "<f4").tobytes())
            report(min(1, (i + 5 * sr) / len(x)))
    except OSError:
        pass                                        # se ha cerrado antes de tiempo: lo explica su mensaje
    err = r.communicate()[1]
    if r.returncode:
        raise RuntimeError("No se ha podido crear el MP3: " + err.decode(errors="replace")[-200:])


def export(path: Path, x, sr, fmt: str, title: str | None = None, bpm=None, report=lambda p: None):
    """Escribe el archivo final. Devuelve la ganancia (dB) aplicada para no recortar."""
    _, container, subtype = FORMATS[fmt]
    gain = 1.0
    if subtype != "FLOAT":
        peak = float(np.abs(x).max()) if len(x) else 0.0
        if peak > 1.0:
            gain = (1 - 2 ** -20) / peak
            x = x * gain
        x = np.minimum(x, 1 - 2 ** -23)
    if fmt == "mp3":
        _mp3(path, x, sr, title, bpm, report)
        return round(20 * np.log10(gain), 6)
    with sf.SoundFile(str(path), "w", sr, x.shape[1], subtype, format=container) as f:
        if title:
            f.title = title
        f.write(x)
    return round(20 * np.log10(gain), 6)
