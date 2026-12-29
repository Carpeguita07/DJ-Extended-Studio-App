"""Puntos clave de una canción para mezclarla: hasta ocho hot cues, uno por pad.

Cada pad significa siempre lo mismo, para poder usarlo sin mirar la pantalla. Arriba, los puntos
para entrar en la canción; abajo, los que sirven para salir de ella. Si una canción no tiene
alguno, su pad se queda vacío. Todos caen en el primer tiempo de un compás.
"""
import re

import numpy as np

from .analysis import bar_edges
from .extend import _repetition, _rms_db, _steps, _vocal_mask

ALGO = 1
# pad: (clave, nombre en rekordbox, color de su paleta)
PADS = (
    ("start", "Inicio", (40, 226, 20)),
    ("beat", "Ritmo", (165, 225, 22)),
    ("voice", "Voz", (0, 224, 255)),
    ("chorus", "Estribillo", (255, 140, 0)),
    ("base", "Base", (48, 90, 255)),
    ("break", "Corte", (180, 50, 255)),
    ("last", "Estribillo final", (222, 68, 207)),
    ("out", "Salida", (230, 40, 40)),
)
# Si dos puntos caen casi juntos se queda el primero de esta lista
AGAIN = ("Estribillo 2", (255, 140, 0))     # para los pads libres: otro estribillo...
CHANGE = ("Cambio", (100, 115, 255))        # ...y donde la canción cambia de golpe
RANK = ("start", "out", "chorus", "beat", "voice", "last", "break", "base")
NEAR = {"beat": 2, "voice": 2}      # compases que deben separarlos de otro (los demás, 4)


def _runs(mask):
    """Tramos seguidos de True: [(desde, hasta)]."""
    m = np.concatenate([[0], np.asarray(mask, int), [0]])
    return list(zip(np.flatnonzero(np.diff(m) == 1), np.flatnonzero(np.diff(m) == -1)))


def _novelty(levels, nb):
    """Cuánto cambia la canción al empezar cada compás: es donde empiezan sus partes."""
    f = np.stack([np.clip(v - np.percentile(v, 85), -24, 3) / 6 for v in levels], 1)
    out = np.zeros(nb)
    for i in range(1, nb):
        a, b = f[max(0, i - 4):i].mean(0), f[i:i + 4].mean(0)
        c, d = f[i - 1], f[i]
        out[i] = np.abs(b - a).sum() + 0.5 * np.abs(d - c).sum()
    return out / (np.percentile(out, 95) + 1e-9)


def _phrase(novelty, entry, nb):
    """Fase de las frases de 4 compases en cada punto: puede cambiar si hay un puente impar."""
    bonus = np.zeros(nb)
    for i in range(nb):
        near = np.arange(max(entry, i - 24), min(nb, i + 25))
        votes = [novelty[near[near % 4 == p]].sum() for p in range(4)]
        votes[entry % 4] *= 1.15
        bonus[i] = int(np.argmax(votes)) == i % 4
    return bonus


def _choruses(vocals, sr, edges, voc, mix_db, drums_on, good):
    """Comienzos del estribillo: el trozo cantado de 8 compases que más se repite y con más fuerza."""
    nb, n = len(voc), 8
    if nb < 24:
        return []
    sim = _repetition(vocals, sr, edges) * np.outer(voc, voc)
    k = nb - n + 1
    r = sum(sim[i:i + k, i:i + k] for i in range(n)) / n
    lag = np.abs(np.subtract.outer(np.arange(k), np.arange(k)))
    off = r[lag >= n]
    base, spread = float(np.median(off)), float(np.percentile(off, 95) - np.median(off)) + 1e-6
    loud = np.array([np.clip(mix_db[i:i + n] - np.percentile(mix_db, 80), -9, 3).mean() for i in range(k)])
    sung = np.array([voc[i:i + n].mean() for i in range(k)])
    beat = np.array([drums_on[i:i + n].mean() for i in range(k)])
    best = (-1e9, [])
    for s in range(k):
        if sung[s] < 0.7:
            continue
        row, group = np.where(lag[s] >= n, r[s], -1.0), []
        while len(group) < 5:
            o = int(row.argmax())
            if row[o] < max(0.3, base + 1.2 * spread, 0.5 * (group[0][1] if group else 0)):
                break
            group.append((o, float(row[o])))
            row[max(0, o - n + 1):o + n] = -1
        if not group or group[0][1] < 0.5:      # hay canciones sin estribillo: mejor no inventarlo
            continue
        everyone = [s] + [o for o, _ in group]
        score = sum(sorted((v for _, v in group), reverse=True)[:3]) + 0.35 * max(v for _, v in group)
        score += 0.10 * float(np.mean(loud[everyone])) + 0.5 * float(beat[everyone].mean())
        score += 0.35 * float(good[everyone].mean())
        if score > best[0]:
            best = (score, everyone)
    if not best[1]:
        return []
    # El trozo elegido puede estar a mitad del estribillo: se retrocede hasta donde empieza a repetirse
    s, *others = best[1]
    back = min(16, *best[1]) if others else 0
    same = np.array([np.min([sim[s + i, o + i] for o in others]) for i in range(-back, n)])
    core, score = float(np.median(same[back:])), {}
    for i in range(0, -back - 1, -1):
        j = i + back
        if same[j:j + 2].mean() < 0.55 * core and i < 0:
            break                               # antes de aquí ya no es la misma parte en todas las veces
        before = same[max(0, j - 4):j].mean() if j >= 2 else 0.6 * core
        score[i] = same[j:j + 4].mean() - before + 0.12 * float(np.mean([good[g + i] for g in best[1]]))
    shift = max(score, key=score.get)
    return sorted(g + shift for g in best[1])


