"""Montaje de la versión extended.

La parte original se copia muestra a muestra desde el archivo de origen. Solo la intro
y la outro se construyen con las pistas separadas. En las uniones suaves (mix_bars > 0)
la base de la intro se despide sobre los primeros compases del original, y la del original
sigue sonando bajo la voz de la outro: ahí se suma audio, pero el original no se sustituye.
"""
import numpy as np
from scipy.ndimage import maximum_filter1d, uniform_filter1d
from scipy.signal import butter, sosfiltfilt

from .analysis import HOP, bar_edges, onset_envelope

XF = 0.012  # fundido (s) que termina justo en el primer tiempo, para no tocar el golpe

INTRO_STYLES = ("instrumental", "progresiva", "bateria", "ninguna")
BASE = ("drums", "bass", "other")   # sumadas dan la instrumental
MIX_BARS = 4                        # compases de transición por defecto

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


def _pulse(drums, sr, grid, edges):
    """Claridad del ritmo en cada compás: fuerza de los golpes que caen en los tiempos."""
    env = onset_envelope(drums.mean(1))
    beats = np.asarray(grid["beats"])
    at = np.rint(beats * sr / HOP).astype(int)
    r = int(0.012 * sr / HOP)
    hit = np.array([env[max(0, i - r):i + r + 1].max(initial=0) for i in at])
    bar = np.searchsorted(edges, beats + 0.01, side="right") - 1
    return np.array([hit[bar == k].mean() if (bar == k).any() else 0.0 for k in range(len(edges) - 1)])


def _vocal_mask(lv):
    """True en los compases con voz real (no residuos de la separación)."""
    v = lv["vocals"]
    loud = np.percentile(v, 90)
    return (v > loud - 18) & (v > lv["mix"] - 22)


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


def suggest(stems, mix, sr, grid, intro_bars=16, outro_bars=16):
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
    voc = _vocal_mask(lv)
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
    length = min(8, max(1, nb))
    while length > 4 and nb < length * 2:
        length //= 2
    def best_inst(length, target=len_in):
        best = (-1e9, 0)
        for s in range(0, nb - length + 1):
            w = slice(s, s + length)
            score = -6 * voc[w].mean() - mismatch(w, target)
            score -= np.clip(ref_i - 3 - inst[w], 0, 20).mean() * 0.6
            score -= np.clip(ref_d - 4 - lv["drums"][w], 0, 20).mean() * 0.8
            score -= np.clip(ref_b - 6 - lv["bass"][w], 0, 20).mean() * 0.4
            score -= 6 * pulse[w].mean()
            score += 1.5 * ((s - entry) % 4 == 0) + 0.5 * ((s - entry) % 8 == 0)
            if score > best[0]:
                best = (score, s)
        return best

    score, intro_src = best_inst(length)
    if length == 8 and voc[intro_src:intro_src + 8].any():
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
    vlen = min(max(4, min(outro_bars, 16)), nb)
    v = lv["vocals"]
    sim = _repetition(stems["vocals"], sr, edges)
    beat = float(np.median(np.diff(grid["beats"])))
    vmono = np.abs(stems["vocals"]).max(1)
    edge_db = lambda t: 20 * np.log10(float(vmono[max(0, int((t - beat / 2) * sr)):max(1, int(t * sr))].max(initial=0)) + 1e-5)
    vtop = 20 * np.log10(float(np.percentile(vmono, 99.5)) + 1e-5)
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
            score += 1.0 * bool(voc[s]) + 0.6 * ((s - entry) % 4 == 0) + 0.3 * s / nb
            score -= 0.04 * np.clip(edge_db(edges[s]) - (vtop - 30), 0, 30)          # frase ya empezada
            score -= 0.02 * np.clip(edge_db(edges[s + vlen]) - (vtop - 30), 0, 30)   # frase sin acabar
            if score > best[0]:
                best = (score, s)
        return best[1]

    voice_src = best_voice(vlen)
    # Si queda demasiado silencio, mejor una frase más corta repetida
    while vlen > 4 and voc[voice_src:voice_src + vlen].mean() < 0.75:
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


def _swell(mix, sr, edges, entry, bar_len, most):
    """Tiempos que tarda en arrancar el original cuando empieza casi en silencio y va subiendo."""
    n = int(bar_len / 4 * sr)
    a = int(round(edges[entry] * sr))
    lv = [10 * np.log10(float((mix[max(0, a + k * n):a + (k + 1) * n] ** 2).mean()) + 1e-10)
          for k in range(32) if a + (k + 1) * n <= len(mix)]
    k = 0
    while k < min(most, len(lv)) and lv[k] < np.median(lv) - 8:
        k += 1
    return k


