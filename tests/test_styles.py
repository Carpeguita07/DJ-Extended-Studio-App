"""Grid en situaciones típicas del urbano actual, con la respuesta correcta conocida.

Uso: test_styles.py [nombre ...]
"""
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import scipy.signal as ss
import soxr

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from app import analysis  # noqa: E402
from synth import tts  # noqa: E402

SR = 44100
f = lambda m: 440 * 2 ** ((m - 69) / 12)


def sounds(rng):
    t = np.arange(int(0.3 * SR)) / SR
    n = rng.normal(size=len(t))
    return {
        "kick": np.sin(2 * np.pi * (46 * t + 7 * (1 - np.exp(-t * 40)))) * np.exp(-t * 13),
        "snare": 0.6 * ss.lfilter([1, -0.6], 1, n) * np.exp(-t * 30) + 0.5 * np.sin(2 * np.pi * 200 * t) * np.exp(-t * 30),
        "clap": ss.lfilter([1, -0.8], 1, n) * np.exp(-t * 22) * 0.7,
        "hat": ss.lfilter([1, -0.97], 1, n) * np.exp(-t * 90) * 0.5,
    }


# (instrumento, posiciones en tiempos dentro del compás, nivel)
PATTERNS = {
    "reggaeton": [("kick", (0, 1, 2, 3), .8), ("snare", (.75, 1.5, 2.75, 3.5), .55), ("hat", np.arange(0, 4, .5), .2)],
    "dembow_rd": [("kick", (0, 1, 2, 3), .8), ("snare", (.75, 1.5, 1.75, 2.75, 3.5, 3.75), .5), ("hat", np.arange(0, 4, .25), .2)],
    "perreo_sin_bombo": [("snare", (.75, 1.5, 2.75, 3.5), .6), ("hat", np.arange(0, 4, .5), .2)],
    "trap": [("kick", (0, .75, 2.5), .8), ("clap", (2,), .7), ("hat", np.concatenate([np.arange(0, 3, .25), np.arange(3, 4, .125)]), .25)],
    "house": [("kick", (0, 1, 2, 3), .8), ("clap", (1, 3), .5), ("hat", (.5, 1.5, 2.5, 3.5), .35)],
    "afro": [("kick", (0, 1.5, 2, 3.5), .7), ("snare", (.75, 1.5, 3), .4), ("hat", np.arange(0, 4, .5), .2)],
    "break": [],
}


def section(style, bpm, bars, beats_last=4, drums=True):
    return dict(style=style, bpm=bpm, bars=bars, last=beats_last, drums=drums)


def build(sections, lead=0.3, pickup=False, seed=0, swing_ms=0):
    rng = np.random.default_rng(seed)
    s = sounds(rng)
    beats, downs, t = [], [], lead
    plan = []
    for sec in sections:
        p = 60 / sec["bpm"]
        for b in range(sec["bars"]):
            n = sec["last"] if b == sec["bars"] - 1 else 4
            downs.append(t)
            plan.append((t, p, n, sec, b))
            beats += [t + i * p for i in range(n)]
            t += n * p
    x = np.zeros(int((t + 1.5) * SR))

    def put(at, sig, g):
        i = int(round(at * SR))
        m = min(len(sig), len(x) - i)
        if i >= 0 and m > 0:
            x[i:i + m] += g * sig[:m]

    roots = [45, 41, 48, 43]
    for t0, p, n, sec, b in plan:
        style = sec["style"] if sec["drums"] else "break"
        for inst, pos, g in PATTERNS[style]:
            for q in pos:
                if q < n:
                    put(t0 + q * p + rng.normal() * swing_ms / 1000, s[inst], g * rng.uniform(.9, 1))
        tb = np.arange(int(n * p * .97 * SR)) / SR
        env = np.minimum(1, tb * 150) * np.minimum(1, (tb[-1] - tb) * 40)
        r = roots[b % 4]
        for m in (r + 12, r + 16 - (r == 45), r + 19):
            put(t0, ss.sawtooth(2 * np.pi * f(m) * tb) * env * np.exp(-tb * .5), .05)
        if style != "break":
            for q in ((0, .75, 1.5, 2, 2.75, 3.5) if style != "trap" else (0, 2.5)):
                if q < n:
                    k = int(p * (.6 if style != "trap" else 1.4) * SR)
                    put(t0 + q * p, np.tanh(2 * np.sin(2 * np.pi * f(r - 12) * tb[:k])) * np.exp(-tb[:k] * 3), .3)
        elif b % 2 == 0:  # melodía de guitarra en los cortes
            for q in np.arange(0, n, .5):
                k = int(.4 * SR)
                put(t0 + q * p, np.sin(2 * np.pi * f(r + 24 + int(q * 2) % 5) * np.arange(k) / SR) * np.exp(-np.arange(k) / SR * 8), .15)
    v, vsr = tts(Path(tempfile.gettempdir()) / "voz_prueba.wav")
    v = soxr.resample(v, vsr, SR) / np.abs(v).max()
    pos = 0 if pickup else int((lead + 12) * SR)
    while pos < len(x) - SR:
        m = min(len(v), len(x) - pos)
        x[pos:pos + m] += .35 * v[:m]
        pos += len(v) + 3 * SR
    x = np.tanh(1.6 * x / np.abs(x).max())  # máster fuerte y saturado, como los comerciales
    return np.repeat(x.astype(np.float32)[:, None], 2, 1), np.array(beats), np.array(downs)


