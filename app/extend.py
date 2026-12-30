"""Montaje de la versión extended.

La parte original se copia muestra a muestra desde el archivo de origen. Solo la intro
y la outro se construyen con las pistas separadas. En las uniones suaves (mix_bars > 0)
la base de la intro llega entera al original y sigue debajo hasta que este trae la suya, y la
del original se retira bajo la voz de la outro: ahí se suma audio, pero el original no se sustituye.
"""
import numpy as np
from scipy.ndimage import maximum_filter1d, uniform_filter1d
from scipy.signal import butter, fftconvolve, sosfiltfilt

from . import repeats
from .analysis import HOP, _positions, bar_edges, onset_envelope

XF = 0.012  # fundido (s) que termina justo en el primer tiempo, para no tocar el golpe

INTRO_STYLES = ("instrumental", "progresiva", "bateria", "ninguna")
BASE = ("drums", "bass", "other")   # sumadas dan la instrumental
MIX_BARS = 4                        # compases de transición por defecto
ALGO = 4                            # cambia cuando el mismo montaje pasa a sonar distinto

OUTRO_STYLES = ("acapella", "voz_bateria", "instrumental", "regresiva", "bateria", "ninguna")


# ---------- Medidas por compás y propuesta automática ----------

def _rms_db(x, sr, edges):
    out = []
    for a, b in zip(edges[:-1], edges[1:]):
        s = x[max(0, int(a * sr)):max(0, int(b * sr))]
        out.append(10 * np.log10(float((s ** 2).mean()) + 1e-10) if len(s) else -100.0)
    return np.array(out)


def bar_levels(stems, mix, sr, grid):
    e = bar_edges(grid)
    lv = {k: _rms_db(v, sr, e) for k, v in stems.items()}
    lv["mix"] = _rms_db(mix, sr, e)
    return lv


def _steps(x, sr, edges, div=8):
    """Nivel (dB) de cada medio tiempo: [compás, div]."""
    e = np.asarray(edges)
    t = (e[:-1, None] + np.diff(e)[:, None] * np.arange(div) / div).ravel()
    c = np.concatenate([[0.0], np.cumsum((x ** 2).mean(1), dtype=np.float64)])
    i = np.clip(np.rint(np.append(t, e[-1]) * sr).astype(int), 0, len(x))
    return (10 * np.log10((c[i[1:]] - c[i[:-1]]) / np.maximum(1, np.diff(i)) + 1e-10)).reshape(-1, div)


def _gaps(steps, ref, drop=9):
    """Tiempos enteros en los que la base se queda muda: [compás, 4]."""
    return np.maximum(steps[:, ::2], steps[:, 1::2]) < ref - drop


def _chroma(x, sr, edges):
    """Notas que suenan en cada compás, para no juntar acordes distintos."""
    mono, out = x.mean(1), []
    for a, b in zip(edges[:-1], edges[1:]):
        z = mono[max(0, int(a * sr)):max(0, int(b * sr))]
        if len(z) < sr // 4:
            out.append(np.zeros(12))
            continue
        m = np.abs(np.fft.rfft(z * np.hanning(len(z))))
        f = np.fft.rfftfreq(len(z), 1 / sr)
        k = (f > 80) & (f < 2000)
        c = np.bincount(np.rint(12 * np.log2(f[k] / 440)).astype(int) % 12, m[k], 12)
        out.append(c / (np.linalg.norm(c) + 1e-9))
    return np.array(out)


def _pulse(drums, sr, grid, edges):
    """Claridad del ritmo en cada compás: fuerza de los golpes que caen en los tiempos."""
    env = onset_envelope(drums.mean(1))
    beats = np.asarray(grid["beats"])
    at = np.rint(beats * sr / HOP).astype(int)
    r = int(0.012 * sr / HOP)
    hit = np.array([env[max(0, i - r):i + r + 1].max(initial=0) for i in at])
    bar = np.searchsorted(edges, beats + 0.01, side="right") - 1
    return np.array([hit[bar == k].mean() if (bar == k).any() else 0.0 for k in range(len(edges) - 1)])


def _vocal_mask(lv, steps=None):
    """True en los compases con voz real (no residuos de la separación).

    Con steps (nivel de la voz en 16 partes por compás) exige además que cante alguien, no un coro suelto ni un eco.
    """
    v = lv["vocals"]
    loud = np.percentile(v, 90)
    m = (v > loud - 18) & (v > lv["mix"] - 22)
    return m if steps is None else m & ((steps > np.percentile(steps, 85) - 14).mean(1) > 0.35)


def _repetition(vocals, sr, edges):
    """Similitud melódico-tímbrica entre compases de la voz, para localizar el estribillo."""
    n = 4096
    freqs = np.fft.rfftfreq(n, 1 / sr)
    bands = np.geomspace(120, 7000, 49)
    feats = []
    mono = vocals.mean(1)
    for a, b in zip(edges[:-1], edges[1:]):
        rows = []
        for t in np.linspace(a, b, 17)[:-1]:
            i = max(0, int(t * sr))
            s = mono[i:i + n]
            s = np.pad(s, (0, n - len(s))) * np.hanning(n)
            m = np.abs(np.fft.rfft(s)) ** 2
            rows.append([np.log(1e-7 + m[(freqs >= lo) & (freqs < hi)].sum()) for lo, hi in zip(bands[:-1], bands[1:])])
        feats.append(np.ravel(rows))
    f = np.array(feats)
    f = f - f.mean(0)
    f /= np.linalg.norm(f, axis=1, keepdims=True) + 1e-9
    return f @ f.T


