"""Limpia los bucles de la intro y la outro con lo que se repite en la canción.

La base de un tema urbano suena casi idéntica muchas veces, cada una con otra voz encima. Al quedarse, en cada
instante y frecuencia, con el valor central de todas las repeticiones, desaparece lo que solo está en una de ellas:
los restos de voz y los fallos de la separación. Donde no hay repeticiones de verdad iguales no se toca nada.
"""
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import soxr
from scipy.signal import istft, stft

WIN = 2048
TAKES = 9               # con más repeticiones apenas mejora
LIMIT = 2               # el cambio no pasa de tantas veces la voz: así no se pierde un detalle de la base que suena una sola vez
LIKE = 0.9              # parecido mínimo entre dos compases para tratarlos como el mismo
spec = lambda x, sr: stft(x.T, sr, nperseg=WIN, noverlap=WIN * 3 // 4)[2]
wave = lambda z, sr, n: istft(z, sr, nperseg=WIN, noverlap=WIN * 3 // 4)[1].T[:n].astype(np.float32)


class Finder:
    """Busca los compases en los que una pista suena igual."""

    def __init__(self, x, sr, edges, reach=0.012):
        self.down = max(1, int(sr // 11025))
        mono = x.mean(1)
        self.x, self.sr, self.edges = mono, sr, np.asarray(edges)
        self.low = soxr.resample(mono, sr, sr / self.down) if self.down > 1 else mono
        self.lsr, self.reach = sr / self.down, reach
        self.lens = np.diff(self.edges)
        self.n = int(round(float(self.lens.max()) * self.lsr))
        self.pad = int(reach * self.lsr)
        self.size = 2 ** int(np.ceil(np.log2(self.n + 2 * self.pad)))
        self.F = {}
        self.cum = np.concatenate([[0.0], np.cumsum(self.low.astype(np.float64) ** 2)])

    def _wide(self, q):
        if q not in self.F:
            b = int(round(self.edges[q] * self.lsr)) - self.pad
            w = self.low[max(0, b):b + self.n + 2 * self.pad]
            self.F[q] = np.fft.rfft(np.pad(w, (max(0, -b), 0)), self.size)
        return self.F[q]

    def like(self, k):
        """-> [(parecido, compás, muestra donde empieza)] de más a menos parecido"""
        e, n = self.edges, int(round(self.lens[k] * self.lsr))
        a = int(round(e[k] * self.lsr))
        ref = self.low[max(0, a):a + n]
        power = float((ref ** 2).sum())
        if a < 0 or len(ref) < n or power < 1e-6 * n:
            return []
        R = np.conj(np.fft.rfft(ref, self.size))
        out = []
        for q in range(len(self.lens)):
            b = int(round(e[q] * self.lsr)) - self.pad
            if q == k or b < 0 or b + n + 2 * self.pad > len(self.low) or abs(self.lens[q] / self.lens[k] - 1) > 0.01:
                continue
            c = np.fft.irfft(self._wide(q) * R, self.size)[:2 * self.pad + 1]
            j = int(c.argmax())
            r = float(c[j] / np.sqrt(power * (self.cum[b + j + n] - self.cum[b + j]) + 1e-12))
            if r >= LIKE:
                out.append((r, q, self._exact(k, (b + j) * self.down)))
        return sorted(out, reverse=True)

    def _exact(self, k, b):
        """Afina el encaje a la muestra."""
        a, n, d = int(round(self.edges[k] * self.sr)), min(int(self.sr), int(self.lens[k] * self.sr)), 2 * self.down
        if b < d or b + n + d > len(self.x):
            return b
        w, ref = self.x[b - d:b + n + d], self.x[a:a + n]
        size = 2 ** int(np.ceil(np.log2(n + 2 * d)))
        c = np.fft.irfft(np.fft.rfft(w, size) * np.conj(np.fft.rfft(ref, size)), size)[:2 * d + 1]
        return b - d + int(c.argmax())


def consensus(x, vocals, sr, edges, bars):
    """x con los compases `bars` sustituidos por lo que tienen en común con sus repeticiones.

    Solo para los bucles: en la canción entera, las variaciones de la base que aparecen una vez acabarían en la voz.
    """
    find, vm = Finder(x, sr, edges), vocals.mean(1)
    xf = int(0.02 * sr)
    m = WIN + xf                    # margen a cada lado, para empalmar un compás con otro
    fade = np.sin(np.linspace(0, np.pi / 2, 2 * xf, dtype=np.float32))[:, None] ** 2

    def one(k):
        a, n = int(round(edges[k] * sr)), int(round((edges[k + 1] - edges[k]) * sr))
        if a < m or a + n + m > len(x):
            return None
        own, takes = vm[a:a + n], [x[a - m:a + n + m]]
        ours = float((own ** 2).sum()) + 1e-9
        for _, _, b in find.like(k):
            if len(takes) == TAKES:
                break
            if b < m or b + n + m > len(x):
                continue
            v = vm[b:b + n]
            if ours > 1e-6 * n and abs(float(v @ own)) > 0.5 * np.sqrt(ours * (float((v ** 2).sum()) + 1e-9)):
                continue            # la misma voz en el mismo sitio: sus restos también se repiten
            t = x[b - m:b + n + m]
            g = float((t * takes[0]).sum() / ((t ** 2).sum() + 1e-9))
            takes.append(t * np.float32(np.clip(g, 0.7, 1.4)))
        if len(takes) < 3:
            return None
        Z = np.stack([spec(t, sr) for t in takes])
        change = np.median(Z.real, 0) + 1j * np.median(Z.imag, 0) - Z[0]
        change *= np.minimum(1, LIMIT * np.abs(spec(vocals[a - m:a + n + m], sr)) / (np.abs(change) + 1e-9))
        w = np.ones((n + 2 * xf, 1), np.float32)            # entra y sale con un fundido centrado en la barra de compás
        w[:2 * xf], w[-2 * xf:] = fade, fade[::-1]
        return a - xf, wave(change, sr, n + 2 * m)[m - xf:m + n + xf] * w

    y = x
    with ThreadPoolExecutor(3) as pool:
        for r in pool.map(one, bars):
            if r is not None:
                y = x.copy() if y is x else y
                y[r[0]:r[0] + len(r[1])] += r[1]
    return y
