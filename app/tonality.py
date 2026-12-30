"""Tonalidad de la canción, en la notación de la rueda Camelot (8A, 5B...).

Votan tres métodos que se equivocan por motivos distintos:
1. `red`: Keysh, una red neuronal entrenada con música etiquetada (app/keysh, con su licencia).
2. `notas`: cuánto suena cada nota en toda la canción, comparado con el perfil de cada tonalidad.
3. `acordes`: qué acordes suenan y en qué tonalidad encajan.
Manda la red, que es la que más acierta. Si los tres coinciden, la tonalidad se da por segura.
"""
from pathlib import Path

import numpy as np
import scipy.ndimage as nd
import soxr

SR = 22050
MODEL = Path(__file__).resolve().parent / "keysh" / "keysh-162k.onnx"
NAMES = ["Do", "Re♭", "Re", "Mi♭", "Mi", "Fa", "Fa♯", "Sol", "La♭", "La", "Si♭", "Si"]
# índice de tonalidad: 0-11 mayores (Do a Si), 12-23 menores
CAMELOT = [f"{(7 * k + 7) % 12 + 1}B" for k in range(12)] + [f"{(7 * (k + 3) + 7) % 12 + 1}A" for k in range(12)]
_net = None

# Peso de cada nota en una tonalidad (Krumhansl y Kessler, 1982)
MAJOR = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
MINOR = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]
# Peso de cada acorde: {semitonos sobre la tónica: (si es mayor, si es menor)}
IN_MAJOR = {0: (1, 0), 2: (0, .5), 4: (0, .4), 5: (.75, .1), 7: (.75, 0), 9: (0, .6), 10: (.2, 0)}
IN_MINOR = {0: (0, 1), 1: (.2, 0), 3: (.5, 0), 5: (.1, .7), 7: (.5, .5), 8: (.65, 0), 10: (.65, 0)}


def describe(i):
    return f"{NAMES[i % 12]} {'menor' if i >= 12 else 'mayor'}"


def friends(camelot):
    """Tonalidades con las que mezcla bien: un paso a cada lado de la rueda y la relativa."""
    n, side = int(camelot[:-1]), camelot[-1]
    return [f"{(n - 2) % 12 + 1}{side}", f"{n % 12 + 1}{side}", f"{n}{'A' if side == 'B' else 'B'}"]


def _softmax(z):
    e = np.exp(z - z.max())
    return e / e.sum()


# ---------- 1. Red neuronal ----------

def _excerpts(y):
    """Los trozos con los que se entrenó Keysh: principio, final y dos del centro, 30 s cada uno."""
    loud = np.flatnonzero(np.abs(y) > 1e-3)
    y = y[loud[0]:loud[-1] + 1] if len(loud) else y
    n, w = len(y), 30 * SR
    if n <= 2 * w:
        return [y]
    spans = [(0, w), (n - w, n)] + [(int(c - w / 2), int(c + w / 2)) for c in (w + (n - 2 * w) * i / 3 for i in (1, 2))]
    out = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1]:
            out[-1][1] = max(b, out[-1][1])
        else:
            out.append([a, b])
    return [y[a:b] for a, b in out]


def _network(y):
    global _net
    import librosa
    import onnxruntime as ort
    if _net is None:
        o = ort.SessionOptions()
        o.intra_op_num_threads = 1
        _net = ort.InferenceSession(MODEL.read_bytes(), o, providers=["CPUExecutionProvider"])
    fr = np.concatenate([np.log1p(np.abs(librosa.cqt(e, sr=SR, hop_length=4096, fmin=41.2, n_bins=144, bins_per_octave=24)))
                         for e in _excerpts(y)], axis=1).astype(np.float32)
    z = _net.run(None, {_net.get_inputs()[0].name: fr[None, None]})[0]
    return _softmax(np.asarray(z, float).ravel() / 0.9)     # 0,9: la calibración que trae el modelo


# ---------- 2. Notas ----------