def _farewell(stems, mix, sr, edges, lv, layers, src, bar_len, entry, mb):
    """Intro que se despide: cada pista baja hasta lo que suena al empezar el original.

    Devuelve (audio con XF delante, XF, muestras hasta la unión).
    """
    ib, nb = len(layers), len(edges) - 1
    pre = min(mb, max(1, ib // 2))
    bar = bar_len * sr
    join = int(round(ib * bar))
    parts = []
    swell = _swell(mix, sr, edges, entry, bar_len, max(4, mb))
    body = min(entry + -(-swell // 4), nb - 1)      # primer compás ya arrancado
    for name in {n for l in layers for n in l}:
        s0, l0 = src[name]
        ref = float(np.median(lv[name][s0:s0 + l0]))
        target = float(np.median(lv[name][body:min(nb, body + 2)]))
        drop = ref - target
        if name not in layers[-1] or (drop <= 3 and not swell) or ref < -45:    # el original sigue con lo mismo
            parts.append(_segment(stems, sr, edges, [tuple(n for n in l if n == name) for l in layers], src, bar_len)[0])
            continue
        post = 0
        if name == "drums":     # sigue sobre el original solo mientras este no traiga su batería
            while post < min(mb // 2, nb - entry) and lv[name][entry + post] < ref - 10:
                post += 1
        post = max(post, swell / 4)     # y la base entera, mientras el original coge volumen
        only = [tuple(n for n in l if n == name) for l in layers] + [(name,)] * max(1, int(np.ceil(post)))
        seg, xf, _ = _segment(stems, sr, edges, only, src, bar_len)
        end = join + int(post * bar if post else bar / 4)
        seg = seg[:xf + end]
        a = xf + join - int(pre * bar)
        depth = min(max(drop, 0), {"drums": 8, "bass": 18, "other": 10}[name])
        seg *= _curve(len(seg), [(a, 0), (xf + join, -depth), (len(seg), -depth - (9 if drop <= 3 else 22 if post else 12))])
        r = min(int(max(bar / 4, swell * bar / 8)), len(seg))
        seg[-r:] *= (np.cos(np.linspace(0, np.pi / 2, r, dtype=np.float32)) ** 2)[:, None]
        if name == "drums" and drop > 3:
            seg = _thin(seg, sr, a, len(seg))
        parts.append(seg)
    out = np.zeros((max(map(len, parts)), 2), np.float32)
    for q in parts:
        out[:len(q)] += q
    return out, int(XF * sr), join


def _bed(stems, sr, edges, lv, names, exit_, bar_len, mb):
    """Base del final del original, que sigue sonando y se retira bajo la voz de la outro."""
    beat = lv["drums"], lv["bass"]
    size = 1
    for k in (4, 2):
        w = np.arange(exit_ - k, exit_)
        if w[0] >= 0 and all((np.abs(b[w] - b[exit_ - 1])[b[w] > -45] < 8).all() for b in beat) \
                and np.ptp(np.diff(edges[exit_ - k:exit_ + 1])) < 0.02 * bar_len:
            size = k
            break
    out = None
    bar = bar_len * sr
    for name in names:
        seg, xf, total = _segment(stems, sr, edges, [(name,)] * mb, {name: (exit_ - size, size)}, bar_len)
        n = total if name != "bass" else int(max(1, mb // 2) * bar)
        fade = np.zeros(len(seg), np.float32)
        fade[:xf + n] = np.maximum(0, np.cos(np.linspace(0, np.pi / 2, xf + n, dtype=np.float32))) ** (1.5 if name == "drums" else 1)
        seg = seg * fade[:, None]
        if name == "drums":
            seg = _thin(seg, sr, xf + int(bar / 2), xf + int(total * 0.75))
        out = seg if out is None else out + seg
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


def _segment(stems, sr, edges, layers, src, bar_len, tail_beats=0):
    """Construye un compás por cada elemento de `layers`. Devuelve el audio con XF s previos al primer tiempo.

    src: {pista: (compás inicial, nº de compases del bucle)}
    """
    bars = len(layers)
    xf = int(XF * sr)
    total = int(round(bars * bar_len * sr))
    tail = int(tail_beats * bar_len / 4 * sr)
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
            if last and tail:
                clip[-tail:] *= (np.cos(np.linspace(0, np.pi / 2, tail, dtype=np.float32)) ** 2)[:, None]
            else:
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
    pieces = []  # (posición, audio)
    touched = []  # tramos con audio sumado al original

    # Intro
    report(0.1, "Montando la intro")
    if ib:
        bar_len = whole if grid["constant"] else span(ins)
        layers = _layers(p["intro_style"], ib)
        if mb:
            seg, xf, total = _farewell(stems, mix, sr, edges, lv, split(layers), src, bar_len, entry, mb)
        else:
            seg, xf, total = _segment(stems, sr, edges, layers, src, bar_len)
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
        ring = 2 if "vocals" in _layers(p["outro_style"], ob)[-1] else 1
        layers = _layers(p["outro_style"], ob)
        seg, xf, total = _segment(stems, sr, edges, layers, src, bar_len, tail_beats=ring)
        if mb:
            first = split(layers)[0]
            names = [n for n in BASE if n not in first]
            if names:
                bed = _bed(stems, sr, edges, lv, names, exit_, bar_len, min(mb, ob))[:len(seg)]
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
