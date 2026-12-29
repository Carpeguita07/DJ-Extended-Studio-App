"""BPM, tiempos y compases.

1. Una red neuronal (Beat This!, ISMIR 2024) localiza tiempos y primeros tiempos
   de compás con una resolución de 20 ms.
2. Se ajusta un tempo constante a todos esos tiempos a la vez.
3. Se afina tempo y fase contra los ataques reales del audio (resolución ~1,5 ms).
4. Si hay cambios de beat o cortes, cada sección recibe su propio tempo constante.
   Si se tocó sin claqueta, el grid sigue los tiempos uno a uno.
5. El compás 1 se decide por votación, admitiendo compases incompletos entre secciones.

Un grid es una lista de tiempos (`beats`) y otra de marcas (`marks`): índices de tiempos
donde empieza un compás. Desde cada marca se cuenta de 4 en 4 hasta la siguiente.
"""
import numpy as np
import scipy.signal as ss
import soxr

SR = 44100
HOP = 64
# El flujo espectral reacciona cuando el ataque entra en la ventana, un poco antes
# de que suene. Medido con tests/test_grid.py.
ONSET_LEAD = 0.0027
PLAUSIBLE = (60 / 215, 60 / 40)   # periodos que pueden ser un tiempo de la canción
_model = None


def _track(mono, sr):
    global _model
    import torch
    from beat_this.inference import Audio2Beats
    if _model is None:
        _model = Audio2Beats("final0", device="cuda" if torch.cuda.is_available() else "cpu")
    try:
        beats, downs = _model(mono, sr)
    except torch.cuda.OutOfMemoryError:
        torch.cuda.empty_cache()
        beats, downs = Audio2Beats("final0", device="cpu")(mono, sr)
    return np.asarray(beats, float), np.asarray(downs, float)


def onset_envelope(mono44):
    """Flujo espectral positivo con un valor cada 64 muestras."""
    n = 512
    win = np.hanning(n).astype(np.float32)
    x = np.pad(mono44, (n // 2, n))
    count = len(mono44) // HOP + 1
    env = np.zeros(count, np.float32)
    prev = None
    for a in range(0, count, 20000):
        b = min(a + 20000, count)
        frames = np.lib.stride_tricks.sliding_window_view(x, n)[a * HOP:(b - 1) * HOP + 1:HOP]
        mag = np.log1p(100 * np.abs(np.fft.rfft(frames * win, axis=1))).astype(np.float32)
        lag = np.vstack([mag[:1] if prev is None else prev, mag[:-1]])
        env[a:b] = np.maximum(mag - lag, 0).sum(1)
        prev = mag[-1:]
    # Contraste local: que un estribillo fuerte no pese más que una estrofa suave
    ref = ss.fftconvolve(env, np.hanning(4001) / np.hanning(4001).sum(), mode="same")
    return env / (ref + 0.1 * env.mean() + 1e-9)


def _smooth(env, ms):
    s = ms / 1000 * SR / HOP
    r = int(4 * s) + 1
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / s) ** 2)
    return ss.fftconvolve(env, k / k.sum(), mode="same")


def _best_phase(env, period, phase, span, step, dur):
    k = np.arange(0, int(dur / period) + 1)
    offs = np.arange(-span, span + step / 2, step)
    t = phase + offs[:, None] + k[None] * period
    idx = np.rint(t * SR / HOP).astype(int)
    ok = (idx >= 0) & (idx < len(env))
    score = np.where(ok, env[np.clip(idx, 0, len(env) - 1)], 0).sum(1) / np.maximum(ok.sum(1), 1)
    i = int(score.argmax())
    return phase + offs[i], float(score[i])


def _resultant(beats, periods):
    z = np.exp(2j * np.pi * beats[None] / periods[:, None]).mean(1)
    return np.abs(z), np.angle(z)


