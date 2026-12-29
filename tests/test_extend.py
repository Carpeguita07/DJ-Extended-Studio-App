"""El original debe salir intacto y los empalmes deben caer en el grid."""
import itertools
import sys
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from app import audioio, extend  # noqa: E402
from synth import make, tts  # noqa: E402

SR, BPM, OFF, BARS = 44100, 95, 0.3, 48
x, st, beats = make(BPM, OFF, BARS, voice=tts(Path(tempfile.gettempdir()) / "voz_prueba.wav"))
x = np.round(x * 32768).clip(-32768, 32767).astype(np.int16).astype(np.float32) / 32768  # como un WAV de 16 bits
st["instrumental"] = x - st["vocals"]
grid = {"bpm": BPM, "constant": True, "marks": [0], "beats": list(beats)}
s = extend.suggest(st, x, SR, grid)
print({k: v for k, v in s.items() if k != "vocal_bars"})
bar = 240 / BPM
assert s["entry"] == 0 and 44 <= s["exit"] <= 48
assert not any(s["vocal_bars"][s["inst_src"]:s["inst_src"] + s["inst_len"]]), "la fuente de la intro tiene voz"
assert np.mean(s["vocal_bars"][s["voice_src"]:s["voice_src"] + s["voice_len"]]) > 0.5, "la fuente de voz esta vacia"

tmp = Path(tempfile.mkdtemp())
for intro, outro in itertools.product(extend.INTRO_STYLES, extend.OUTRO_STYLES):
    p = dict(s, auto_exit=s["exit"], intro_style=intro, outro_style=outro, mix_bars=0)
    y, info = extend.render(x, st, SR, grid, p)
    assert np.isfinite(y).all() and np.abs(y).max() <= 1.0, (intro, outro, np.abs(y).max())
    o = info["original"]
    guard = int(0.012 * SR) + 1 if outro != "ninguna" else 0
    n = o["length"] - guard
    assert np.array_equal(y[o["out_start"]:o["out_start"] + n], x[o["src_start"]:o["src_start"] + n]), (intro, outro)
    if intro != "ninguna":
        assert abs(o["out_start"] - s["intro_bars"] * bar * SR) <= 1, "la entrada no cae en compas"
        k = y[:int(s["intro_bars"] * bar * SR)]
        per_bar = [np.sqrt((k[int(i * bar * SR):int((i + 1) * bar * SR)] ** 2).mean()) for i in range(s["intro_bars"])]
        assert min(per_bar) > 0.01, "hay un compas mudo en la intro"
    if outro != "ninguna":
        want = o["out_start"] + (s["exit"] - s["entry"]) * bar * SR if intro != "ninguna" else (OFF + s["exit"] * bar) * SR
        assert abs(info["sections"][-1]["start"] * SR - want) <= 2
    for fmt in ("wav24", "flac", "wav32"):
        if (intro, outro) != ("instrumental", "acapella"):
            continue
        f = tmp / f"t.{audioio.FORMATS[fmt][0]}"
        g = audioio.export(f, y, SR, fmt, "prueba")
        z = sf.read(f, dtype="float32")[0]
        assert g == 0 and np.array_equal(z[o["out_start"]:o["out_start"] + n], x[o["src_start"]:o["src_start"] + n]), fmt
        print(f"{fmt}: original identico bit a bit tras exportar")
print("24 combinaciones: original identico muestra a muestra, entradas en compas, sin recorte")

# Uniones suaves: fuera de las zonas de transición el original no cambia y nada se sale de rango
for mb, intro, outro in itertools.product((2, 4, 8), extend.INTRO_STYLES, extend.OUTRO_STYLES):
    y, info = extend.render(x, st, SR, grid, dict(s, auto_exit=s["exit"], intro_style=intro, outro_style=outro, mix_bars=mb))
    o = info["original"]
    lo, hi = o["out_start"] + int((max(4, mb) / 4 + mb / 2 + 0.1) * bar * SR), o["out_start"] + o["length"] - int(0.6 * bar * SR)
    d = o["src_start"] - o["out_start"]
    assert np.isfinite(y).all() and np.abs(y).max() <= 1.0 and np.array_equal(y[lo:hi], x[lo + d:hi + d]), (mb, intro, outro)
    if intro != "ninguna":
        assert abs(o["out_start"] - s["intro_bars"] * bar * SR) <= 1
print("72 combinaciones con union suave: original identico entre transiciones, sin recorte")

# Cambio de beat: intro al tempo del principio y outro al del final
from test_styles import build, section  # noqa: E402
x, B, D = build([section("reggaeton", 95, 16), section("trap", 140, 24)])
lp = np.repeat(x.mean(1, keepdims=True), 2, 1)
st = {"vocals": x * 0.2, "drums": x * 0.4, "bass": x * 0.2, "other": x * 0.2}
st["instrumental"] = x - st["vocals"]
grid = {"bpm": 140, "constant": False, "marks": [0], "beats": list(B)}
s = extend.suggest(st, x, SR, grid)
for style, src in (("instrumental", "out_src"), ("acapella", "voice_src")):
    y, info = extend.render(x, st, SR, grid, dict(s, auto_exit=s["exit"], outro_style=style))
    bars = {k["kind"]: (k["end"] - k["start"]) / k["bars"] for k in info["sections"]}
    print(style, "compas intro", round(bars["intro"], 4), "outro", round(info["sections"][-1]["bar"], 4), "| fuente", s[src])
    assert abs(bars["intro"] - 240 / 95) < 1e-3 and abs(info["sections"][-1]["bar"] - 240 / 140) < 1e-3 and s[src] >= 16