def find(stems, mix, sr, grid):
    """-> [{key, bar, time, name, color}] ordenados por pad."""
    edges = bar_edges(grid)
    nb = len(edges) - 1
    lv = {k: _rms_db(stems[k], sr, edges) for k in ("vocals", "drums", "bass", "instrumental")}
    lv["mix"] = _rms_db(mix, sr, edges)
    ref = {k: float(np.percentile(v, 75)) for k, v in lv.items()}
    voc = _vocal_mask(lv, _steps(stems["vocals"], sr, edges, 16))
    drums = lv["drums"] > max(ref["drums"] - 11, lv["mix"].max() - 40)
    sounding = np.flatnonzero(lv["mix"] > ref["mix"] - 30)
    entry = int(sounding[0]) if len(sounding) else 0
    if entry + 1 < nb and lv["mix"][entry] < lv["mix"][entry + 1] - 15:
        entry += 1                              # el primer compás solo trae el final de un silencio o una anacrusa
    nov = _novelty([lv["vocals"], lv["drums"], lv["bass"], lv["mix"]], nb)
    phrase = _phrase(nov, entry, nb)
    good = np.clip(nov, 0, 1) + 0.6 * phrase

    def snap(i, back, ahead):
        """El mejor comienzo de parte cerca del compás i."""
        near = [j for j in range(max(entry, i - back), min(nb - 1, i + ahead) + 1)]
        return max(near, key=lambda j: good[j] - 0.15 * abs(j - i)) if near else i

    got = {"start": entry}
    beats = [r for r in _runs(drums) if r[1] - r[0] >= 4]
    if beats:
        got["beat"] = int(beats[0][0])
    end = int(beats[-1][1]) if beats else nb    # compás donde se acaba el ritmo

    sung = [i for i in range(entry, nb - 3) if voc[i] and voc[i:i + 4].sum() >= 3]
    if sung:
        got["voice"] = snap(int(sung[0]), 0, 1)

    chorus = [i for i in _choruses(stems["vocals"], sr, edges, voc, lv["mix"], drums, good)]
    full = [i for i in chorus if drums[i:i + 8].mean() >= 0.6] or chorus
    if full:
        got["chorus"] = snap(full[0], 1, 1)
        if full[-1] - full[0] >= 16:
            got["last"] = snap(full[-1], 1, 1)

    # Salida: queda ritmo de sobra para meter la siguiente. Mejor si la voz ya ha terminado.
    tail = next((a for a, b in _runs(drums & ~voc) if b >= end - 1 and b - a >= 6), None)
    if tail is not None:
        got["out"] = int(max(tail, end - 32))
    elif end - entry > 24:
        span = [i for i in range(max(entry + 8, end - 20), end - 7)]
        got["out"] = max(span, key=lambda i: good[i] + 0.7 * (end - i == 16) + 0.3 * (end - i in (8, 12))
                         + 0.4 * (1 - voc[i:i + 2].mean()) - 1.5 * (abs(i - got.get("last", -99)) < 4))

    def hold(a, b):
        return [i for i in range(a, b) if entry + 4 <= i < min(got.get("out", nb), nb)]

    # Base: trozo sin voz con el ritmo sonando, para mezclar otra voz encima
    quiet = [(b - a + 2 * good[a], a) for a, b in _runs(drums & ~voc) if b - a >= 4 and hold(a, a + 1)]
    if quiet:
        got["base"] = int(max(quiet)[1])
    # Corte: la batería se va en mitad de la canción
    first = got.get("beat", entry)
    gone = [(min(b - a, 8) + 2 * nov[a] + 2 * voc[a:b].mean(), a) for a, b in _runs(~drums)
            if 2 <= b - a and a > first + 4 and b < end and hold(a, a + 1)]
    if gone:
        got["break"] = int(max(gone)[1])

    kept = {}
    for key in RANK:
        if key in got and all(abs(got[key] - o) >= min(NEAR.get(key, 4), NEAR.get(k, 4)) for k, o in kept.items()):
            kept[key] = got[key]
    # Pads libres: el estribillo de en medio y los cambios más fuertes, sobre todo los de ritmo
    starts = [int(np.abs(edges[:-1] - q["start"]).argmin()) for q in grid.get("sections", [])[1:]]
    spare = [k for k in ("chorus", "break", "last", "base") if k not in kept]
    extra = {}
    free = lambda i, gap: all(abs(i - o) >= gap for o in [*kept.values(), *extra])
    if spare and "chorus" in kept:
        middle = [snap(i, 1, 1) for i in full if kept["chorus"] + 16 <= i <= kept.get("last", nb) - 12]
        middle = [i for i in middle if free(i, 4)]
        if middle:
            extra[middle[len(middle) // 2]] = AGAIN
    power = {i: nov[i] + 0.5 * phrase[i] + 2.0 * any(abs(i - q) <= 1 for q in starts) for i in range(entry + 4, max(entry + 4, end - 7))}
    for i in sorted(power, key=power.get, reverse=True):
        if len(extra) == len(spare) or power[i] < 1.3:
            break
        if free(i, 8) and drums[i:i + 4].mean() >= 0.5:
            extra[i] = CHANGE
    change = dict(zip([k for k, _, _ in PADS if k in spare], sorted(extra)))
    out = []
    for k, name, color in PADS:
        if k in kept or k in change:
            i = kept.get(k, change.get(k))
            label = (name, color) if k in kept else extra[i]
            out.append({"key": k, "bar": int(i), "time": round(max(0.0, float(edges[i])), 4),
                        "name": label[0], "color": list(label[1])})
    return out


# ---------- Los puntos de cada canción del programa ----------

COLOR = {k: c for k, _, c in PADS}
NAME = {k: n for k, n, _ in PADS}


def _pads(found):
    order = [k for k, _, _ in PADS]
    return sorted(found, key=lambda c: order.index(c["key"]))


def placed(found, grid):
    """Con su momento exacto: si se mueve la cuadrícula, los puntos van con ella."""
    e = bar_edges(grid)
    return [{**c, "time": round(max(0.0, float(e[min(c["bar"], len(e) - 1)])), 4)} for c in found]


def regrid(found, old, new):
    """Lleva los puntos elegidos a mano al compás más cercano de otra cuadrícula."""
    e, out = bar_edges(new)[:-1], {}
    for c in placed(found, old):
        out.setdefault(int(np.abs(e - c["time"]).argmin()), c)
    return _pads([{**c, "bar": b} for b, c in out.items()])


def for_extended(found, info, sr):
    """Los mismos puntos en la extended, con su intro y su outro.

    A marca el principio, B donde entra la canción y H donde empieza la outro.
    """
    part, o = {s["kind"]: s for s in info["sections"]}, info["original"]
    lo, shift = o["src_start"] / sr, (o["out_start"] - o["src_start"]) / sr
    hi, out = lo + o["length"] / sr, {}
    if "intro" in part:
        out["start"] = (0.0, NAME["start"], COLOR["start"])
        out["beat"] = (part["original"]["start"], "Canción", COLOR["beat"])
    if "outro" in part:
        out["out"] = (part["outro"]["start"], "Outro", COLOR["out"])
    by_key = {c["key"]: c for c in found}
    for k in RANK:
        c = by_key.get(k)
        if c and k not in out and lo - 0.01 <= c["time"] < hi - 1 and all(abs(c["time"] + shift - t) > 1.5 for t, _, _ in out.values()):
            out[k] = (max(0.0, c["time"] + shift), c["name"], c["color"])
    return _pads([{"key": k, "time": round(float(t), 4), "name": n, "color": list(c)} for k, (t, n, c) in out.items()])


def edited(new, times):
    """Comprueba los puntos que llegan de la página y los ajusta al tiempo más cercano de `times`."""
    out, times = {}, np.asarray(times, float)
    for c in new:
        k, t = c["key"], float(c["time"])
        if k not in COLOR or k in out or not np.isfinite(t):
            raise ValueError("Hot cue no válido")
        color = c.get("color") or COLOR[k]
        if len(color) != 3 or not all(isinstance(v, int) and 0 <= v < 256 for v in color):
            raise ValueError("Hot cue no válido")
        i = int(np.abs(times - t).argmin())
        out[k] = {"key": k, "bar": i, "time": round(max(0.0, float(times[i])), 4),
                  "name": re.sub(r"[\x00-\x1f]", "", str(c.get("name") or NAME[k]))[:40], "color": list(color)}
    return _pads(out.values())