def _refine(env, period, phase, t0, t1):
    """Afina tempo y fase con los ataques situados entre t0 y t1."""
    i0 = max(0, int(t0 * SR / HOP))
    base = i0 * HOP / SR
    sub = env[i0:max(i0 + 2, int(t1 * SR / HOP) + 1)]
    dur = t1 - base
    phase = (phase - base) % period
    near_mid = lambda p, ph: ph + round((dur / 2 - ph) / p) * p
    for ms, rng, n, span, step in ((6, 0.0015, 61, 0.045, 0.0015), (2.5, 0.0003, 61, 0.008, 0.0005)):
        e = _smooth(sub, ms)
        # en canciones largas hace falta un paso más fino para no saltarse el máximo
        n = max(n, int(2 * rng * dur / 2 / (0.7 * ms / 1000)) | 1)
        anchor = near_mid(period, phase)
        best = (-1, period, phase)
        for p in period * np.linspace(1 - rng, 1 + rng, n):
            ph, sc = _best_phase(e, p, anchor - np.floor(anchor / p) * p, span, step, dur)
            if sc > best[0]:
                best = (sc, p, ph)
        _, period, phase = best
    # Los DAW usan tempos redondos: se adopta si el desvío total es inaudible
    bpm = 60 / period
    for grid in (1, 0.5, 0.1):
        c = round(bpm / grid) * grid
        slip = abs(60 / c - period) * dur / period
        if slip < 0.04:
            anchor = near_mid(period, phase)
            ph, sc = _best_phase(e, 60 / c, anchor - np.floor(anchor / (60 / c)) * 60 / c, 0.01, 0.0005, dur)
            if slip < 0.012 or sc > 0.985 * best[0]:
                period, phase = 60 / c, ph
                break
    return period, phase + base


def _residual(t, period, phase):
    return np.abs((t - phase + period / 2) % period - period / 2)


def _fit(b):
    med = float(np.median(np.diff(b)))
    periods = med * np.linspace(0.94, 1.06, 1601 if len(b) > 64 else 401)
    r, ang = _resultant(b - b[0], periods)
    i = int(r.argmax())
    return float(periods[i]), float(b[0] + ang[i] / (2 * np.pi) * periods[i])


def _octave(period):
    """Lectura habitual en DJ para el género: de 80 a 160 (el trap, a 130-160 y no a 65-80)."""
    bpm = 60 / period
    return 0.5 if bpm > 161 else 2 if bpm < 79 else 1