def _chroma(y):
    """Energía de cada nota en cada instante, afinada a la canción y sin los golpes. -> (graves, resto)"""
    import librosa
    tuning = librosa.estimate_tuning(y=y[:120 * SR], sr=SR, bins_per_octave=12)
    c = np.abs(librosa.cqt(y, sr=SR, hop_length=2048, fmin=librosa.note_to_hz("C1"), n_bins=7 * 36, bins_per_octave=36, tuning=tuning))
    c = nd.median_filter(c, size=(1, 9))                    # lo que dura más que un golpe
    c = np.maximum(c - nd.median_filter(c, size=(25, 1)), 0)        # sin el ruido de fondo de alrededor
    semis = c[::3] + 0.5 * (np.roll(c, 1, 0)[::3] + np.roll(c, -1, 0)[::3])
    fold = lambda a: a.reshape(-1, 12, a.shape[1]).sum(0)
    return fold(semis[:36]), fold(semis[36:])


def _profile(low, high):
    norm = lambda a: np.log1p(10 * a / (a.max() + 1e-9))
    h = norm(high).mean(1) + 0.5 * norm(low).mean(1)
    return np.array([np.corrcoef(h, np.roll(p, k))[0, 1] for p in (MAJOR, MINOR) for k in range(12)])


# ---------- 3. Acordes ----------

def _chords(low, high):
    """Acordes mayores y menores seguidos en el tiempo, y cuánto encaja cada tonalidad con ellos."""
    f = high + low
    on = f.sum(0) > 0.05 * np.percentile(f.sum(0), 95)
    f = nd.uniform_filter1d(f / (np.linalg.norm(f, axis=0) + 1e-9), 7, axis=1)[:, on]
    bass = (low / (low.sum(0) + 1e-9))[:, on]
    tri = np.zeros((24, 12))
    for k in range(24):
        tri[k, [k % 12, (k % 12 + (3 if k >= 12 else 4)) % 12, (k % 12 + 7) % 12]] = 1 / np.sqrt(3)
    fit = tri @ f + 0.15 * np.vstack([bass, bass])          # el bajo suele tocar la fundamental
    n = fit.shape[1]
    if n < 8:
        return np.zeros(24)
    cost, back = fit[:, 0], np.zeros((n, 24), int)
    for t in range(1, n):                                   # cambiar de acorde cuesta: no salta por una nota de paso
        j = int(cost.argmax())
        jump = cost[j] - 1.0
        back[t] = np.where(cost >= jump, np.arange(24), j)
        cost = np.maximum(cost, jump) + fit[:, t]
    path = [int(cost.argmax())]
    for t in range(n - 1, 0, -1):
        path.append(int(back[t][path[-1]]))
    share = np.bincount(path, minlength=24) / n
    out = np.zeros(24)
    for k in range(24):
        for step, (maj, mnr) in (IN_MINOR if k >= 12 else IN_MAJOR).items():
            r = (k + step) % 12
            out[k] += maj * share[r] + mnr * share[r + 12]
    return out


def chosen(camelot, auto):
    """La que ha elegido el usuario. Se guarda también la detectada, para poder volver a ella."""
    if camelot not in CAMELOT:
        raise ValueError("Tonalidad no válida")
    return {"camelot": camelot, "name": describe(CAMELOT.index(camelot)), "level": "alta", "friends": friends(camelot), "own": True, "auto": auto}


def detect(x, sr):
    """-> tonalidad con su nombre, la confianza (0-1), cuántos métodos coinciden y la segunda más probable"""
    y = soxr.resample(np.asarray(x, np.float32).mean(1) if np.ndim(x) > 1 else x, sr, SR)
    p = _network(y)
    low, high = _chroma(y)
    votes = {"red": int(p.argmax()), "notas": int(_profile(low, high).argmax()), "acordes": int(_chords(low, high).argmax())}
    best = votes["red"]
    if votes["notas"] == votes["acordes"] != best and p[best] < 0.5 and p[votes["notas"]] > 0.5 * p[best]:
        best = votes["notas"]                               # la red duda entre dos y los otros la desempatan
    agree = sum(v == best for v in votes.values())
    level = "alta" if agree == 3 and p[best] >= 0.35 else "media" if agree >= 2 and p[best] >= 0.35 or p[best] >= 0.7 else "baja"
    second = int(np.argsort(p)[-1] if np.argsort(p)[-1] != best else np.argsort(p)[-2])
    return {"camelot": CAMELOT[best], "name": describe(best), "confidence": round(float(p[best]), 3), "agree": agree,
            "level": level, "second": CAMELOT[second], "friends": friends(CAMELOT[best]),
            "votes": {k: CAMELOT[v] for k, v in votes.items()}, "own": False}