def suggest(stems, mix, sr, grid, intro_bars=16, outro_bars=16, inst_len=0, voice_len=0):
    """inst_len y voice_len: compases del bucle y de la frase; con 0 se elige lo que mejor quede."""
    edges = bar_edges(grid)
    nb = len(edges) - 1
    lv = bar_levels(stems, mix, sr, grid)
    m = lv["mix"]
    body = float(np.median(m[m >= np.median(m)]))
    sounding = np.flatnonzero(m > body - 30)
    entry = int(sounding[0]) if len(sounding) else 0
    strong = np.flatnonzero(m > body - 9)
    exit_ = int(strong[-1]) + 1 if len(strong) else nb
    exit_ = max(exit_, min(entry + 4, nb))
    voc = _vocal_mask(lv, _steps(stems["vocals"], sr, edges, 16))
    lens = np.diff(edges)

    def mismatch(w, target):
        """Un bucle no puede cruzar un cambio de beat ni venir de otro tempo."""
        return 8.0 * float((np.abs(lens[w] / target - 1) > 0.03).mean())

    len_in = float(np.median(lens[entry:entry + 8]))
    len_out = float(np.median(lens[max(0, exit_ - 8):exit_]))

    # Fuente instrumental: base completa, sin cortes y a ser posible sin voz en el original
    inst = lv["instrumental"]
    ref_i, ref_d, ref_b = (np.percentile(lv[k], 80) for k in ("instrumental", "drums", "bass"))
    pulse = _pulse(stems["drums"], sr, grid, edges)
    pulse = np.clip(1 - pulse / (np.percentile(pulse, 80) + 1e-9), 0, 1)     # 0 = golpe bien marcado
    steps = _steps(stems["instrumental"], sr, edges)
    mute = _gaps(steps, ref_i).sum(1)               # tiempos mudos de cada compás
    length = min(8, max(1, nb))
    while length > 4 and nb < length * 2:
        length //= 2
    if inst_len:
        length = max(1, min(inst_len, nb))
    def best_inst(length, target=len_in):
        best = (-1e9, 0)
        for s in range(0, nb - length + 1):
            w = slice(s, s + length)
            score = -6 * voc[w].mean() - mismatch(w, target)
            score -= np.clip(ref_i - 3 - inst[w], 0, 20).mean() * 0.6
            score -= np.clip(ref_d - 4 - lv["drums"][w], 0, 20).mean() * 0.8
            score -= np.clip(ref_b - 6 - lv["bass"][w], 0, 20).mean() * 0.4
            score -= 6 * pulse[w].mean()
            score -= 1.5 * min(4, mute[w].sum()) + 1.0 * bool(mute[s + length - 1])     # un corte se nota, y al final más
            score += 1.5 * ((s - entry) % 4 == 0) + 0.5 * ((s - entry) % 8 == 0)
            if score > best[0]:
                best = (score, s)
        return best

    score, intro_src = best_inst(length)
    if not inst_len and length == 8 and voc[intro_src:intro_src + 8].any():
        # Cuatro compases limpios de voz valen más que ocho con restos
        score4, src4 = best_inst(4)
        if score4 > score + 1.5:
            length, intro_src = 4, src4
    # Si la canción acaba en otro tempo, la outro instrumental necesita su propia base
    out_src, out_len = intro_src, length
    if abs(len_out / len_in - 1) > 0.01:
        out_len = min(4, nb)
        out_src = best_inst(out_len, len_out)[1]

    # Fuente de voz: el estribillo (lo que más se repite, con energía y sin frases cortadas)
    vlen = min(voice_len or max(4, min(outro_bars, 16)), nb)
    v = lv["vocals"]
    sim = _repetition(stems["vocals"], sr, edges)
    beat = float(np.median(np.diff(grid["beats"])))
    vmono = np.abs(stems["vocals"]).max(1)
    edge_db = lambda t: 20 * np.log10(float(vmono[max(0, int((t - beat / 2) * sr)):max(1, int(t * sr))].max(initial=0)) + 1e-5)
    vtop = 20 * np.log10(float(np.percentile(vmono, 99.5)) + 1e-5)
    still = _gaps(_steps(stems["vocals"], sr, edges), np.percentile(v, 80) - 9)     # tiempos sin voz
    from . import cues
    hooks = {q["bar"]: 1.0 if q["key"] == "last" else 0.8 for q in cues.find(stems, mix, sr, grid)
             if q["key"] in ("chorus", "last") or q["name"] == cues.AGAIN[0]}      # comienzos del estribillo
    def best_voice(vlen):
        best = (-1e9, max(0, nb - vlen))
        for s in range(0, nb - vlen + 1):
            w = np.arange(s, s + vlen)
            rep = 0.0
            for o in range(0, nb - vlen + 1):
                if abs(o - s) >= min(vlen, 8):
                    rep = max(rep, float(np.mean(sim[w, w - s + o] * voc[w])))
            score = 4 * voc[w].mean() + 4 * rep + 0.12 * np.clip(v[w] - np.percentile(v, 80), -15, 3).mean()
            score -= mismatch(w, len_out)
            score -= 3 * still[w].mean() + 0.4 * still[s, :2].sum()
            score += 3.2 * hooks.get(s, 0) * (mismatch(w, len_out) == 0)      # lo que la gente canta: el estribillo, y desde el principio
            score += 1.0 * bool(voc[s]) + 0.6 * ((s - entry) % 4 == 0) + 0.3 * s / nb
            score -= 0.04 * np.clip(edge_db(edges[s]) - (vtop - 30), 0, 30)          # frase ya empezada
            score -= 0.02 * np.clip(edge_db(edges[s + vlen]) - (vtop - 30), 0, 30)   # frase sin acabar
            if score > best[0]:
                best = (score, s)
        return best[1]

    voice_src = best_voice(vlen)
    # Si queda demasiado silencio, mejor una frase más corta repetida
    while not voice_len and vlen > 4 and voc[voice_src:voice_src + vlen].mean() < 0.75:
        vlen = max(4, vlen // 2)
        voice_src = best_voice(vlen)
    return {
        "entry": entry, "exit": exit_,
        "intro_style": "instrumental", "intro_bars": intro_bars,
        "outro_style": "acapella", "outro_bars": outro_bars,
        "inst_src": intro_src, "inst_len": length,
        "out_src": out_src, "out_len": out_len,
        "voice_src": voice_src, "voice_len": vlen,
        "mix_bars": MIX_BARS,
        "vocal_bars": [bool(b) for b in voc],
    }


def beat_times(info, grid, sr):
    """Tiempos de una extended ya montada y su posición en el compás (0-3)."""
    b, o = np.asarray(grid["beats"], float), info["original"]
    pos = _positions(len(b), grid.get("marks") or [0])
    part = {s["kind"]: s for s in info["sections"]}
    t, p = [], []
    if "intro" in part:
        k = np.arange(part["intro"]["bars"] * 4)
        t.append(k * part["intro"]["end"] / len(k))
        p.append(k % 4)
    u = b + (o["out_start"] - o["src_start"]) / sr
    on = (u >= part["original"]["start"] - .002) & (u < part["original"]["end"] - .02)
    t.append(u[on])
    p.append(pos[on])
    if "outro" in part:
        k = np.arange(part["outro"]["bars"] * 4)
        t.append(part["outro"]["start"] + k * part["outro"]["bar"] / 4)
        p.append(k % 4)
    return np.concatenate(t), np.concatenate(p)


# ---------- Uniones suaves ----------

def _curve(n, points):
    """Ganancia por muestra a partir de puntos (muestra, dB)."""
    return (10 ** (np.interp(np.arange(n), *zip(*points)) / 20)).astype(np.float32)[:, None]


def _thin(x, sr, start, end):
    """Va quitando los graves entre dos muestras, como al cerrar el ecualizador de la mesa."""
    a = max(0, start - sr)
    y = x.copy()
    hp = sosfiltfilt(butter(2, 220, "highpass", fs=sr, output="sos"), x[a:], axis=0)
    w = np.interp(np.arange(a, len(x)), [start, max(end, start + 1)], [0, 1]).astype(np.float32)[:, None]
    y[a:] = x[a:] * (1 - w) + hp.astype(np.float32) * w
    return y


def _limit(x, a, b, limit, sr):
    """Baja solo los picos que superan el máximo del original, sin escalones de volumen."""
    a, b = max(0, a), min(len(x), b)
    pk = np.abs(x[a:b]).max(1) if b > a else np.zeros(1)
    if pk.max() <= limit:
        return
    w = int(0.006 * sr) | 1
    g = np.minimum(1, limit / maximum_filter1d(np.pad(pk, w), 2 * w + 1))
    x[a:b] *= uniform_filter1d(g, w)[w:-w, None].astype(np.float32)
    np.clip(x[a:b], -limit, limit, out=x[a:b])


def _voice_db(v, sr, a, b):
    s = v[max(0, a):max(0, b)]
    return 20 * np.log10(float(np.abs(s).max(initial=0)) + 1e-6)


def _pickup(v, sr, at, reach):
    """Muestras de voz que hay que adelantar para no cortar la palabra que empieza antes del compás."""
    top = 20 * np.log10(float(np.percentile(np.abs(v).max(1), 99.5)) + 1e-6)
    step = int(0.02 * sr)
    if _voice_db(v, sr, at - 2 * step, at) < top - 26:
        return 0
    for k in range(2, reach // step):
        if _voice_db(v, sr, at - (k + 2) * step, at - k * step) < top - 30:
            return (k + 1) * step
    return 0        # la voz no para: no hay un comienzo de frase que rescatar


def _loop(stems, sr, edges, s0, slen, names):
    """Copia del bucle con sus cortes rellenos: donde la base calla un tiempo, suena ese mismo tiempo de otro compás.

    Devuelve (pistas, compases) para usarlas igual que las de la canción entera.
    """
    off = max(0, int(edges[s0] * sr) - sr)
    end = int(edges[s0 + slen] * sr) + sr
    part = {n: stems[n][off:end].copy() for n in names}
    e = np.asarray(edges) - off / sr
    total = sum(stems[n] for n in names) if len(names) > 1 else stems[next(iter(names))]
    steps, lens = _steps(total, sr, edges), np.diff(edges)
    ref = float(np.percentile(steps[s0:s0 + slen], 60))
    bad = _gaps(steps, ref, 6)
    todo = [k for k in range(s0, s0 + slen) if bad[k].any()]
    if ref < -45 or not todo:
        return part, e
    beat_db = np.maximum(steps[:, ::2], steps[:, 1::2])
    notes = _chroma(total, sr, edges)
    xf = int(XF * sr)
    up = np.sin(np.linspace(0, np.pi / 2, xf, dtype=np.float32))[:, None]
    for k in todo:
        q = np.flatnonzero(bad[k])
        ok = [c for c in range(len(lens)) if c != k and not bad[c, q].any() and abs(lens[c] / lens[k] - 1) < 0.01
              and (np.abs(beat_db[c, q] - ref) < 5).all() and edges[c] * sr > xf and edges[c + 1] * sr < len(total)]
        if not ok:
            continue
        c = max(ok, key=lambda c: float(notes[c] @ notes[k]) + 0.3 * (s0 <= c < s0 + slen) + 0.1 * ((c - k) % 4 == 0))
        for r in np.split(q, np.flatnonzero(np.diff(q) > 1) + 1):       # tiempos seguidos, de una pieza
            d0, d1 = (int(round((e[k] + lens[k] * j / 4) * sr)) for j in (r[0], r[-1] + 1))
            g0 = int(round((edges[c] + lens[c] * r[0] / 4) * sr))
            if d0 < xf or g0 < xf or d1 > len(total) - off or g0 + d1 - d0 > len(total):
                continue                                                # pegado al principio o al final del archivo
            for n in names:
                w = stems[n][g0 - xf:g0 + d1 - d0].copy()
                w[:xf] = w[:xf] * up + part[n][d0 - xf:d0] * up[::-1]
                w[-xf:] = w[-xf:] * up[::-1] + part[n][d1 - xf:d1] * up
                part[n][d0 - xf:d1] = w
    return part, e


def _farewell(stems, mix, sr, edges, layers, src, bar_len, entry, mb):
    """Intro que llega entera a la unión y sigue debajo del original hasta que este trae cada pista.

    Devuelve (audio con XF delante, XF, muestras hasta la unión).
    """
    nb = len(edges) - 1
    bar = bar_len * sr
    join = int(round(len(layers) * bar))
    names = {n for l in layers for n in l}
    s0, l0 = src[next(iter(names))]
    part, e = _loop(stems, sr, edges, s0, l0, names)
    post = min(max(2, mb), nb - entry)              # compases que puede durar la despedida
    base = float(np.median(_rms_db(sum(part[n] for n in names), sr, e[s0:s0 + l0 + 1])))
    # Si el original empieza casi en silencio se le espera más, para no dejar un vacío antes de que arranque
    faint = _rms_db(mix, sr, edges[entry:entry + 2 * post + 1]) < base - 14
    reach = post
    while faint[:post].mean() > 0.5 and reach < len(faint) and faint[reach]:
        reach += 1
    near = edges[entry:entry + reach + 2]
    parts = []

    # Acordes: si lo que sigue sonando no encaja con lo que empieza, bajo y melodía se van enseguida
    tonal = [n for n in ("bass", "other") if n in layers[-1]]
    fits = True
    if tonal:
        ours = _chroma(sum(part[n] for n in tonal), sr, e[s0:s0 + l0 + 1])
        theirs = _chroma(mix, sr, near)
        loud = _rms_db(mix, sr, near) > np.median(_rms_db(sum(part[n] for n in tonal), sr, e[s0:s0 + l0 + 1])) - 18
        sim = [float(ours[(len(layers) + j) % l0] @ theirs[j]) for j in range(min(post, len(theirs))) if loud[j]]
        fits = not sim or np.mean(sim) > 0.72

    for name in names:
        seq = [tuple(n for n in l if n == name) for l in layers]
        ref = float(np.median(_rms_db(part[name], sr, e[s0:s0 + l0 + 1])))
        # medios compases del original hasta que trae esta misma pista
        half = _steps(stems[name], sr, near, 2).ravel()
        there = [j for j in range(min(len(half) - 1, 2 * reach + 1)) if min(half[j], half[j + 1]) > ref - 6]
        wait = there[0] if there else 2 * post
        if name not in layers[-1] or ref < -45 or wait == 0:
            parts.append(_segment(part, sr, e, seq, src, bar_len)[0])
            continue
        clash = name in tonal and not fits
        if clash:
            wait, there = min(wait, 2), []
        seg, xf, _ = _segment(part, sr, e, seq + [(name,)] * -(-wait // 2), src, bar_len)
        end = join + int(wait * bar / 2)
        seg = seg[:xf + end]
        if there:                                   # el original recoge la pista: casi al mismo nivel y relevo en el golpe
            depth, r = min(6, 1.0 * wait), int(0.03 * sr)
        else:                                       # no llega: se aleja poco a poco
            depth = 9 if clash else float(np.clip(ref - np.median(half[:2 * post]), 9, 16))
            r = min(int(bar / 2 if clash else bar), end - join)
        seg *= _curve(len(seg), [(xf + join - int(bar / 4), 0), (xf + join, -1.5 if clash else 0), (len(seg), -depth)])
        seg[-r:] *= (np.cos(np.linspace(0, np.pi / 2, r, dtype=np.float32)) ** 2)[:, None]
        if name == "drums" and not there:
            seg = _thin(seg, sr, xf + join + (end - join) // 3, len(seg))
        parts.append(seg)
    out = np.zeros((max(map(len, parts)), 2), np.float32)
    for q in parts:
        out[:len(q)] += q
    return out, int(XF * sr), join


def _bed(stems, sr, edges, lv, names, exit_, bar_len, mb, voice):
    """Base del final del original, que sigue sonando y se retira bajo la voz de la outro.

    voice: nivel de la outro en cada tiempo. La base no termina de irse en una pausa de la voz.
    """
    beat = lv["drums"], lv["bass"]
    size = 1
    for k in (4, 2):
        w = np.arange(exit_ - k, exit_)
        if w[0] >= 0 and all((np.abs(b[w] - b[exit_ - 1])[b[w] > -45] < 8).all() for b in beat) \
                and np.ptp(np.diff(edges[exit_ - k:exit_ + 1])) < 0.02 * bar_len:
            size = k
            break
    part, e = _loop(stems, sr, edges, exit_ - size, size, set(names))
    sung = float(np.percentile(voice, 70))
    bars = len(voice) // 4
    options = [b for b in range(min(mb, bars), min(mb + 3, bars) + 1)]
    calm = lambda b: float(np.clip(sung - 8 - voice[4 * b - 2:4 * b + 3], 0, 20).mean()) + 0.7 * abs(b - mb)
    mb = min(options, key=calm)
    level = np.median(_rms_db(sum(part[n] for n in names), sr, e[exit_ - size:exit_ + 1]))
    depth = float(np.clip(level - sung + 9, 7, 16))
    bar, out = bar_len * sr, None
    for name in names:
        seg, xf, total = _segment(part, sr, e, [(name,)] * mb, {name: (exit_ - size, size)}, bar_len)
        n = xf + (total if name != "bass" else int(round(max(1, mb * 0.75) * bar)))
        seg[n:] = 0
        # si la voz calla un tiempo, la base se retira menos en ese tiempo y no queda un hueco
        points = [(0, 0)]
        for j in range(4 * mb):
            g = -depth * max(0, j - 1) / (4 * mb)
            if voice[j] < sung - 7:
                g = max(g, min(0, sung - 4 - level))
            points.append((xf + (j + 0.4) * bar / 4, g))
        seg[:n] *= _curve(n, points)
        r = min(int((0.5 if voice[4 * mb - 4:4 * mb].min() < sung - 7 else 1) * bar), n - xf)
        seg[n - r:n] *= np.cos(np.linspace(0, np.pi / 2, r, dtype=np.float32))[:, None] ** 2
        if name == "drums":
            seg = _thin(seg, sr, xf + total // 3, xf + int(total * 0.85))
        out = seg if out is None else out + seg
    return out


# ---------- Final ----------

def _phrase_end(v, sr, at, bar):
    """Muestras desde `at` hasta donde la voz acaba la frase (entre un compás antes y dos después), o None."""
    hop = int(0.01 * sr)
    lo, hi = max(0, at - int(bar)), at + int(2 * bar)
    z = v[lo:hi + sr]
    z = np.pad(np.abs(z).max(1) if len(z) else np.zeros(0), (0, max(0, hi + sr - lo - len(z))))
    env = 20 * np.log10(z[:len(z) // hop * hop].reshape(-1, hop).max(1) + 1e-6)
    top = 20 * np.log10(float(np.percentile(np.abs(v).max(1), 99.5)) + 1e-6)
    for under, least in ((30, 0.28), (24, 0.2), (19, 0.16)):
        quiet = np.concatenate([[False], env < top - under, [False]])
        ups, downs = np.flatnonzero(~quiet[:-1] & quiet[1:]), np.flatnonzero(quiet[:-1] & ~quiet[1:])
        found = []
        for i, j in zip(ups, downs):
            d = lo + i * hop - at
            if (j - i) * hop < least * sr or d > 2 * bar or i == 0:
                continue
            far = d / bar
            found.append((1.5 * min(1, (j - i) * hop / sr) - (far if far > 0 else -1.4 * far), d))
        if found:
            return max(found)[1]
    return None


def _room(x, sr, seconds=2.2):
    """Cola de sala corta y suave. Siempre la misma, para poder rehacer el archivo idéntico."""
    n = int(seconds * sr)
    ir = np.random.default_rng(7).standard_normal((n, 2)) * 10 ** (-3 * np.arange(n) / n)[:, None]
    ir = sosfiltfilt(butter(2, (300, 5000), "bandpass", fs=sr, output="sos"), ir, axis=0)
    k = int(0.02 * sr)
    ir[:k] *= np.linspace(0, 1, k)[:, None]
    ir[-k:] *= np.linspace(1, 0, k)[:, None]
    ir /= np.sqrt((ir ** 2).sum(0))
    return fftconvolve(x, ir, axes=0).astype(np.float32)


def _echo(seg, voice, sr, beat, end):
    """Rellena las pausas de la voz con el eco de su última palabra, a tempo y cada vez más lejos.

    seg: la outro tal como suena; voice: solo su voz. Devuelve el eco, que se apaga cuando la voz vuelve.
    """
    hop = max(1, int(0.01 * sr))
    n = min(end, len(voice)) // hop
    out = np.zeros_like(seg)
    if n < 20:
        return out
    level = lambda x: 10 * np.log10((x[:n * hop] ** 2).mean(1).reshape(-1, hop).mean(1) + 1e-9)
    env, whole = level(voice), level(seg)
    top = float(np.percentile(env, 85))
    quiet = np.concatenate([[False], env < top - 17, [False]])
    ups, downs = np.flatnonzero(~quiet[:-1] & quiet[1:]), np.flatnonzero(quiet[:-1] & ~quiet[1:])
    step = int(round(beat / 2))
    for i, j in zip(ups, downs):
        a, b = i * hop, j * hop
        if b - a < 0.6 * beat or i == 0 or np.median(whole[i:j]) > top - 9:
            continue                            # pausa corta, o la base ya la llena
        back = env[max(0, i - int(beat / hop)):i]
        strong = np.flatnonzero(back > min(top - 6, back.max() - 3))
        a -= (len(back) - 1 - int(strong[-1])) * hop    # donde aún canta con fuerza, no donde ya se apaga
        lo = max(0, a - step)                   # el medio tiempo anterior: la última sílaba
        tail = voice[lo:a + int(0.08 * sr)].copy()
        r = min(len(tail) // 3, int(0.03 * sr))
        tail[:r] *= np.linspace(0, 1, r, dtype=np.float32)[:, None]
        tail[-r:] *= np.linspace(1, 0, r, dtype=np.float32)[:, None]
        tail = sosfiltfilt(butter(2, (260, 4200), "bandpass", fs=sr, output="sos"), tail, axis=0).astype(np.float32)
        wet = np.zeros((b - lo + int(0.05 * sr), 2), np.float32)
        for k in range(1, 9):
            p = k * step
            if p >= len(wet):
                break
            m = min(len(tail), len(wet) - p)
            side = np.array([1.0, 0.72] if k % 2 else [0.72, 1.0], np.float32)     # alterna un poco los lados
            wet[p:p + m] += tail[:m] * side * 0.68 * 0.76 ** (k - 1)
        r = min(int(0.12 * sr), len(wet) // 2)
        wet[-r:] *= (np.cos(np.linspace(0, np.pi / 2, r, dtype=np.float32)) ** 2)[:, None]
        m = min(len(wet), len(out) - lo)
        out[lo:lo + m] += wet[:m]
    return out


def _finish(seg, sr, z, bar, sung, whole):
    """Cierra la outro en la muestra z: baja con suavidad, acaba la frase y deja que se apague en la sala."""
    fall = min(2 * bar, z / 2) if sung else min(bar, z / 2)
    hold = int(0.12 * sr) if whole else 0
    out = np.zeros((z + hold + int(2.3 * sr), 2), np.float32)
    n = min(len(seg), z + hold)
    out[:n] = seg[:n] * _curve(n, [(z - fall, 0), (z, (-7 if whole else -16) if sung else -4)])
    r = max(hold, 1) if whole else int(bar / 4)
    out[max(0, z + hold - r):z + hold] *= (np.cos(np.linspace(0, np.pi / 2, r, dtype=np.float32)) ** 2)[-(z + hold):, None]
    a = max(0, int(z - bar))
    send = out[a:z + hold] * np.linspace(0, 1, z + hold - a, dtype=np.float32)[:, None] ** 2
    wet = _room(send, sr)[:len(out) - a]
    out[a:a + len(wet)] += 0.4 * wet
    return out


# ---------- Render ----------

def _layers(style, bars):
    """Qué pistas suenan en cada compás."""
    full, dr, db = ("instrumental",), ("drums",), ("drums", "bass")
    half, three = bars // 2, bars * 3 // 4
    if style in ("progresiva", "regresiva"):
        # misma suma que la instrumental, pero batería y bajo siguen sin empalme al entrar el resto
        full = ("drums", "bass", "other")
    if style == "progresiva":
        return [dr if i < half else db if i < three else full for i in range(bars)]
    if style == "regresiva":
        return [full if i < bars - three else db if i < half else dr for i in range(bars)]
    if style == "bateria":
        return [dr] * bars
    if style == "acapella":
        return [("vocals",)] * bars
    if style == "voz_bateria":
        return [("vocals", "drums") if i < half else ("vocals",) for i in range(bars)]
    return [full] * bars


def _segment(stems, sr, edges, layers, src, bar_len, tail=0):
    """Construye un compás por cada elemento de `layers`. Devuelve el audio con XF s previos al primer tiempo.

    src: {pista: (compás inicial, nº de compases del bucle)}
    tail: muestras que el último compás sigue sonando después del final
    """
    bars = len(layers)
    xf = int(XF * sr)
    total = int(round(bars * bar_len * sr))
    out = np.zeros((xf + total + tail, 2), np.float32)
    up = np.sin(np.linspace(0, np.pi / 2, xf, dtype=np.float32))[:, None]
    down = up[::-1]

    # tras un compás incompleto hay que volver a encajar en el grid
    regular = lambda k: abs((edges[k + 1] - edges[k]) / bar_len - 1) < 0.01
    for name in {n for l in layers for n in l}:
        s0, slen = src[name]
        x = stems[name]
        i = 0
        while i < bars:
            if name not in layers[i]:
                i += 1
                continue
            pos = i % slen
            j = i + 1  # agrupa compases contiguos: menos empalmes
            while j < bars and name in layers[j] and j % slen and regular(s0 + j % slen - 1):
                j += 1
            t0 = int(round(i * bar_len * sr))
            t1 = int(round(j * bar_len * sr))
            a = int(round(edges[s0 + pos] * sr))
            last = j == bars
            n = t1 - t0 + (tail if last else 0)
            idx0 = a - xf
            clip = np.zeros((xf + n, 2), np.float32)
            lo, hi = max(0, idx0), min(len(x), a + n)
            if hi > lo:
                clip[lo - idx0:hi - idx0] = x[lo:hi]
            clip[:xf] *= up
            clip[-xf:] *= down
            out[t0:t0 + xf + n] += clip
            i = j
    return out, xf, total


def render(mix, stems, sr, grid, p, report=lambda f, m: None):
    edges = bar_edges(grid)
    nb = len(edges) - 1
    entry = int(np.clip(p["entry"], 0, nb - 1))
    exit_ = int(np.clip(p["exit"], entry + 1, nb))
    ib = 0 if p["intro_style"] == "ninguna" else int(np.clip(p["intro_bars"], 1, 64))
    ob = 0 if p["outro_style"] == "ninguna" else int(np.clip(p["outro_bars"], 1, 64))
    mb = int(np.clip(p.get("mix_bars", 0), 0, 16))      # 0 = corte directo
    lv = {k: _rms_db(stems[k], sr, edges) for k in BASE} if mb else None
    split = lambda ls: [tuple(n for l in bar for n in (BASE if l == "instrumental" else (l,))) for bar in ls]

    def window(s, l):
        l = int(np.clip(l, 1, nb))
        return int(np.clip(s, 0, nb - l)), l

    ins, voc = window(p["inst_src"], p["inst_len"]), window(p["voice_src"], p["voice_len"])
    src = {"instrumental": ins, "drums": ins, "bass": ins, "other": ins, "vocals": voc}
    n = len(mix)
    a = int(np.clip(round(edges[entry] * sr), 0, n))
    b = int(np.clip(round(edges[exit_] * sr), a, n)) if ob else n
    span = lambda w: float(np.median(np.diff(edges[w[0]:w[0] + w[1] + 1])))
    lens = np.diff(edges)
    whole = float(np.median(lens))
    if not grid["constant"]:        # el compás de referencia es el de la zona de cada unión
        whole = float(np.median(lens[max(0, exit_ - 8):exit_]))
    limit = max(float(np.abs(mix).max()), 1 - 2 ** -20)

    def polished(w):
        """Las pistas con el bucle de la base limpio de restos de voz."""
        s = {**stems, **{k: repeats.consensus(stems[k], stems["vocals"], sr, edges, range(w[0], w[0] + w[1])) for k in BASE}}
        return {**s, "instrumental": sum(s[k] for k in BASE)}

    pieces = []  # (posición, audio)
    touched = []  # tramos con audio sumado al original

    # Intro
    report(0.1, "Montando la intro")
    if ib:
        bar_len = whole if grid["constant"] else span(ins)
        layers = _layers(p["intro_style"], ib)
        if mb:
            seg, xf, total = _farewell(polished(ins), mix, sr, edges, split(layers), src, bar_len, entry, mb)
        else:
            seg, xf, total = _segment(polished(ins), sr, edges, layers, src, bar_len)
        seg = seg[xf:]                      # el archivo arranca clavado en el compás 1
        r = int(0.001 * sr)
        seg[:r] *= np.linspace(0, 1, r, dtype=np.float32)[:, None]
        start = total                       # posición del compás de entrada en el resultado
        seg, over = seg[:total], seg[total:]
        # Anacrusa: si algo suena antes del primer compás original, entra sobre la intro
        pre = mix[max(0, a - total):a]
        keep_pre = entry == 0 and len(pre) > 0 and np.abs(pre).max() > 0.01
        if keep_pre:
            seg[total - len(pre):] += pre
        pk = float(np.abs(seg).max())
        if pk > limit:
            seg *= limit / pk
        xfn = min(int(XF * sr), a)
        if xfn and not keep_pre:
            ramp = np.sin(np.linspace(0, np.pi / 2, xfn, dtype=np.float32))[:, None]
            seg[total - xfn:] += mix[a - xfn:a] * ramp
            up = min(_pickup(stems["vocals"], sr, a, int(bar_len / 2 * sr)), a, total) if mb else 0
            if up > 2 * xfn:                # palabra que empieza antes del compás de entrada
                w = stems["vocals"][a - up:a].copy()
                w[:xfn] *= ramp
                w[-xfn:] *= ramp[::-1]
                seg[total - up:] += w
        pieces.append((0, seg))
        if mb:
            pieces.append((total, over))
            touched.append((0, total + len(over)))
        main_from = a
    else:
        start, main_from = a, 0
    main_at = start - (a - main_from)

    # Original intacto
    main = mix[main_from:b].copy()
    out_pos = main_at + len(main)
    end = out_pos

    bar_out = whole
    report(0.45, "Montando la outro")
    if ob:
        # si el compás de salida cae pasado el final del archivo, la outro espera a su sitio
        t_exit = start + int(round(edges[exit_] * sr)) - a
        uses_inst = p["outro_style"] in ("instrumental", "regresiva", "bateria")
        if abs(span(ins) / whole - 1) > 0.01 and "out_src" in p:
            ins = window(p["out_src"], p["out_len"])
            src.update({k: ins for k in ("instrumental", "drums", "bass", "other")})
        bar_len = whole if grid["constant"] else span(ins if uses_inst else voc)
        bar_out = bar_len
        layers = _layers(p["outro_style"], ob)
        bar = bar_len * sr
        sung, cut = "vocals" in layers[-1], int(bar / 4)
        if sung:
            last = int(round((edges[voc[0] + (ob - 1) % voc[1]] + bar_len) * sr))
            cut = _phrase_end(stems["vocals"], sr, last, min(1, ob / 4) * bar)
        based = p["outro_style"] in ("instrumental", "regresiva", "bateria", "voz_bateria")
        seg, xf, total = _segment(polished(ins) if based else stems, sr, edges, layers, src, bar_len, max(0, cut or 0) + int(0.15 * sr))
        z = xf + total + (cut or 0)                 # donde acaba la música de la outro
        lift = 1.0
        if mb:
            # Si la canción acaba bajando, la outro no irrumpe: entra a su altura y sube poco a poco
            heard = lambda q: float(np.percentile(q[q > q.max() - 30], 60)) if len(q) else -100.0
            before = heard(_steps(mix, sr, edges[max(0, exit_ - 2):exit_ + 1]).ravel())
            after = heard(np.concatenate([_steps(sum(stems[n] for n in layers[0]), sr, edges[src[layers[0][0]][0] + k:][:2]).ravel()
                                          for k in range(min(2, src[layers[0][0]][1]))]))
            low = float(np.clip(before - 1 - after, -7, 0))
            high = float(np.clip(before - 4 - after, 0, 3)) if sung else 0.0       # y si queda muy por debajo, se acerca
            if low < -1 or high > 0.5:
                lift = _curve(len(seg), [(0, low + high), (xf + int(bar / 2), low + high), (xf + int(max(2, mb) * bar), high), (len(seg), high)])
                seg *= lift
        if mb:
            first = split(layers)[0]
            names = [n for n in BASE if n not in first]
            if names:
                sound = sum(stems[n] for n in first)
                q = voc if "vocals" in first else src[first[0]]
                now = np.maximum(*_steps(sound, sr, edges).reshape(-1, 2).T).reshape(-1, 4)
                now = np.concatenate([now[q[0] + k % q[1]] for k in range(ob)])
                bed = _bed(stems, sr, edges, lv, names, exit_, bar_len, min(mb, ob), now)[:len(seg)]
                seg[:len(bed)] += bed
            if "vocals" in first:
                # La frase de la outro entra entera, salvo que pise la voz del original
                v, v0 = stems["vocals"], int(round(edges[voc[0]] * sr))
                up = _pickup(v, sr, v0, int(bar_len / 2 * sr))
                if up > 2 * xf and up <= v0 and _voice_db(v, sr, b - up, b) < _voice_db(v, sr, v0, v0 + int(bar_len * sr)) - 24:
                    w = v[v0 - up:v0].copy()
                    w[:xf] *= np.linspace(0, 1, xf, dtype=np.float32)[:, None]
                    w[-xf:] *= np.cos(np.linspace(0, np.pi / 2, xf, dtype=np.float32))[:, None]
                    pieces.append((t_exit - up, w))
                    touched.append((t_exit - up, t_exit))
        if mb and sung:
            only = _segment(stems, sr, edges, [("vocals",)] * ob, src, bar_len, max(0, cut or 0) + int(0.15 * sr))[0] * lift
            alone = xf + (total // 2 if p["outro_style"] == "voz_bateria" else 0)      # con batería no hay hueco
            only[:alone] = 0
            seg += _echo(seg, only, sr, bar / 4, z)
        seg = _finish(seg, sr, z, bar, sung, cut is not None)
        pk = float(np.abs(seg).max())
        if pk > limit and not mb:
            seg *= limit / pk
        xfn = min(xf, len(main))
        if b < n:
            # Final natural de la canción (última nota, reverb) bajo la outro si ya va cayendo
            rest = mix[b:b + int(2 * whole * sr)]
            level = lambda s: float(np.sqrt((s ** 2).mean())) if len(s) else 0.0
            keep = p.get("keep_tail", True) and level(mix[b:]) < 0.4 * level(mix[a:b]) and exit_ >= p.get("auto_exit", exit_)
            if keep:
                fade = np.cos(np.linspace(0, np.pi / 2, len(rest), dtype=np.float32))[:, None]
                pieces.append((out_pos, rest * fade))
            elif xfn:
                main[-xfn:] *= np.cos(np.linspace(0, np.pi / 2, xfn, dtype=np.float32))[:, None]
        pieces.append((t_exit - xf, seg))
        end = max([out_pos] + [q + len(s) for q, s in pieces])

    report(0.8, "Uniendo las partes")
    out = np.zeros((end, 2), np.float32)
    out[main_at:main_at + len(main)] = main
    for q, s in pieces:
        lo = max(0, -q)
        out[q + lo:q + len(s)] += s[lo:]
    if ob:
        touched.append((out_pos - int(0.05 * sr), len(out)))
    if mb:
        for lo, hi in touched:
            _limit(out, lo, hi, limit, sr)
    elif ob:
        # Donde outro y cola se suman, evita superar el pico del original
        z = out[out_pos:]
        pk = float(np.abs(z).max()) if len(z) else 0
        if pk > limit:
            z *= limit / pk

    info = {
        "duration": len(out) / sr,
        "sections": [s for s in [
            {"kind": "intro", "start": 0, "end": start / sr, "bars": ib} if ib else None,
            {"kind": "original", "start": main_at / sr, "end": out_pos / sr, "bars": exit_ - entry},
            {"kind": "outro", "start": out_pos / sr, "end": len(out) / sr, "bars": ob, "bar": bar_out} if ob else None,
        ] if s],
        "original": {"out_start": main_at, "src_start": main_from, "length": len(main)},
    }
    return out, info