def _sections(beats, env):
    """Tramos de tempo constante: [(primer tiempo, último tiempo, periodo, fase)] o None."""
    n, i, segs = len(beats), 0, []
    good = lambda w, p, ph: float((_residual(w, p, ph) < 0.05).mean()) if len(w) else 0.0
    while i <= n - 12:
        w = beats[i:i + 16]
        p, ph = _fit(w)
        if good(w, p, ph) < 0.85 or not PLAUSIBLE[0] < p < PLAUSIBLE[1]:
            i += 2
            continue
        j = i + len(w)
        while j < n:
            nxt = beats[j:j + 8]
            if good(nxt, p, ph) >= 0.6:
                j += 4
            elif len(beats[j + 8:j + 24]) >= 12 and good(beats[j + 8:j + 24], p, ph) >= 0.85:
                j += 8       # tropiezo puntual de la red, no un cambio
            else:
                break
            j = min(j, n)
            w = beats[i:j]
            w = w[_residual(w, p, ph) < 0.05]
            k = np.rint((w - ph) / p)
            if len(w) > 8:
                p, ph = map(float, np.polyfit(k, w, 1))
        ok = np.flatnonzero(_residual(beats[i:min(j + 8, n)], p, ph) < 0.05)
        # el final es el último tiempo seguido por aciertos, no una coincidencia suelta
        run = [x for x in ok if x < j - i or (x - 1 in ok and x - 2 in ok)]
        last = i + int(run[-1])
        first = i + int(ok[0])
        segs.append([float(beats[first]), float(beats[last]), p, ph, last - first + 1])
        i = last + 1
    merged = []
    for s in segs:
        if merged:
            m = merged[-1]
            if abs(s[2] / m[2] - 1) < 0.004 and _residual(np.array([s[0]]), m[2], m[3])[0] < 0.04:
                m[1], m[4] = s[1], m[4] + s[4]
                continue
        merged.append(s)
    # Un tramo corto que encaja en el grid de un vecino largo es parte de él
    segs = merged
    k = 0
    while k < len(segs):
        own = beats[(beats >= segs[k][0]) & (beats <= segs[k][1])]
        for m in (k - 1, k + 1):
            if 0 <= m < len(segs) and segs[m][4] >= max(40, 1.5 * segs[k][4]) \
                    and (_residual(own, segs[m][2], segs[m][3]) < 0.06).mean() >= 0.7:
                segs[m][0], segs[m][1] = min(segs[m][0], segs[k][0]), max(segs[m][1], segs[k][1])
                segs[m][4] += segs[k][4]
                del segs[k]
                k = -1
                break
        k += 1
    segs = [s for s in segs if s[4] >= 24]
    # Dos tempos casi iguales seguidos: o son el mismo (y la red oscila) o es una interpretación libre
    k = 0
    while k < len(segs) - 1:
        a, b = segs[k], segs[k + 1]
        if abs(b[2] / a[2] - 1) >= 0.03:
            k += 1
            continue
        own = beats[(beats >= a[0]) & (beats <= b[1])]
        p = _search(env, min(a[2], b[2]) * 0.985, max(a[2], b[2]) * 1.015, a[0], b[1])
        # la fase la decide la red: por fuerza, en dembow ganaría la caja y no el bombo
        ph = float(_resultant(own, np.array([p]))[1][0] / (2 * np.pi) * p)
        p, ph = _refine(env, p, ph, a[0], b[1])
        if _steady(env, p, ph, a[0], b[1], 6.0):
            segs[k:k + 2] = [[a[0], b[1], p, ph, a[4] + b[4]]]
        elif abs(b[2] / a[2] - 1) > 0.004:
            return None
        else:
            k += 1               # mismo tempo con otra fase: un corte de edición
    for i, (t0, t1, p, ph, _) in enumerate(segs):
        # cada sección debe tener tempo fijo de verdad (al final la red puede ir con retraso)
        end = t1 if i == len(segs) - 1 else max(t1 - 5, (t0 + t1) / 2)
        # si la red clava un tramo largo, se tolera que algunos samples vayan algo desplazados
        own = beats[(beats >= t0) & (beats <= t1)]
        sure = len(own) >= 64 and (_residual(own, p, ph) < 0.035).mean() >= 0.95
        if not _steady(env, *_refine(env, p, ph, t0, end), t0, end, 5.0, 0, share=0.65 if sure else 0.8):
            if end - t0 < 30:       # con poco trozo, un tempo que flota también parecería fijo
                return None
            # Si la red va y viene, su tempo sale un poco torcido: se busca otra vez solo en los golpes
            p = _search(env, p * 0.985, p * 1.015, t0, end)
            ph = float(_resultant(own, np.array([p]))[1][0] / (2 * np.pi) * p)
            p, ph = _refine(env, p, ph, t0, end)
            if not _steady(env, p, ph, t0, end, 5.0, 4, share=0.95):
                return None
            segs[i][2:4] = p, ph
    return segs


def _search(env, p0, p1, t0, t1):
    """Tempo buscado solo en los golpes, sin contar con la red."""
    t1 = min(t1, t0 + 60)
    i0 = int(t0 * SR / HOP)
    e = _smooth(env[i0:int(t1 * SR / HOP)], 6)
    dur = len(e) * HOP / SR
    step = 0.008 * p0 / dur
    best = (-1, p0)
    for p in np.arange(p0, p1, step):
        _, sc = _best_phase(e, p, p / 2, p / 2, 0.005, dur)
        if sc > best[0]:
            best = (sc, float(p))
    return best[1]


def _gaps(segs, env, dur):
    """Tramos de 8 s o más que ninguna sección explica, ni siquiera prolongando sus vecinas."""
    out = []
    ends = [0.0] + [s[1] for s in segs]
    starts = [s[0] for s in segs] + [dur]
    for i, (a, b) in enumerate(zip(ends, starts)):
        if b - a < 8:
            continue
        near = segs[max(0, i - 1):i + 1]
        if not any(_steady(env, *_refine(env, s[2], s[3], s[0], s[1]), a, b, 5.0, 0, True) for s in near):
            out.append((a, b))
    return out