S = section
CASES = {
    "reggaeton_92": dict(sections=[S("reggaeton", 92, 8, drums=False), S("reggaeton", 92, 24), S("reggaeton", 92, 4, drums=False), S("reggaeton", 92, 16)]),
    "reggaeton_humano": dict(sections=[S("reggaeton", 100, 48)], swing_ms=6),
    "perreo_sin_bombo_96": dict(sections=[S("perreo_sin_bombo", 96, 16), S("reggaeton", 96, 24)]),
    "dembow_rd_118": dict(sections=[S("dembow_rd", 118, 56)]),
    "dembow_rd_125": dict(sections=[S("dembow_rd", 125, 4, drums=False), S("dembow_rd", 125, 52)]),
    "trap_140": dict(sections=[S("trap", 140, 8, drums=False), S("trap", 140, 48)], double=True),
    "trap_lento_68": dict(sections=[S("trap", 136, 56)], double=True),
    "house_128": dict(sections=[S("house", 128, 56)]),
    "afro_105": dict(sections=[S("afro", 105, 48)]),
    "entra_con_voz": dict(sections=[S("reggaeton", 94, 8, drums=False), S("reggaeton", 94, 36)], lead=1.9, pickup=True),
    "cambio_de_beat": dict(sections=[S("reggaeton", 95, 32), S("trap", 140, 32)]),
    "cambio_a_dembow": dict(sections=[S("reggaeton", 90, 24), S("dembow_rd", 120, 32)]),
    "trap_a_reggaeton": dict(sections=[S("trap", 132, 24), S("reggaeton", 92, 32)]),
    "tres_beats": dict(sections=[S("reggaeton", 98, 20), S("house", 126, 24), S("trap", 144, 24)]),
    "final_corto_trap": dict(sections=[S("reggaeton", 95, 16), S("trap", 140, 16)]),
    "entrada_corta_trap": dict(sections=[S("trap", 144, 16), S("reggaeton", 94, 24)]),
    "corte_y_cambio": dict(sections=[S("reggaeton", 100, 24), S("trap", 75, 4, drums=False), S("trap", 150, 28)], loose=True),
    "compas_de_2": dict(sections=[S("reggaeton", 96, 20, beats_last=2), S("reggaeton", 96, 24)]),
}


def score(got_b, got_d, beats, downs):
    near = lambda a, b: np.abs(np.asarray(a)[None] - np.asarray(b)[:, None]).min(1)
    recall = (near(got_b, beats) < .015).mean()
    inside = got_b[(got_b > beats[0] - .1) & (got_b < beats[-1] + .1)]
    bars = (near(got_d, downs) < .015).mean()
    d_in = got_d[(got_d > beats[0] - .1) & (got_d < beats[-1] + .1)]
    prec = (near(downs, d_in) < .015).mean()
    return recall, len(inside) / len(beats), min(bars, prec)


def random_cases(n, seed):
    """Temas al azar, para no fiarse solo de los casos con los que se ajustó el análisis."""
    r = np.random.default_rng(seed)
    kinds = {"reggaeton": (84, 106), "dembow_rd": (110, 130), "perreo_sin_bombo": (86, 102), "trap": (126, 160), "house": (118, 130), "afro": (96, 114)}
    for i in range(n):
        ks = [str(r.choice(list(kinds)))]
        if i % 3 == 0:
            ks.append(str(r.choice([k for k in kinds if k != ks[0] and k != "perreo_sin_bombo"])))
        secs = []
        for k in ks:
            bpm = round(float(r.uniform(*kinds[k])) * 2) / 2
            if secs and abs(bpm / secs[-1]["bpm"] - 1) < .06:
                bpm = round(bpm * 1.2)
            if not secs and r.random() < .5:
                secs.append(section(k, bpm, int(r.choice([4, 8])), drums=False))
            secs.append(section(k, bpm, int(r.integers(5, 9)) * 4))
        tag = "+".join(f"{q['style'][:6]}{q['bpm']:g}" for q in secs if q["drums"])
        yield tag, dict(sections=secs, lead=float(r.uniform(0, 2)), pickup=bool(r.random() < .3), seed=i, swing_ms=float(r.choice([0, 3, 6])), double="trap" in ks)


if __name__ == "__main__":
    bad = 0
    if sys.argv[1:2] == ["--azar"]:
        CASES = dict(random_cases(int(sys.argv[2]), int(sys.argv[3])))
        sys.argv = sys.argv[:1]
    for name in sys.argv[1:] or CASES:
        c = dict(CASES[name])
        double = c.pop("double", False)
        loose = c.pop("loose", False)   # el corte sin batería puede leerse a tempo doble
        x, beats, downs = build(**c)
        t = time.time()
        g = analysis.analyse(x, SR)
        t = time.time() - t
        b, d = np.array(g["beats"]), analysis.bar_edges(g)[:-1]
        r, ratio, bars = score(b, d, beats, downs)
        if double and ratio < .7:  # a más de 160 se lee a mitad de tempo
            r, ratio, bars = score(b, d, beats[::2], downs)
            if bars < .9:
                bars = max(bars, (np.abs(d[None] - downs[:, None]).min(1) < .015)[::2].mean())
        ok = r > .97 and .97 < ratio < (1.15 if loose else 1.03) and bars > (.85 if loose else .95)
        bad += not ok
        print(f"{'OK ' if ok else 'MAL'} {name:20s} bpm {g['bpm']:8.3f} tiempos {r:4.0%} cantidad {ratio:4.2f} compases {bars:4.0%} "
              f"conf {g['beat_confidence']}/{g['bar_confidence']} const={g['constant']} {t:.1f}s", flush=True)
    print(f"{bad} fallos")
    sys.exit(bad)