def _steady(env, period, phase, t0, t1, size=12.0, need=2, strict=False, share=0.8):
    """¿Los golpes siguen un tempo fijo? Compara la fase óptima de cada tramo con la global."""
    e = _smooth(env, 4)
    size = max(size, 8 * period)
    hits = total = 0
    for a in np.arange(t0, max(t1 - size / 2, t0 + 0.1), size):
        i0 = int(a * SR / HOP)
        sub = e[i0:int(min(a + size, t1) * SR / HOP)]
        base = i0 * HOP / SR
        if len(sub) < 6 * period * SR / HOP:
            continue
        ph = phase + np.ceil((base + 0.05 - phase) / period) * period - base
        got, sc = _best_phase(sub, period, ph, 0.045, 0.003, len(sub) * HOP / SR)
        if sc < 1.4 * sub.mean():
            # Sin golpes en el grid: si no hay golpes, no opina; si los hay fuera de él, es un fallo
            total += strict and np.percentile(sub, 99) > 2 * sub.mean()
            continue
        total += 1
        hits += abs(got - ph) <= 0.012
    return total >= need and hits >= share * total


def _free(beats, downs, env, dur):
    """Tempo libre: sigue los tiempos de la red ajustados al ataque más cercano."""
    med = float(np.median(np.diff(beats)))
    e = _smooth(env, 5)
    w = int(0.025 * SR / HOP)
    out = []
    for b in beats:
        c = int(b * SR / HOP)
        seg = e[max(0, c - w):c + w + 1]
        out.append((max(0, c - w) + int(seg.argmax())) * HOP / SR if len(seg) else b)
    full = [out[0]]
    for t in out[1:]:            # rellena huecos donde la red ha saltado algún tiempo
        gap = t - full[-1]
        if gap < 0.5 * med:
            continue
        n = max(1, round(gap / med)) if gap < 12 * med else 1
        full += list(np.linspace(full[-1], t, n + 1)[1:])
    factor = _octave(med)
    if factor == 2:
        full = list(np.interp(np.arange(0, len(full) - 0.5, 0.5), np.arange(len(full)), full))
    elif factor == 0.5 and len(downs):
        f = np.array(full)
        hit = [sum(np.abs(f[j::2] - d).min() < 0.05 for d in downs) for j in (0, 1)]
        full = full[int(hit[1] > hit[0])::2]
    step = med / factor
    while full[0] - step > -0.03:
        full.insert(0, full[0] - step)
    while full[-1] + step < dur:
        full.append(full[-1] + step)
    return np.array(full)


def _split(env, a, b, lo, hi):
    """Instante entre lo y hi en que los golpes dejan de seguir el tempo `a` y siguen el `b`.

    a, b: (periodo, fase). La red tarda varios compases en reaccionar; los golpes no.
    """
    def gain(p, ph):
        t = ph + np.arange(np.ceil((lo - ph) / p), np.floor((hi - ph) / p) + 1) * p
        v = env[np.clip(np.rint(t * SR / HOP).astype(int), 0, len(env) - 1)]
        return t, (np.minimum(v, np.percentile(env, 99)) - env.mean()) * p
    ta, ga = gain(*a)
    tb, gb = gain(*b)
    if not len(tb):
        return hi
    before = np.array([ga[ta < t - 0.4 * min(a[0], b[0])].sum() for t in tb])
    after = gb[::-1].cumsum()[::-1]
    # los cambios suelen caer sobre un tiempo del ritmo anterior
    on_beat = 2 * np.maximum(ga, 0).mean() * (_residual(tb, *a) < 0.04) if len(ga) else 0
    return float(tb[int((before + after + on_beat).argmax())])


class Harmony:
    """Cambios de acorde y de bajo. Suelen caer en el primer tiempo del compás."""

    def __init__(self, mono, sr):
        fs, n, self.hop = 11025, 4096, 512
        y = np.pad(soxr.resample(mono, sr, fs), (n // 2, n))
        fr = np.fft.rfftfreq(n, 1 / fs)
        use = np.flatnonzero((fr > 40) & (fr < 2000))
        pitch = np.rint(12 * np.log2(fr[use] / 440)).astype(int) % 12 + 12 * (fr[use] >= 180)
        fold = np.zeros((len(use), 24), np.float32)
        fold[np.arange(len(use)), pitch] = 1
        frames = np.lib.stride_tricks.sliding_window_view(y, n)[::self.hop]
        win = np.hanning(n).astype(np.float32)
        f = np.vstack([np.abs(np.fft.rfft(frames[i:i + 2000] * win, axis=1))[:, use] @ fold
                       for i in range(0, len(frames), 2000)])
        for h in (slice(0, 12), slice(12, 24)):
            f[:, h] /= np.linalg.norm(f[:, h], axis=1, keepdims=True) + 1e-3 * np.abs(f[:, h]).max() + 1e-9
        self.sum = np.vstack([np.zeros((1, 24)), np.cumsum(f, 0)])
        self.rate = fs / self.hop

    def change(self, t, width):
        """Distancia entre lo que suena `width` segundos antes y después de cada instante."""
        last = len(self.sum) - 1
        i = np.clip(np.rint(np.asarray(t) * self.rate).astype(int), 0, last)
        w = max(1, int(width * self.rate))
        a, b = np.clip(i - w, 0, last), np.clip(i + w, 0, last)
        before = (self.sum[i] - self.sum[a]) / np.maximum(i - a, 1)[:, None]
        after = (self.sum[b] - self.sum[i]) / np.maximum(b - i, 1)[:, None]
        return np.linalg.norm(after - before, axis=1) * ((i > a) & (b > i))


def _bars(beats, downs, borders):
    """Marcas de compás. Viterbi sobre la fase: cambiar cuesta, salvo entre secciones."""
    j = np.array([int(np.abs(beats - d).argmin()) for d in downs], int)
    j = j[np.abs(beats[j] - downs) < 0.07] if len(j) else j
    if not len(j):
        return [0], 0.0
    cost = np.full(4, 0.0)
    back = []
    prev = -1
    for i in j:
        cross = any(prev < b <= i for b in borders)
        change = 0.5 if cross and prev >= 0 else 6.0
        stay, best = cost, int(cost.argmin())
        frm = np.where(stay <= cost[best] + change, np.arange(4), best)
        cost = np.minimum(stay, cost[best] + change) + (np.arange(4) != i % 4)
        back.append(frm)
        prev = i
    st = [int(cost.argmin())]
    for frm in back[:0:-1]:
        st.append(int(frm[st[-1]]))
    st = np.array(st[::-1])
    runs = []
    for i, v in zip(j, st):
        sec = sum(b <= i for b in borders)
        if runs and runs[-1][0] == v and runs[-1][3] == sec:
            runs[-1][2] = i
        else:
            runs.append([v, i, i, sec])
    # A-B-A breve dentro de la misma sección: la red se ha confundido un rato, el compás no cambia
    k = 1
    while k < len(runs) - 1:
        x, y, z = runs[k - 1:k + 2]
        if x[0] == z[0] and x[3] == y[3] == z[3] and y[2] - y[1] < 64:
            x[2] = z[2]
            del runs[k:k + 2]
        else:
            k += 1
    # tras un cambio de sección, los compases se cuentan hacia atrás hasta el propio cambio
    for r in runs:
        b = max([q for q in borders if q <= r[1]], default=None)
        if b is not None and not any(o is not r and b <= o[1] < r[1] for o in runs):
            r[1] = b
    marks = [int(runs[0][0])]
    for v, first, _, _ in runs[1:]:
        first += (v - first) % 4        # el primer voto del tramo puede ser uno de los equivocados
        if (first - marks[-1]) % 4:
            marks.append(int(first))
    pos = _positions(len(beats), marks)
    return marks, float((pos[j] == 0).mean())


def _check_bars(beats, downs, marks, conf, mono, sr):
    """La armonía revisa el compás: quita desplazamientos que luego se deshacen y, si la red duda,
    prueba si basta una sola cuenta para toda la canción."""
    harmony = Harmony(mono, sr)
    beat = float(np.median(np.diff(beats)))
    z = sum(harmony.change(beats, w * beat) for w in (2, 4))
    z = (z - z.mean()) / (z.std() + 1e-9)
    j = np.array([int(np.abs(beats - d).argmin()) for d in downs], int)
    rate = lambda m: float(z[_positions(len(beats), m) == 0].mean())
    votes = lambda m: float((_positions(len(beats), m)[j] == 0).mean())
    k = 1
    while k < len(marks) - 1:
        a, b, c = marks[k - 1:k + 2]
        i = np.arange(b, c)
        if (c - a) % 4 == 0 and z[i[(i - a) % 4 == 0]].mean() > z[i[(i - b) % 4 == 0]].mean() + 0.4:
            marks = marks[:k] + marks[k + 2:]
            conf = votes(marks)
        else:
            k += 1
    if conf >= 0.8:
        return marks, conf
    best, top = marks, rate(marks) + 0.2
    for first in range(4):
        if votes([first]) >= 0.35 and rate([first]) > top:
            best, top = [first], rate([first])
    return best, votes(best) if best is not marks else conf


def _positions(n, marks):
    """Posición (0-3) de cada tiempo dentro de su compás."""
    i = np.arange(n)
    m = np.asarray(sorted(marks))
    ref = m[np.maximum(np.searchsorted(m, i, side="right") - 1, 0)]
    return (i - ref) % 4


def analyse(x, sr):
    dur = len(x) / sr
    mono = x.mean(1)
    beats, downs = _track(mono, sr)
    if len(beats) < 8:
        raise ValueError("No se ha encontrado un ritmo claro en esta canción.")
    env = onset_envelope(mono if sr == SR else soxr.resample(mono, sr, SR))

    period, phase = _fit(beats)
    segs = None
    whole = (_residual(beats, period, phase) < 0.035).mean() >= 0.95
    whole = whole and PLAUSIBLE[0] < period < PLAUSIBLE[1]
    if not whole and PLAUSIBLE[0] < period < PLAUSIBLE[1] and (_residual(beats, period, phase) < 0.06).mean() >= 0.8:
        whole = _steady(env, *_refine(env, period, phase, 0, dur), 0, dur)
    if whole:
        segs = [[0.0, dur, period, phase, len(beats)]]
    else:
        segs = _sections(beats, env)
        for _ in range(2):
            # Junto a un cambio de beat la red arrastra el ritmo anterior: se le vuelve a
            # pasar solo el tramo que no encaja, sin ese contexto.
            again = _gaps(segs, env, dur) if segs else []
            if not again:
                break
            nb, nd = beats, downs
            for a, b in again:
                rb, rd = _track(mono[int(a * sr):int(b * sr)], sr)
                nb = np.sort(np.concatenate([nb[(nb <= a) | (nb >= b)], rb + a]))
                nd = np.sort(np.concatenate([nd[(nd <= a) | (nd >= b)], rd + a]))
            new = _sections(nb, env)
            if not new or sum(s[1] - s[0] for s in new) <= sum(s[1] - s[0] for s in segs):
                break
            beats, downs, segs = nb, nd, new
        # lo que un tramo explica al prolongarlo también cuenta, aunque la red se perdiera ahí
        if segs and sum(s[1] - s[0] for s in segs) < 0.55 * (beats[-1] - beats[0]) and _gaps(segs, env, dur):
            segs = None
        if segs is None and (_residual(beats, period, phase) < 0.035).mean() >= 0.82:
            segs = [[0.0, dur, period, phase, len(beats)]]

    borders, sections = [], []
    if segs:
        segs[0][0], segs[-1][1] = 0.0, dur
        for s in segs:
            t0, t1, p, ph, _ = s
            factor = _octave(p)
            if factor == 2:
                p /= 2
            elif factor == 0.5:
                inside = downs[(downs >= t0) & (downs <= t1)]
                ref = inside if len(inside) else beats[::2]
                if _residual(ref, 2 * p, ph + p).mean() < _residual(ref, 2 * p, ph).mean():
                    ph += p
                p *= 2
            s[2], s[3] = _refine(env, p, ph, t0, t1)
        k = 0
        while k < len(segs) - 1:        # el mismo tempo leído al doble en un trozo no es un cambio de beat
            a, b = segs[k], segs[k + 1]
            at = b[3] + round((b[0] - b[3]) / b[2]) * b[2]      # tiempo de b más cercano a la unión
            if abs(b[2] / a[2] - 1) < 0.004 and _residual(at, a[2], a[3]) < 0.04:
                long = max(a, b, key=lambda s: s[1] - s[0])
                segs[k:k + 2] = [[a[0], b[1], *_refine(env, long[2], long[3], a[0], b[1]), a[4] + b[4]]]
            else:
                k += 1
        soft = _smooth(env, 6)
        # Límites y tempos se afinan por turnos: cada uno mejora al otro
        spans = [(max(a[0], a[1] - 12, (a[0] + a[1]) / 2), min(b[1], b[0] + 8, (b[0] + b[1]) / 2))
                 for a, b in zip(segs, segs[1:])]
        for _ in range(4 if spans else 0):
            moved = 0.0
            for n, (a, b) in enumerate(zip(segs, segs[1:])):
                for _ in range(4):
                    lo, hi = max(spans[n][0], a[0] + 4 * a[2]), min(spans[n][1], b[1] - 4 * b[2])
                    t = _split(soft, a[2:4], b[2:4], lo, hi)
                    # pegado al borde de la búsqueda: el cambio puede estar más allá
                    wide = max(a[0], lo - 10) if t < lo + 1.5 else lo, min(b[1], hi + 10) if t > hi - 1.5 else hi
                    if wide == (lo, hi):
                        break
                    spans[n] = wide
                moved = max(moved, abs(t - b[0]))
                a[1] = b[0] = t
            for s in segs:
                s[2], s[3] = _refine(env, s[2], s[3], s[0], s[1])
            if moved < 0.02:
                break
        grid = np.zeros(0)
        for n, (t0, t1, p, ph, _) in enumerate(segs):
            start = -0.06 if n == 0 else t0 - 0.04
            stop = dur if n == len(segs) - 1 else segs[n + 1][0] - 0.04
            k = np.arange(np.ceil((start - ph) / p), np.floor((stop - ph) / p) + 1)
            new = ph + k * p
            if len(grid):
                grid = grid[grid < new[0] - 0.4 * min(p, grid[-1] - grid[-2])]
                borders.append(len(grid))
            sections.append({"start": round(float(new[0]), 6), "bpm": round(60 / p, 3)})
            grid = np.concatenate([grid, new])
        bpm = sections[int(np.argmax([s[1] - s[0] for s in segs]))]["bpm"]
    else:
        grid = _free(beats, downs, env, dur)
        bpm = round(60 / float(np.median(np.diff(grid))), 3)
        sections = [{"start": round(float(grid[0]), 6), "bpm": bpm}]
    hits = float((np.abs(grid[None] - beats[:, None]).min(1) < 0.06).mean()) if segs else 0.0
    grid = grid + ONSET_LEAD
    marks, bar_conf = _bars(grid, downs, borders)
    if (bar_conf < 0.8 or len(marks) > 2) and not borders and len(downs):
        marks, bar_conf = _check_bars(grid, downs, marks, bar_conf, mono, sr)
    if bar_conf < 0.8 and segs:
        # Segunda lectura con la canción algo más rápida y aguda: si es más decidida, vale la suya
        _, again = _track(soxr.resample(mono, sr, sr * 0.94), sr)
        m2, c2 = _bars(grid, again / 0.94, borders)
        if c2 >= 0.8 and len(m2) <= len(marks):
            marks, bar_conf = m2, c2
    return {
        "bpm": bpm,
        "constant": bool(segs) and len(segs) == 1,
        "free": not segs,
        "sections": sections,
        "beats": [round(float(b), 6) for b in grid],
        "marks": marks,
        "beat_confidence": round(hits, 3),
        "bar_confidence": round(bar_conf, 3),
    }


def bar_edges(grid):
    """Inicio de cada compás, más el final del último (extrapolado si hace falta)."""
    beats = np.asarray(grid["beats"], float)
    marks = grid.get("marks") or [int(grid.get("down", 0))]
    beat = float(np.median(np.diff(beats[-9:])))
    edges = np.concatenate([beats, beats[-1] + beat * np.arange(1, 5)])
    edges = edges[_positions(len(edges), marks) == 0]
    last = np.searchsorted(edges, beats[-1] + beat * 0.5)
    return edges[:last + 1]
