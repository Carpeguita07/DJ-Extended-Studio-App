"use strict";
const $ = id => document.getElementById(id);
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const C = {}; for (const n of ["voice", "inst", "drums", "bass", "other", "mix", "text", "soft", "line"]) C[n] = css("--" + n);
const STEMS = [["vocals", "Voz", C.voice], ["drums", "Batería", C.drums], ["bass", "Bajo", C.bass], ["other", "Melodía", C.other]];
const many = (n, one, more) => `${n.toLocaleString("es-ES")} ${n === 1 ? one : more}`;
const GAIN = 2; // los archivos internos se guardan a -6 dB

let song = null, params = null, pollTimer = 0, dirty = false, prefs = {}, autoFor = null, autoRender = false, place = "song";

// ---------- Servidor ----------
async function api(path, method = "GET", body) {
  const opt = { method };
  if (body instanceof FormData) opt.body = body;
  else if (body) { opt.body = JSON.stringify(body); opt.headers = { "Content-Type": "application/json" }; }
  const r = await fetch("/api/projects" + path, opt);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof j.detail === "string" ? j.detail : "Ha fallado la operación");
  return j;
}
function fail(e) { $("error").textContent = e ? e.message || String(e) : ""; $("error").hidden = !e; if (e && $("work").hidden) alert(e.message); }
const guard = fn => async (...a) => { fail(null); try { await fn(...a); } catch (e) { console.error(e); fail(e); } };

// ---------- Reproductor ----------
const player = {
  ctx: null, buffers: {}, loading: {}, nodes: [], gains: {}, src: "mix", playing: false, pos: 0, t0: 0, clickNext: 0,
  state: Object.fromEntries(STEMS.map(([k]) => [k, { mute: false, solo: false, vol: 1 }])),
  get duration() {
    if (this.src === "extended") return song?.extended?.duration || 0;
    return song?.duration || 0;
  },
  now() { return this.playing ? Math.min(this.duration, this.pos + Math.max(0, this.ctx.currentTime - this.t0)) : this.pos; },
  init() { if (!this.ctx) { this.ctx = new AudioContext(); this.out = this.ctx.createGain(); this.out.connect(this.ctx.destination); this.ear = this.ctx.createAnalyser(); this.ear.fftSize = 1024; this.out.connect(this.ear); } },
  async buffer(name) {
    this.init();
    const id = song.id, key = name === "extended" ? "extended" + song.extended.version : name;
    if (this.buffers[key]) return this.buffers[key];
    if (!this.loading[key]) this.loading[key] = (async () => {
      const r = await fetch(`/api/projects/${id}/audio/${name}`);
      if (!r.ok) throw new Error("No se ha podido cargar el audio");
      const b = await this.ctx.decodeAudioData(await r.arrayBuffer());
      if (song?.id === id) { if (name === "extended") for (const k in this.buffers) if (k.startsWith("extended")) delete this.buffers[k]; this.buffers[key] = b; }
      return b;
    })().finally(() => delete this.loading[key]);
    return this.loading[key];
  },
  names() { return this.src === "stems" ? STEMS.map(s => s[0]) : [this.src]; },
  level(k) {
    if (this.src !== "stems") return GAIN;
    const s = this.state, any = Object.values(s).some(x => x.solo);
    return (any ? s[k].solo : !s[k].mute) ? GAIN * s[k].vol : 0;
  },
  mix() { if (this.src === "stems") for (const k in this.gains) this.gains[k].gain.setTargetAtTime(this.level(k), this.ctx.currentTime, 0.01); },
  token: 0,
  async play(at = this.now()) {
    const tk = ++this.token; this.stopNodes(); this.playing = false; this.pos = at;
    $("play").disabled = true;
    try {
      const names = this.names(), bufs = await Promise.all(names.map(n => this.buffer(n)));
      if (tk !== this.token) return;
      await this.ctx.resume();
      if (at >= this.duration - 0.05) at = 0;
      this.pos = at; this.t0 = this.ctx.currentTime + 0.06; this.gains = {};
      names.forEach((n, i) => {
        const s = this.ctx.createBufferSource(), g = this.ctx.createGain();
        s.buffer = bufs[i]; g.gain.value = this.level(n); s.connect(g).connect(this.out); s.start(this.t0, at);
        this.nodes.push(s); this.gains[n] = g;
      });
      this.playing = true; this.clickNext = at;
    } finally { if (tk === this.token) $("play").disabled = false; ui(); }
  },
  stopNodes() { this.nodes.forEach(n => { try { n.stop(); } catch { } n.disconnect(); }); this.nodes = []; this.gains = {}; },
  pause() { this.token++; this.pos = this.now(); this.playing = false; this.stopNodes(); $("play").disabled = false; ui(); },
  seek(t) { t = Math.max(0, Math.min(this.duration, t)); if (this.playing) this.play(t); else this.pos = t; },
  clear() { this.pause(); this.pos = 0; this.buffers = {}; this.loading = {}; this.src = "mix"; },
  tick() { // metrónomo programado con el mismo reloj que el audio
    if (!this.playing) return;
    if (this.now() >= this.duration - 0.01) { this.pause(); this.pos = 0; return; }
    if ($("click").getAttribute("aria-pressed") !== "true") { this.clickNext = this.now(); return; }
    const until = this.now() + 0.15;
    for (const [t, d] of beatTimes()) if (t >= this.clickNext && t < until) {
      const when = this.t0 + t - this.pos; if (when < this.ctx.currentTime - 0.005) continue;
      const o = this.ctx.createOscillator(), g = this.ctx.createGain();
      o.frequency.value = d ? 1800 : 1100; g.gain.setValueAtTime(d ? .7 : .4, when); g.gain.exponentialRampToValueAtTime(.001, when + .035);
      o.connect(g).connect(this.out); o.start(when); o.stop(when + .04); this.nodes.push(o);
    }
    this.clickNext = until;
  },
};
function beatTimes() {
  const g = song.grid; if (!g) return [];
  const pos = positions();
  if (player.src !== "extended") return g.beats.map((t, i) => [t, pos[i] === 0]);
  const s = song.extended.sections, o = song.extended.original, sr = song.sr, out = [];
  const main = s.find(x => x.kind === "original"), shift = (o.out_start - o.src_start) / sr;
  const intro = s.find(x => x.kind === "intro"), outro = s.find(x => x.kind === "outro");
  if (intro) for (let i = 0; i < intro.bars * 4; i++) out.push([i * intro.end / intro.bars / 4, i % 4 === 0]);
  g.beats.forEach((t, i) => { const u = t + shift; if (u >= main.start - .002 && u < main.end - .02) out.push([u, pos[i] === 0]); });
  if (outro) for (let i = 0; i < outro.bars * 4; i++) out.push([outro.start + i * outro.bar / 4, i % 4 === 0]);
  return out;
}

// ---------- Grid ----------
function edges() { // misma regla que bar_edges() en el servidor
  const g = song.grid; if (edges.of === g) return edges.v;
  const b = g.beats, beat = median(gaps(b.slice(-9))), all = b.concat([1, 2, 3, 4].map(i => b[b.length - 1] + beat * i));
  const pos = positions(all.length), e = all.filter((_, i) => pos[i] === 0), lim = b[b.length - 1] + beat * .5;
  edges.of = g; return edges.v = e.slice(0, e.filter(t => t < lim).length + 1);
}
const gaps = b => b.slice(1).map((t, i) => t - b[i]), median = a => a.slice().sort((x, y) => x - y)[a.length >> 1];
function positions(n = song.grid.beats.length) { // posición 0-3 en el compás: se cuenta desde cada marca
  const g = song.grid; if (positions.of === g && positions.v.length === n) return positions.v;
  const m = g.marks, v = []; let k = 0;
  for (let i = 0; i < n; i++) { while (k + 1 < m.length && m[k + 1] <= i) k++; v.push((((i - m[k]) % 4) + 4) % 4); }
  positions.of = g; return positions.v = v;
}
function barLen() { const g = song.grid; if (barLen.of !== g) { barLen.of = g; barLen.v = median(gaps(g.beats)) * 4; } return barLen.v; }
const here = () => player.src === "extended" ? 0 : player.now();
function sectionAt(t) { const s = song.grid.sections; let k = 0; while (k + 1 < s.length && s[k + 1].start <= t + .02) k++; return k; }
let saveTimer = 0, savePending = false, saveSuggest = false;
function changeGrid(g, resuggest) {
  song.grid = { ...song.grid, ...g }; saveSuggest ||= resuggest; savePending = true; dirty = true; ui();
  clearTimeout(saveTimer); saveTimer = setTimeout(guard(flushGrid), 500);
}
async function flushGrid() {
  if (!savePending) return;
  clearTimeout(saveTimer); savePending = false; const rs = saveSuggest; saveSuggest = false;
  const id = song.id, sent = song.grid, m = await api(`/${id}/grid`, "PUT", { ...sent, resuggest: rs });
  if (song?.id !== id) return;
  if (rs && m.suggest && !savePending) { song.suggest = m.suggest; song.params = null; params = initial(song); dirty = true; ui(); }
}
function regenerate(bpm) { // solo cambia la sección donde está el cursor
  const g = song.grid, n = sectionAt(here()), one = g.sections.length === 1, p = 60 / bpm, pos = positions();
  const t0 = one ? -.06 : g.sections[n].start - .001, t1 = n + 1 < g.sections.length ? g.sections[n + 1].start - .4 * p : song.duration;
  const inside = i => g.beats[i] >= t0 && (n + 1 >= g.sections.length || g.beats[i] < g.sections[n + 1].start - .001);
  let ai = g.beats.findIndex((_, i) => inside(i) && pos[i] === 0); if (ai < 0) ai = g.beats.findIndex((_, i) => inside(i));
  const a = g.beats[ai], beats = []; for (let k = Math.ceil((t0 - a) / p - 1e-6); a + k * p < t1; k++) beats.push(a + k * p);
  const before = g.beats.filter((_, i) => !inside(i) && g.beats[i] < a), after = g.beats.filter((_, i) => !inside(i) && g.beats[i] > a);
  const all = [...before, ...beats, ...after], at = t => all.reduce((m, v, i) => Math.abs(v - t) < Math.abs(all[m] - t) ? i : m, 0);
  const keep = g.marks.filter(m => !inside(m)).map(m => at(g.beats[m])); if (after.length) keep.push(at(after[after.findIndex((_, i) => pos[g.beats.length - after.length + i] === 0)] ?? after[0]));
  const sections = g.sections.map((s, i) => i === n ? { ...s, bpm } : s);
  changeGrid({ beats: all, sections, bpm: one || g.bpm === g.sections[n].bpm ? bpm : g.bpm, constant: one, free: one ? false : g.free, marks: tidy([...keep, at(a)]) }, true);
}
const tidy = m => [...new Set(m)].sort((a, b) => a - b);
const shiftMs = ms => changeGrid({ beats: song.grid.beats.map(b => b + ms / 1000), sections: song.grid.sections.map(s => ({ ...s, start: s.start + ms / 1000 })) }, false);
function shiftBar(d) { // mueve el compás 1 de la sección donde está el cursor
  const g = song.grid, n = sectionAt(here()), s = g.sections, lo = n ? g.beats.findIndex(b => b >= s[n].start - .02) : -1, hi = n + 1 < s.length ? g.beats.findIndex(b => b >= s[n + 1].start - .02) : Infinity;
  const pos = positions(), own = g.marks.filter(m => m >= lo && m < hi), rest = g.marks.filter(m => !(m >= lo && m < hi));
  if (hi < Infinity && !rest.some(m => m >= hi && m < hi + 4)) { let q = hi; while (pos[q] !== 0) q++; rest.push(q); } // la siguiente no se mueve
  const base = own.length ? own : [lo + (4 - pos[lo]) % 4];
  changeGrid({ marks: tidy([...rest, ...base.map(m => { const v = m + d; return v < Math.max(lo, 0) ? v + 4 : v; })]) }, true);
}
$("here").onclick = () => { // fija un comienzo de compás en el tiempo más cercano al cursor
  const g = song.grid, t = here(), i = g.beats.reduce((m, v, j) => Math.abs(v - t) < Math.abs(g.beats[m] - t) ? j : m, 0);
  if (positions()[i] === 0) return;
  const first = positions().indexOf(0), marks = g.marks[0] > i ? [first, ...g.marks] : g.marks;
  changeGrid({ marks: tidy([...marks.filter(m => m < i - 3 || m > i + 3), i]) }, true);
};
$("msL").onclick = e => shiftMs(e.shiftKey ? -10 : -1);
$("msR").onclick = e => shiftMs(e.shiftKey ? 10 : 1);
$("beatL").onclick = () => shiftBar(-1);
$("beatR").onclick = () => shiftBar(1);
$("bpm").onchange = e => { const v = +e.target.value; if (v >= 40 && v <= 240) regenerate(v); else ui(); };
$("double").onclick = () => {
  const b = song.grid.beats, n = []; b.forEach((t, i) => { n.push(t); if (i < b.length - 1) n.push((t + b[i + 1]) / 2); });
  const g = song.grid; changeGrid({ beats: n, bpm: g.bpm * 2, sections: g.sections.map(s => ({ ...s, bpm: s.bpm * 2 })), marks: g.marks.map(m => m * 2) }, true);
};
$("half").onclick = () => {
  const g = song.grid, pos = positions(), keep = g.beats.map((_, i) => pos[i] % 2 === 0), idx = []; let c = 0; keep.forEach((k, i) => idx[i] = k ? c++ : c);
  changeGrid({ beats: g.beats.filter((_, i) => keep[i]), bpm: g.bpm / 2, sections: g.sections.map(s => ({ ...s, bpm: s.bpm / 2 })), marks: tidy(g.marks.map(m => idx[m])) }, true);
};
$("reset").onclick = () => changeGrid({ ...song.auto_grid }, true);
$("click").onclick = e => e.target.setAttribute("aria-pressed", e.target.getAttribute("aria-pressed") !== "true");

// ---------- Forma de onda ----------
// Arriba, la onda ampliada: el cursor está fijo en el centro y la canción pasa por debajo.
// Abajo, la canción entera, con las zonas que usa la extended.
const cv = $("wave"), g2 = cv.getContext("2d"), ov = $("over"), g3 = ov.getContext("2d");
const FONT = "12px Bahnschrift, 'Segoe UI', sans-serif", RED = "#ff3b3b", GREY = "rgba(200,207,216,.72)";
const LANE = 22, TOP = 22, SPAN = 9;
let span = Math.min(60, Math.max(2, +localStorage.span || SPAN)), vis = 0, stale = true, drag = null, waves = {}, waveBusy = {};

const waveKey = () => player.src === "extended" ? "extended" + song.extended.version : "mix";
async function loadWave() {
  const id = song.id, key = waveKey(), name = player.src === "extended" ? "extended" : "mix";
  if (waves[key] || waveBusy[key]) return;
  waveBusy[key] = true;
  try {
    const w = await analyseBands(await player.buffer(name));
    if (song?.id !== id) return;
    if (name === "extended") for (const k in waves) if (k !== "mix") delete waves[k];
    waves[key] = w; stale = true;
  } finally { delete waveBusy[key]; }
}
async function analyseBands(buf) { // graves, medios y agudos: el color de cada columna
  const sr = 22050, o = new OfflineAudioContext(4, Math.ceil(buf.duration * sr), sr), src = o.createBufferSource(), mono = o.createGain(), join = o.createChannelMerger(4);
  src.buffer = buf; mono.channelCount = 1; mono.channelCountMode = "explicit"; src.connect(mono); mono.connect(join, 0, 0);
  [[["lowpass", 180], ["lowpass", 180]], [["highpass", 250], ["lowpass", 2200]], [["highpass", 3000], ["highpass", 3000]]].forEach((chain, i) => {
    let n = mono; for (const [type, f] of chain) { const b = o.createBiquadFilter(); b.type = type; b.frequency.value = f; n.connect(b); n = b; } n.connect(join, 0, i + 1);
  });
  join.connect(o.destination); src.start(); const r = await o.startRendering(), step = 64, n = Math.ceil(r.length / step);
  const band = [0, 1, 2, 3].map(c => {
    const d = r.getChannelData(c), v = new Float32Array(n), decay = c === 1 ? .84 : .72; let e = 0;
    for (let i = 0; i < n; i++) { let m = 0; for (let j = i * step, q = Math.min(d.length, j + step); j < q; j++) { const a = Math.abs(d[j]); if (a > m) m = a; } e = Math.max(m, e * decay); v[i] = e; }
    const top = Float32Array.from(v).sort()[Math.floor(n * (c ? .96 : .995))] || 1; for (let i = 0; i < n; i++) v[i] = Math.min(1, v[i] / top);
    return v;
  });
  return { rate: sr / step, n, band, tiles: new Map() };
}
function column(g, w, i0, i1, x, mid, half) { // una columna de píxeles: alto = nivel, color = mezcla de bandas
  i0 = Math.max(0, i0); i1 = Math.min(w.n, Math.max(i0 + 1, i1)); if (i0 >= w.n) return;
  const [A, L, M, H] = w.band; let a = 0, l = 0, m = 0, h = 0, k = 0;
  for (let i = i0; i < i1; i++) if (A[i] > a) a = A[i];
  for (let i = Math.max(0, i0 - 4), q = Math.min(w.n, i1 + 4); i < q; i++, k++) { l += L[i]; m += M[i]; h += H[i]; } // color algo suavizado
  const y = Math.max(.5, a * (.3 + .7 * Math.min(1, (.55 * l + .4 * m + .25 * h) / k)) * half);
  l = l ** 2.4 * 1.15; m = m ** 2.4; h = h ** 2.4; const t = (l + m + h) / 1.18 || 1, c = (r, u, b) => Math.round(Math.min(255, (r * l + u * m + b * h) / t));
  g.fillStyle = `rgb(${c(240, 40, 55)},${c(48, 195, 120)},${c(45, 85, 255)})`; g.fillRect(x, mid - y, 1, 2 * y); // graves rojo, medios verde, agudos azul
}
const TILE = 512;
function tile(w, k, scale, H) { // la onda se dibuja por trozos una sola vez: desplazarla casi no cuesta
  const key = `${k}|${scale}|${H}`; let c = w.tiles.get(key); if (c) return c;
  if (w.tiles.size > 60) w.tiles.clear();
  c = document.createElement("canvas"); c.width = TILE; c.height = H; const g = c.getContext("2d");
  for (let x = 0; x < TILE; x++) { const p = k * TILE + x; if (p >= 0) column(g, w, Math.floor(p / scale * w.rate), Math.floor((p + 1) / scale * w.rate), x, H / 2, H / 2 - 1); }
  w.tiles.set(key, c); return c;
}
function lines() { // [tiempo, es compás, nº de compás, tiempo dentro del compás]
  const key = waveKey(); if (lines.g === song.grid && lines.k === key) return lines.v;
  let bar = 0, beat = 0; lines.g = song.grid; lines.k = key;
  return lines.v = beatTimes().map(([t, d]) => { if (d) { bar++; beat = 0; } return [t, d, bar, ++beat]; });
}
function lineAt(t) { const l = lines(); let a = 0, b = l.length; while (a < b) { const m = (a + b) >> 1; if (l[m][0] <= t) a = m + 1; else b = m; } return a - 1; }
function regions() {
  if (!params || !song.separated || player.src === "extended") return [];
  const e = edges(), n = e.length - 1, r = [], uses = (...s) => s.includes(params.intro_style) || s.includes(params.outro_style);
  const reg = (k, len, lane, label, color) => { const l = Math.min(params[len], n), s = Math.max(0, Math.min(params[k], n - l)); r.push({ k, s, l, a: e[s], b: e[s + l], lane, label, color }); };
  if (uses("instrumental", "progresiva", "regresiva", "bateria") || params.outro_style === "voz_bateria") reg("inst_src", "inst_len", 0, "Base", C.inst);
  if (["acapella", "voz_bateria"].includes(params.outro_style)) reg("voice_src", "voice_len", 1, "Voz", C.voice);
  return r;
}
function flags() { // marcas de entrada y salida del original
  if (!params || !song.separated || player.src === "extended") return [];
  const e = edges(), n = e.length - 1, f = [];
  if (params.intro_style !== "ninguna") f.push({ k: "entry", t: e[Math.min(params.entry, n - 1)], label: "Entra", side: 1 });
  if (params.outro_style !== "ninguna") f.push({ k: "exit", t: e[Math.min(params.exit, n)], label: "Sale", side: -1 });
  return f;
}
function parts() { // tramos de la extended
  if (player.src !== "extended") return [];
  const s = { intro: ["Intro", C.inst], original: ["Original", C.mix], outro: ["Outro", C.voice] };
  return song.extended.sections.map(q => ({ a: q.start, b: q.end, label: s[q.kind][0], color: s[q.kind][1] }));
}
function fit(c, g) {
  const d = devicePixelRatio || 1, w = c.clientWidth, h = c.clientHeight, W = Math.round(w * d), H = Math.round(h * d);
  if (c.width !== W || c.height !== H) { c.width = W; c.height = H; } g.setTransform(d, 0, 0, d, 0, 0); g.clearRect(0, 0, w, h); g.font = FONT; g.textBaseline = "middle"; return [w, h, d];
}
function flag(g, f, x, y, h) {
  g.fillStyle = "#fff"; g.fillRect(x - 1, y, 2, h); g.fillRect(f.side > 0 ? x : x - 46, y, 46, 18); g.fillStyle = "#0b0d12"; g.fillText(f.label, f.side > 0 ? x + 7 : x - 39, y + 10);
}
function draw() {
  const [w, h, d] = fit(cv, g2); if (!w) return;
  const scale = w * d / span, off = Math.round((vis - span / 2) * scale), X = t => (Math.round(t * scale) - off) / d, W = waves[waveKey()], wh = h - TOP * 2;
  const g = song.grid, a = vis - span / 2, b = vis + span / 2;
  if (g && player.src !== "extended" && g.sections.length > 1) g.sections.forEach((s, i) => { if (i % 2) { const x = X(s.start); g2.fillStyle = "#1b2130"; g2.fillRect(x, 0, X(g.sections[i + 1]?.start ?? song.duration) - x, h); } });
  if (W) for (let k = Math.floor(off / TILE); k * TILE < off + w * d; k++) { if (k >= 0 && k * TILE / scale < W.n / W.rate) g2.drawImage(tile(W, k, scale, Math.round(wh * d)), (k * TILE - off) / d, TOP, TILE / d, wh); }
  else { g2.fillStyle = C.soft; g2.fillText("Cargando la onda…", 14, h / 2); }
  if (g) {
    const l = lines(), px = w / span * barLen(); let every = 1; while (px * every < 40) every *= 2;
    for (let i = Math.max(0, lineAt(a)); i < l.length && l[i][0] <= b; i++) {
      const [t, down, bar] = l[i], x = X(t);
      if (down) {
        const main = (bar - 1) % every === 0; g2.globalAlpha = main ? 1 : .5; g2.fillStyle = "#0b0c0e"; g2.fillRect(x - 3, TOP, 6, wh);
        g2.fillStyle = RED; g2.fillRect(x - 1, TOP - 6, 2, wh + 12); g2.fillRect(x - 3, TOP - 6, 6, 6); g2.fillRect(x - 3, TOP + wh, 6, 6); g2.globalAlpha = 1;
        if (main) { g2.fillStyle = C.text; g2.fillText(bar, x + 6, TOP / 2 - 1); }
      } else if (px > 60) { g2.fillStyle = "rgba(11,12,14,.75)"; g2.fillRect(x - 1.5, TOP, 3, wh); g2.fillStyle = GREY; g2.fillRect(x - .5, TOP, 1, wh); g2.fillStyle = "#c3cad3"; g2.fillRect(x - .5, TOP - 4, 1, 5); g2.fillRect(x - .5, TOP + wh - 1, 1, 5); }
    }
  }
  for (const p of parts()) { const x0 = Math.max(0, X(p.a)), x1 = Math.min(w, X(p.b)); if (x1 > x0) { g2.fillStyle = p.color; g2.fillRect(x0, h - 14, x1 - x0, 14); if (x1 - x0 > 60) { g2.fillStyle = "#0b0d12"; g2.fillText(p.label, x0 + 7, h - 7); } } }
  cueFlags(g2, X, w, TOP + wh - 15, wh, TOP);
  for (const f of flags()) { const x = X(f.t); if (x > -50 && x < w + 50) flag(g2, f, x, TOP, wh); }
  const c = Math.round(w / 2); g2.fillStyle = "#fff"; g2.fillRect(c - 1, 0, 2, h); // cursor
  g2.beginPath(); g2.moveTo(c - 7, 0); g2.lineTo(c + 7, 0); g2.lineTo(c, 9); g2.moveTo(c - 7, h); g2.lineTo(c + 7, h); g2.lineTo(c, h - 9); g2.fill();
}
const OW = 64; // alto de la onda en la vista general
function drawOver() {
  const [w, h, d] = fit(ov, g3); if (!w) return; const D = player.duration || 1, X = t => t / D * w, W = waves[waveKey()];
  if (W) {
    const key = `${ov.width}`; if (W.overKey !== key) {
      const c = document.createElement("canvas"); c.width = ov.width; c.height = Math.round(OW * d); const g = c.getContext("2d"), s = D * W.rate / c.width;
      for (let x = 0; x < c.width; x++) column(g, W, Math.floor(x * s), Math.floor((x + 1) * s), x, c.height / 2, c.height / 2 - 1);
      W.over = c; W.overKey = key;
    }
    g3.drawImage(W.over, 0, 0, w, OW);
  }
  for (const p of parts()) { g3.fillStyle = p.color; g3.fillRect(X(p.a), OW + 5, X(p.b) - X(p.a) - 2, LANE - 4); g3.fillStyle = "#0b0d12"; g3.fillText(p.label, X(p.a) + 7, OW + 5 + 9); }
  const f = flags(); g3.fillStyle = "rgba(19,21,24,.74)";
  for (const q of f) { const x = X(q.t); if (q.side > 0) g3.fillRect(0, 0, x, OW); else g3.fillRect(x, 0, w - x, OW); }
  for (const r of regions()) {
    const y = OW + 5 + r.lane * LANE, a = X(r.a), b = X(r.b); g3.fillStyle = r.color; g3.beginPath(); g3.roundRect(a, y, Math.max(6, b - a), LANE - 4, 4); g3.fill();
    if (b - a > 40) { g3.fillStyle = "#0b0d12"; g3.fillText(r.label, a + 7, y + 9); } else if (b < w - 40) g3.fillText(r.label, b + 5, y + 9); else g3.fillText(r.label, a - 32, y + 9);
  }
  cueFlags(g3, X, w, OW - 15, OW, 0); for (const q of f) flag(g3, q, X(q.t), 0, OW);
  g3.strokeStyle = "rgba(255,255,255,.75)"; g3.lineWidth = 1; g3.strokeRect(X(vis - span / 2) + .5, .5, X(span), OW - 1); g3.fillStyle = "#fff"; g3.fillRect(X(vis) - 1, 0, 2, OW);
}
function setSpan(s) { span = Math.max(2, Math.min(60, s)); localStorage.span = span; stale = true; }
$("zin").onclick = () => setSpan(span / 1.5);
$("zout").onclick = () => setSpan(span * 1.5);
$("zfit").onclick = () => setSpan(SPAN);
cv.addEventListener("wheel", e => { e.preventDefault(); setSpan(span * (e.deltaY > 0 ? 1.2 : 1 / 1.2)); }, { passive: false });
const mainT = x => vis - span / 2 + x / cv.clientWidth * span, overT = x => x / ov.clientWidth * player.duration;
function hitFlag(x, y, toX, y0, h) { return flags().find(f => { const q = toX(f.t), tag = y >= y0 && y < y0 + 20; return y >= y0 && y < y0 + h && (f.side > 0 ? x >= q - 6 && x <= q + (tag ? 46 : 6) : x <= q + 6 && x >= q - (tag ? 46 : 6)); }); }
function hit(over, x, y) {
  if (!over) return hitFlag(x, y, t => (t - vis + span / 2) / span * cv.clientWidth, TOP, cv.clientHeight - TOP * 2);
  const X = t => t / player.duration * ov.clientWidth;
  return regions().find(r => { const ry = OW + 5 + r.lane * LANE; return y >= ry && y < ry + LANE && x >= X(r.a) - 5 && x <= Math.max(X(r.b), X(r.a) + 40); }) || hitFlag(x, y, X, 0, OW);
}
function moveMark(h, t) { // arrastra una marca o zona hasta el compás más cercano
  const ed = edges(), n = ed.length - 1; let i = 0; ed.forEach((v, j) => { if (Math.abs(v - t) < Math.abs(ed[i] - t)) i = j; });
  i = h.k === "entry" ? Math.min(i, params.exit - 1) : h.k === "exit" ? Math.max(i, params.entry + 1) : Math.min(i, n - h.l);
  if (params[h.k] !== i) { params[h.k] = i; dirty = true; ui(); }
}
for (const c of [cv, ov]) {
  const over = c === ov, T = over ? overT : mainT;
  c.onpointerdown = e => { if (e.button) return; c.setPointerCapture(e.pointerId); const h = hit(over, e.offsetX, e.offsetY); drag = { c, h, x: e.offsetX, pos: player.now(), moved: false, was: player.playing, grab: h ? T(e.offsetX) - (h.t ?? h.a) : 0 }; };
  c.onpointermove = e => {
    if (!drag || drag.c !== c) { const h = hit(over, e.offsetX, e.offsetY); c.style.cursor = h ? (h.a !== undefined ? "grab" : "ew-resize") : over ? "pointer" : "grab"; return; }
    if (Math.abs(e.offsetX - drag.x) > 3 && !drag.moved) { drag.moved = true; if (!drag.h && player.playing) player.pause(); }
    if (!drag.moved) return;
    if (drag.h) moveMark(drag.h, T(e.offsetX) - drag.grab);
    else player.pos = Math.max(0, Math.min(player.duration, over ? T(e.offsetX) : drag.pos - (e.offsetX - drag.x) / cv.clientWidth * span));
  };
  c.onpointerup = e => {
    const q = drag; drag = null; if (!q || q.c !== c) return;
    if (q.moved) { if (!q.h && q.was) guard(() => player.play())(); }
    else if (q.h?.a !== undefined) guard(() => player.play(q.h.a))();
    else player.seek(T(e.offsetX));
  };
  c.onpointercancel = () => drag = null;
}
new ResizeObserver(() => stale = true).observe($("wavebox")); addEventListener("resize", () => { if (!$("empty").hidden) hero(); });

// ---------- Interfaz ----------
const FIELDS = ["mix_bars", "intro_style", "intro_bars", "inst_len", "outro_style", "outro_bars", "voice_len"];
const initial = m => m.suggest ? { mix_bars: 4, ...m.suggest, ...(m.params || {}) } : null;
const mmss = t => `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, "0")}`;
for (const f of FIELDS) $(f).onchange = e => { params[f] = f.endsWith("style") ? e.target.value : +e.target.value; dirty = true; ui(); };
function setOption(sel, v) { if (![...sel.options].some(o => o.value === String(v))) sel.add(new Option(sel.id.endsWith("bars") ? v : `${v} compases`, v)); sel.value = v; }

function steps(busy) { // en qué punto está la canción y qué toca ahora
  const g = song.grid, j = song.job, done = song.extended && !dirty;
  const n = !g ? 1 : !song.separated && !busy ? 2 : done ? 4 : 3;
  [...$("steps").children].forEach((li, i) => { li.classList.toggle("done", i + 1 < n); if (i + 1 === n) li.setAttribute("aria-current", "step"); else li.removeAttribute("aria-current"); });
  $("steps").hidden = place !== "song";
  $("next").textContent = place === "batch" && !busy && !song.separated && g ? "Comprueba el BPM y el compás 1 con el metrónomo. Si algo no cuadra, corrígelo aquí: se usará al crearla." : !g ? "Buscando el BPM y los compases…"
    : busy ? "Trabajando. Puedes escuchar la canción mientras tanto."
    : n === 2 ? "Pulsa ▶ y Metrónomo: las líneas rojas deben caer en el primer golpe de cada compás. Si está bien, elige abajo: crear la extended o separar las pistas."
    : n === 3 && !song.extended ? "Las pistas ya están listas para descargar. Si también quieres la extended, pulsa «Crear extended»."
    : n === 3 ? `Elige intro y outro y pulsa «Actualizar extended».`
    : "Ya está. Escúchala con ▶ y pulsa «Descargar extended».";
}
// ---------- Tonalidad ----------
const NOTES = { "8B": "Do mayor", "3B": "Re♭ mayor", "10B": "Re mayor", "5B": "Mi♭ mayor", "12B": "Mi mayor", "7B": "Fa mayor", "2B": "Fa♯ mayor", "9B": "Sol mayor", "4B": "La♭ mayor", "11B": "La mayor", "6B": "Si♭ mayor", "1B": "Si mayor", "5A": "Do menor", "12A": "Re♭ menor", "7A": "Re menor", "2A": "Mi♭ menor", "9A": "Mi menor", "4A": "Fa menor", "11A": "Fa♯ menor", "6A": "Sol menor", "1A": "La♭ menor", "8A": "La menor", "3A": "Si♭ menor", "10A": "Si menor" };
const keyHue = k => (parseInt(k) * 30 + 140) % 360;
for (let n = 1; n <= 12; n++) for (const s of "AB") $("key").add(new Option(`${n}${s} · ${NOTES[n + s]}`, n + s));
function keyField(busy) {
  const k = song.key; $("keybox").hidden = $("keyinfo").hidden = !k; if (!k) return;
  const auto = k.own && k.auto, first = $("key").options[0]; if (first.value === "") first.remove(); if (auto) $("key").add(new Option(`Detectada: ${k.auto.camelot}`, ""), 0);
  $("key").value = k.camelot; $("key").disabled = busy; $("key").style.setProperty("--h", keyHue(k.camelot));
  $("keyinfo").classList.toggle("warn", !k.own && k.level === "baja");
  $("keyinfo").textContent = `${k.camelot}, ${k.name}. ` + (k.own ? "La has elegido tú. " : k.level === "alta" ? "Los tres métodos coinciden. " : k.level === "media" ? `Bastante segura; la otra opción es ${k.second}. ` : `Dudosa: también podría ser ${k.second}. Compruébala de oído. `) + `Mezcla bien con ${k.friends.slice(0, 2).join(", ")} y ${k.friends[2]}.`;
}
$("key").onchange = guard(async e => { const id = song.id, m = await api(`/${id}/key`, "PUT", { camelot: e.target.value }); if (song?.id !== id) return; song.key = m.key; ui(); list(); if (batch.items.length) bpoll(); });
const live = j => !!j && ["queued", "running"].includes(j.state);
function ui() {
  if (!song) return;
  stale = true;
  const wait = batch.items.find(i => i.id === song.id && ["queued", "running"].includes(i.state)), job = wait && !live(song.job) ? { kind: "batch", state: wait.state, message: wait.message, progress: wait.progress } : song.job, busy = live(job), g = song.grid, rendering = busy && job.kind === "render";
  $("name").textContent = song.name; keyField(busy);
  $("facts").textContent = [mmss(song.duration), `${song.sr / 1000} kHz`.replace(".", ","), song.lossy ? "Archivo comprimido: la extended conserva su calidad, pero no puede superarla" : "Sin pérdida", song.remembered && !song.saved && "Análisis recuperado de la última vez"].filter(Boolean).join(" · ");
  $("job").hidden = !busy || (rendering && !autoRender); $("rjob").hidden = !rendering;
  if (rendering) { $("rmsg").textContent = job.message; $("rpct").textContent = `${Math.round(job.progress * 100)} %`; $("rbar").value = job.progress; }
  if (busy) {
    $("jobmsg").textContent = job.message; const p = job.progress, el = job.started ? Date.now() / 1000 - job.started : 0;
    $("jobpct").textContent = job.kind !== "analysis" ? `${Math.round(p * 100)} %` + (job.kind === "separation" && p > .08 && el > 10 ? ` · quedan unos ${mmss(el / p * (1 - p))}` : "") : "";
    if (job.kind !== "analysis") $("jobbar").value = p; else $("jobbar").removeAttribute("value");
  }
  $("gridbar").hidden = $("findings").hidden = !g;
  if (g) {
    bpmField();
    const low = g.bar_confidence < .8 || (!g.free && g.beat_confidence < .7), el = $("conf"); el.classList.toggle("warn", low);
    el.textContent = g.free ? "Sin tempo fijo: el grid sigue cada tiempo, revísalo" : g.sections.length > 1 ? "Cambia de beat: " + g.sections.map(s => +s.bpm.toFixed(2)).join(" → ") + (low ? ". Revisa los compases" : "") : low ? "Revisa el compás 1 con el metrónomo" : "Tempo constante, grid fiable";
    for (const id of ["half", "double", "beatL", "beatR", "msL", "msR", "bpm", "reset", "here"]) $(id).disabled = busy;
  }
  $("here").disabled ||= player.src === "extended";
  steps(busy);
  const split = !!song.separated && !!params; // cada función tiene su panel y su botón
  $("tools").hidden = !g; $("extneed").hidden = $("stemneed").hidden = split; $("extready").hidden = $("stemready").hidden = !split;
  $("make").disabled = $("separate").disabled = busy; $("speed").hidden = !g || split;
  if (params) {
    FIELDS.forEach(f => { setOption($(f), params[f]); $(f).disabled = rendering; });
    $("intro_bars").disabled ||= params.intro_style === "ninguna"; $("outro_bars").disabled ||= params.outro_style === "ninguna";
    $("voice_len").disabled ||= !["acapella", "voz_bateria"].includes(params.outro_style);
    strip();
  }
  $("render").disabled = $("auto").disabled = busy;
  $("render").textContent = rendering ? "Creando…" : song.extended ? (dirty ? "Actualizar extended" : "Volver a crear") : "Crear extended";
  $("again").hidden = song.separated === "max"; $("again").disabled = busy; $("again").textContent = song.separated === "fast" ? "Separar otra vez en calidad alta" : "Separar otra vez en calidad máxima";
  const ready = !!song.extended && !dirty; $("render").classList.toggle("primary", !ready); $("dlext").classList.toggle("primary", ready);
  $("dlext").hidden = $("fmtxl").hidden = !song.extended || dirty; hotui(busy); bnav();
  $("player").hidden = $("work").hidden; $("keep").textContent = song.saved ? "Guardada ✓" : "Guardar"; $("keep").setAttribute("aria-pressed", song.saved); $("savednote").textContent = song.saved ? "" : "Se borra al cerrar; el análisis se recuerda"; $("remove").disabled = busy;
  document.querySelectorAll("[data-src]").forEach(b => { b.setAttribute("aria-pressed", b.dataset.src === player.src); b.disabled = b.dataset.src === "stems" ? !song.separated : b.dataset.src === "extended" ? !song.extended : false; });
  $("jumps").hidden = !song.extended || player.src !== "extended";
  $("playicon").textContent = player.playing ? "❚❚" : "▶"; document.body.classList.toggle("playing", player.playing); $("play").setAttribute("aria-label", player.playing ? "Pausa" : "Reproducir");
  const heard = player.src === "stems", solo = STEMS.filter(([k]) => player.state[k].solo).map(([k]) => k), inst = solo.join() === "drums,bass,other";
  document.querySelectorAll("#stemlist [data-act]").forEach(b => { const k = b.dataset.k; const on = k === "instrumental" ? inst : player.state[k][b.dataset.act]; b.setAttribute("aria-pressed", on); if (b.dataset.act === "mute") b.textContent = on ? "Quitada" : "Quitar"; });
  document.querySelectorAll("#stemlist li").forEach(li => { const k = li.dataset.row; li.classList.toggle("off", heard && (k === "instrumental" ? solo.length > 0 && !inst : !player.level(k))); });
  $("allstems").disabled = !STEMS.some(([k]) => { const s = player.state[k]; return s.solo || s.mute || s.vol !== 1; });
}
const hotSet = () => player.src === "extended" ? song.extended?.hot : song.hot;
function padBox(list, make, empty) { // ocho pads: los que tienen punto y los libres
  return (song?.pads || clib?.pads || csongs.pads || []).map((p, k) => {
    const q = list.find(x => x.key === p.key), d = document.createElement("div"), pad = "ABCDEFGH"[k]; d.className = "pad";
    if (!q) { d.classList.add("none"); if (empty) empty(d, p, pad); else d.textContent = pad; return d; }
    const g = document.createElement("button"), b = document.createElement("b"), v = document.createElement("span"), h = document.createElement("time");
    d.style.setProperty("--pad", `rgb(${q.color})`); g.className = "go"; b.textContent = pad; v.textContent = q.name; h.textContent = mmss(q.time); g.append(b, v, h); g.title = "Escuchar desde aquí"; d.append(g); make(d, g, q); return d;
  });
}
function hotui(busy) {
  const set = hotSet(), ext = player.src === "extended"; $("hotbox").hidden = !song.grid; $("hotneed").hidden = !!set; $("hotpads").hidden = !set; $("hotfind").disabled = busy;
  $("hottitle").textContent = ext ? "Hot cues de la extended" : "Hot cues"; $("hotauto").hidden = !set?.own; $("hotsend").hidden = !set; $("hotauto").disabled = busy;
  $("hothint").textContent = set ? "Pulsa un pad para oírlo desde ahí. La ✕ lo quita. En un pad libre, + lo pone en el compás donde está el cursor." + (song.extended && !ext ? " La extended tiene los suyos: elígela en el reproductor." : "") : "Se marcan solos al crear la extended o separar las pistas. Si solo quieres los hot cues, búscalos aquí: es más rápido.";
  if (set) $("hotpads").replaceChildren(...padBox(set.list, (d, g, q) => {
    g.onclick = guard(() => player.play(q.time)); const x = document.createElement("button"); x.className = "x"; x.textContent = "✕"; x.title = "Quitar este punto"; x.setAttribute("aria-label", `Quitar ${q.name}`); x.onclick = guard(() => setHot(set.list.filter(c => c !== q))); d.append(x);
  }, (d, p, pad) => { const g = document.createElement("button"); g.className = "go"; g.innerHTML = `<b>${pad}</b><span>+</span>`; g.title = "Poner aquí, en el compás del cursor"; g.setAttribute("aria-label", `Poner el pad ${pad} en el cursor`); g.onclick = guard(() => setHot([...set.list, { key: p.key, name: p.name, color: p.color, time: player.now() }])); d.append(g); }));
}
async function setHot(list) { await flushGrid(); const id = song.id, m = await api(`/${id}/cues`, "PUT", { extended: player.src === "extended", list }); if (song?.id === id) { song.hot = m.hot; song.extended = m.extended; ui(); } }
$("hotfind").onclick = $("hotauto").onclick = guard(async () => { await flushGrid(); const m = await api(`/${song.id}/cues`, "POST"); song.job = m.job; ui(); poll(); });
$("hotsend").onclick = () => { csel = new Set([song.id]); document.querySelector(`[name=cver][value="${song.extended ? 1 : 0}"]`).checked = true; ctab = "mine"; view("cues"); };
function cueFlags(g, X, w, y, line, top) { // letra del pad sobre la onda
  for (const q of hotSet()?.list || []) {
    const x = Math.round(X(q.time)); if (x < -20 || x > w) continue; const c = `rgb(${q.color})`; g.fillStyle = c; g.fillRect(x - 1, top, 2, line); g.fillRect(x, y, 15, 15); g.fillStyle = "#0b0d12"; g.fillText("ABCDEFGH"[song.pads.findIndex(p => p.key === q.key)], x + 4, y + 8.5);
  }
}
function bpmField() { const g = song.grid; if (g && document.activeElement !== $("bpm")) { const v = String(+(g.sections[sectionAt(here())]?.bpm ?? g.bpm).toFixed(3)); if ($("bpm").value !== v) $("bpm").value = v; } }
function strip() {
  const box = $("strip"); box.replaceChildren(); const add = (n, name, color) => { const d = document.createElement("div"), b = document.createElement("b"); d.style.flex = `${n} 1 0`; d.style.background = color; b.textContent = name; d.append(b, `${n} comp.`); box.append(d); };
  const I = params.intro_bars, O = params.outro_bars, n = edges().length - 1;
  const seq = { instrumental: [[1, "Instrumental", C.inst]], bateria: [[1, "Batería", C.drums]], progresiva: [[.5, "Batería", C.drums], [.25, "+ Bajo", C.bass], [.25, "Todo", C.inst]], regresiva: [[.25, "Todo", C.inst], [.25, "Bajo", C.bass], [.5, "Batería", C.drums]], acapella: [[1, "Solo voz", C.voice]], voz_bateria: [[.5, "Voz y bat.", C.drums], [.5, "Solo voz", C.voice]], ninguna: [] };
  seq[params.intro_style].forEach(([f, t, c]) => add(I * f, t, c));
  add(Math.max(1, (params.outro_style === "ninguna" ? n : Math.min(params.exit, n)) - (params.intro_style === "ninguna" ? 0 : params.entry)), "Original", C.mix);
  seq[params.outro_style].forEach(([f, t, c]) => add(O * f, t, c));
}
function setSource(s) { const was = player.playing; player.pause(); const old = player.src; player.src = s; if (old === "extended" || s === "extended") player.pos = 0; guard(loadWave)(); if (was) guard(() => player.play())(); ui(); }
document.querySelectorAll("[data-src]").forEach(b => b.onclick = () => setSource(b.dataset.src));
$("play").onclick = guard(() => player.playing ? player.pause() : player.play());
$("seek").oninput = e => { seeking = true; player.pos2 = +e.target.value * player.duration; }; let seeking = false;
$("seek").onchange = e => { seeking = false; player.seek(+e.target.value * player.duration); };
$("jin").onclick = guard(() => player.play(Math.max(0, song.extended.original.out_start / song.sr - 5)));
$("jout").onclick = guard(() => { const o = song.extended.original; return player.play((o.out_start + o.length) / song.sr - 5); });
document.addEventListener("keydown", e => { if (e.code === "Space" && song && !/^(INPUT|SELECT|BUTTON|A)$/.test(e.target.tagName)) { e.preventDefault(); $("play").click(); } });

for (const [k, label, color] of [["instrumental", "Instrumental", C.inst], ...STEMS]) {
  const li = document.createElement("li"), full = k === "instrumental"; li.dataset.row = k;
  li.innerHTML = `<span class="dot" style="background:${color}"></span><span class="who">${label}${full ? "<small>Todo menos la voz</small>" : ""}</span>
    <span class="hear"><button data-act="solo" data-k="${k}" aria-label="Oír sola: ${label}">Oír sola</button>${full ? "" : `<button data-act="mute" data-k="${k}" aria-label="Quitar ${label}">Quitar</button>`}</span>`
    + (full ? "" : `<label class="vol">Volumen <input type="range" min="0" max="1" step="0.01" value="1" data-vol="${k}" aria-label="Volumen de ${label}"><output>100 %</output></label>`)
    + `<button data-save="${k}" aria-label="Descargar ${label}">Descargar</button>`;
  $("stemlist").append(li);
}
const toStems = () => { if (player.src !== "stems") { const was = player.playing, at = player.src === "extended" ? 0 : player.now(); setSource("stems"); if (!was) player.pos = at; } };
const remix = () => { toStems(); if (player.ctx) player.mix(); ui(); };
document.querySelectorAll("#stemlist [data-act]").forEach(b => b.onclick = guard(async () => {
  const k = b.dataset.k, on = b.getAttribute("aria-pressed") !== "true", s = player.state;
  if (b.dataset.act === "mute") { s[k].mute = on; if (on) s[k].solo = false; }
  else for (const [n] of STEMS) { s[n].solo = on && (k === "instrumental" ? n !== "vocals" : n === k); if (s[n].solo) s[n].mute = false; }
  remix(); if (on && b.dataset.act === "solo" && !player.playing) await player.play(); // oír sola: suena ya, sin tener que darle al play
}));
const showVol = r => { r.nextElementSibling.textContent = Math.round(r.value * 100) + " %"; };
document.querySelectorAll("[data-vol]").forEach(r => r.oninput = () => { player.state[r.dataset.vol].vol = +r.value; showVol(r); remix(); });
const resetStems = () => { for (const k in player.state) Object.assign(player.state[k], { mute: false, solo: false, vol: 1 }); document.querySelectorAll("[data-vol]").forEach(r => { r.value = 1; showVol(r); }); };
$("allstems").onclick = () => { resetStems(); remix(); };

// Las descargas van directas a la carpeta de Música: el botón dice por dónde van
const pause = ms => new Promise(r => setTimeout(r, ms));
const post = async (path, body) => { const r = await fetch(path, { method: "POST", body: JSON.stringify(body || {}), headers: { "Content-Type": "application/json" } }), j = await r.json().catch(() => ({})); if (!r.ok) throw new Error(typeof j.detail === "string" ? j.detail : "Ha fallado la operación"); return j; };
document.addEventListener("click", guard(async e => {
  const b = e.target.closest("[data-save]"); if (!b || b.dataset.busy) return;
  const id = song.id, what = b.dataset.save, text = b.textContent, where = $(what === "extended" ? "wherex" : "wheres"); b.dataset.busy = "1"; b.setAttribute("aria-busy", "true"); where.hidden = true;
  try {
    let r; while ((r = await api(`/${id}/save/${what}?fmt=${$("fmt").value}`, "POST")).state !== "done") { b.textContent = `Guardando… ${Math.round(r.progress * 100)} %`; await pause(250); }
    if (song?.id === id) { where.textContent = `${{ nueva: "Guardada en", igual: "Ya estaba guardada en", cambiada: "Actualizada en" }[r.how]} ${r.path}`; where.hidden = false; }
    b.textContent = "Guardada ✓"; await pause(1500);
  } finally { b.textContent = text; delete b.dataset.busy; b.removeAttribute("aria-busy"); }
}));
document.addEventListener("click", guard(async e => { const b = e.target.closest("[data-folder]"); if (b) await post("/api/downloads/folder", { what: b.dataset.folder, id: b.closest("#work") ? song?.id : undefined }); }));
$("goout").onclick = guard(() => post("/api/downloads/folder"));

// ---------- Mis ajustes para los extended ----------
const prefSel = [...document.querySelectorAll("[data-pref]")], NUM = ["intro_bars", "inst_len", "outro_bars", "voice_len", "mix_bars"];
for (const k of ["intro_style", "outro_style", "mix_bars"]) document.querySelector(`[data-pref=${k}]`).innerHTML = $(k).innerHTML;
let gpu = null;
function applyPrefs(p) {
  prefs = p; for (const q of prefSel) q.value = p[q.dataset.pref]; $("fmt").value = $("fmtx").value = p.fmt; setQuality(p.quality || (gpu === false ? "fast" : "high"));
  const name = k => { const q = document.querySelector(`[data-pref=${k}]`); return q.selectedOptions[0].textContent.replace(/:.*| \(.*/, ""); };
  $("bprefs").textContent = `Intro: ${name("intro_style").toLowerCase()}${p.intro_style === "ninguna" ? "" : `, ${p.intro_bars} compases`}. Outro: ${name("outro_style").toLowerCase()}${p.outro_style === "ninguna" ? "" : `, ${p.outro_bars} compases`}. Transición: ${name("mix_bars").toLowerCase()}. Calidad: ${qualities[0].selectedOptions[0].textContent.replace(/ \(.*/, "").toLowerCase()}. Formato: ${name("fmt")}.`;
  if (song) ui();
}
async function savePrefs(change, method = "PUT") {
  const r = await fetch("/api/settings", method === "PUT" ? { method, body: JSON.stringify(change), headers: { "Content-Type": "application/json" } } : { method }); if (!r.ok) throw new Error("No se han podido guardar los ajustes.");
  applyPrefs(await r.json()); $("prefsok").textContent = "Guardado ✓"; clearTimeout(savePrefs.t); savePrefs.t = setTimeout(() => $("prefsok").textContent = "", 2500);
}
for (const q of prefSel) q.onchange = guard(() => savePrefs({ [q.dataset.pref]: NUM.includes(q.dataset.pref) ? +q.value : q.value }));
$("prefsreset").onclick = guard(() => savePrefs(null, "DELETE"));
$("fmt").onchange = $("fmtx").onchange = guard(e => savePrefs({ fmt: e.target.value }));
$("always").onclick = guard(async () => {
  const len = (k, ok) => params[k] === song.suggest[k] && !prefs[k] ? 0 : ok.includes(params[k]) ? params[k] : 0, o = { inst_len: len("inst_len", [2, 4, 8, 16]), voice_len: len("voice_len", [4, 8, 16]) };
  for (const k of ["intro_style", "intro_bars", "outro_style", "outro_bars", "mix_bars"]) if ([...document.querySelector(`[data-pref=${k}]`).options].some(q => q.value === String(params[k]))) o[k] = params[k];
  await savePrefs(o); $("always").textContent = "Guardado para las próximas ✓"; setTimeout(() => $("always").textContent = "Usar siempre estas opciones", 2500);
});

const render = guard(async () => { // el servidor la monta aparte y va diciendo por dónde va
  $("render").disabled = true; await flushGrid(); const id = song.id, { vocal_bars, auto_exit, ...p } = params, m = await api(`/${id}/render`, "POST", p);
  if (song?.id !== id) return; song.job = m.job; ui(); poll();
});
$("render").onclick = () => { autoRender = false; render(); };
$("auto").onclick = guard(async () => { // con los ajustes y la versión de ahora
  $("auto").disabled = true; const id = song.id, m = await api(`/${id}/suggest`, "POST"); if (song?.id !== id) return; song.suggest = m.suggest; song.suggest_algo = m.suggest_algo;
  params = initial({ suggest: song.suggest }); dirty = true; ui();
});
const doSeparate = q => guard(async () => { await flushGrid(); song = await api(`/${song.id}/separate`, "POST", { quality: q() }); ui(); poll(); });
const qualities = document.querySelectorAll("[data-quality]"), setQuality = v => qualities.forEach(q => q.value = v);
qualities.forEach(q => q.onchange = () => setQuality(q.value));
const quality = () => qualities[0].value;
$("make").onclick = () => { autoFor = song.id; doSeparate(quality)(); }; // separa y, al terminar, monta la extended
$("separate").onclick = () => { autoFor = null; doSeparate(quality)(); };
$("again").onclick = () => { autoFor = song.extended ? song.id : null; doSeparate(() => song.separated === "fast" ? "high" : "max")(); };

function poll() {
  clearTimeout(pollTimer); const id = song.id;
  pollTimer = setTimeout(async () => {
    try {
      const m = await api("/" + id); if (song?.id !== id) return;
      const j = m.job;
      if (j && ["queued", "running"].includes(j.state)) { song.job = j; ui(); return poll(); }
      if (j?.kind === "separation" && j.state === "done") { player.pause(); player.src = "mix"; for (const k in player.buffers) if (k !== "mix") delete player.buffers[k]; }
      song = m; params = initial(m); dirty = stalled(m); ui(); if (j?.state === "error") fail(new Error(j.message)); list();
      if (j?.kind === "render" && j.state === "done") { player.pause(); player.src = "mix"; setSource("extended"); }
      if (autoFor === id && j?.kind === "separation") { autoFor = null; autoRender = true; if (j.state === "done") await render(); }
    } catch (e) { if (song?.id === id) { fail(new Error("Se ha perdido la conexión con la aplicación. Comprueba que su ventana sigue abierta.")); poll(); } }
  }, song.job?.kind === "render" ? 200 : 700);
}
const stalled = m => !!m.extended && m.extended.algo !== m.algo;
async function show(m, at = "song") {
  player.clear(); resetStems(); clearTimeout(saveTimer); savePending = saveSuggest = false; waves = {}; waveBusy = {}; vis = 0; autoFor = null; autoRender = false; song = m; params = initial(m); dirty = stalled(m); fail(null); $("wherex").hidden = $("wheres").hidden = true;
  localStorage.last = m.id; view(at); ui(); list();
  if (m.job && ["queued", "running"].includes(m.job.state)) poll(); else if (m.job?.state === "error") fail(new Error(m.job.message)); else if (m.separated && !m.hot && !m.waiting) $("hotfind").click(); // de una versión anterior
  await loadWave();
}
async function list() {
  const l = await api(""), s = $("songs"); s.replaceChildren(new Option(l.length ? "Elige una canción" : "Aún no hay canciones", "")); l.forEach(p => s.add(new Option(p.saved ? p.name : p.name + " (sin guardar)", p.id))); s.value = song?.id || ""; s.hidden = !l.length; return l;
}
$("songs").onchange = guard(async e => { if (e.target.value) { if (savePending) await flushGrid(); await show(await api("/" + e.target.value)); } });
const upload = guard(async f => {
  if (!f) return; if (savePending) await flushGrid(); $("open").disabled = $("drop").disabled = true; $("open").firstElementChild.textContent = "Abriendo…";
  $("drop").textContent = "Abriendo…";
  try { const d = new FormData(); d.append("file", f); await show(await api("", "POST", d)); }
  finally { $("open").disabled = $("drop").disabled = false; $("open").firstElementChild.textContent = $("drop").textContent = "Abrir canción"; $("file").value = ""; }
});
const opened = l => /\.xml$/i.test(l[0].name) ? copenFile(l[0]) : l.length > 1 || !$("batch").hidden ? addMany([...l]) : upload(l[0]);
$("open").onclick = $("drop").onclick = () => $("file").click();
$("dropmany").onclick = () => $("files").click();
$("file").onchange = e => upload(e.target.files[0]); $("file").multiple = false;
let depth = 0;
addEventListener("dragenter", e => { e.preventDefault(); depth++; document.body.classList.add("over"); });
addEventListener("dragleave", () => { if (--depth <= 0) document.body.classList.remove("over"); });
addEventListener("dragover", e => e.preventDefault());
addEventListener("drop", e => { e.preventDefault(); depth = 0; document.body.classList.remove("over"); if (e.dataTransfer.files.length) opened(e.dataTransfer.files); });
$("remove").onclick = guard(async () => { if (place === "batch") return btry(() => bremove([song.id]))();
  if (!confirm(`¿Eliminar «${song.name}» de la aplicación, con sus pistas y su extended? Tu archivo original no se toca.`)) return;
  await api("/" + song.id, "DELETE"); player.clear(); clearTimeout(pollTimer); song = params = null; view("song"); list();
});

// ---------- Varias canciones a la vez ----------
const BF = ["b_extended", "b_stems", "b_cues", "b_review", "b_keep"];
let copying = [], refused = [], batch = { items: [] }, batchTimer = 0, seen = new Set();
try { const o = JSON.parse(localStorage.lote || "{}"); for (const k of BF) if (k in o) $(k).checked = o[k]; } catch { }
const boptions = () => ({ ...Object.fromEntries(BF.map(k => [k.slice(2), $(k).checked])), quality: quality(), fmt: prefs.fmt || "mp3" });
const bnone = () => !["b_extended", "b_stems", "b_cues"].some(k => $(k).checked);
function bform() { $("b_cues").disabled = $("b_extended").checked || $("b_stems").checked; if ($("b_cues").disabled) $("b_cues").checked = true; $("badd").disabled = bnone(); blist(); }
for (const k of BF) $(k).onchange = () => { localStorage.lote = JSON.stringify(Object.fromEntries(BF.map(q => [q, $(q).checked]))); bform(); };
const bfail = e => { $("berror").textContent = e ? e.message || String(e) : ""; $("berror").hidden = !e; };
async function bapi(path = "", method = "GET", body) {
  const json = body && !(body instanceof FormData), r = await fetch("/api/batch" + path, { method, body: json ? JSON.stringify(body) : body, headers: json ? { "Content-Type": "application/json" } : {} }), j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof j.detail === "string" ? j.detail : "Ha fallado la operación"); return j;
}
$("bgoprefs").onclick = () => view("settings");
const PLACES = { home: ["home", "empty"], song: ["deck"], batch: ["many", "batch"], cues: ["hot", "cues"], library: ["lib", "library"], settings: ["cfg", "settings"] }; // [botón, sección]
function view(name) {
  place = name; const other = name !== "song"; if (other && !(name === "batch" && inBatch()) && player.playing) player.pause(); if (name !== "cues") hush();
  for (const k in PLACES) { const [b, s] = PLACES[k]; if (k === name) $(b).setAttribute("aria-current", "page"); else $(b).removeAttribute("aria-current"); if (s) $(s).hidden = k !== name; }
  const inside = name === "batch" && inBatch(); $("work").hidden = $("player").hidden = !song || other && !inside; $("work").classList.toggle("under", inside); if (name === "song" && !song) $("empty").hidden = false; if (song) ui(); stale = true; if (!$("empty").hidden) { hero(); recent(); }
  if (name === "batch") bpoll(); if (name === "library") library(); if (name === "cues") cload(); if (name === "settings") recalled().catch(() => { }); scrollTo(0, 0);
}
const inBatch = () => !!song && batch.items.some(i => i.id === song.id);
for (const k in PLACES) $(PLACES[k][0]).onclick = () => view(k);
function badge(id, n) { const b = $(id).querySelector(".badge"); b.textContent = n || ""; b.hidden = !n; }
// La portada: intro, canción y outro en una onda por la que pasa la aguja
const calm = matchMedia("(prefers-reduced-motion: reduce)"); let heroOn = false;
function hero() { if (!heroOn) { heroOn = true; requestAnimationFrame(heroFrame); } }
function heroFrame(ms) {
  const c = $("hero"), d = devicePixelRatio || 1, w = c.clientWidth, h = c.clientHeight; if (!w || document.hidden) { heroOn = false; return; }
  if (c.width !== Math.round(w * d) || c.height !== Math.round(h * d)) { c.width = Math.round(w * d); c.height = Math.round(h * d); }
  const g = c.getContext("2d"); g.setTransform(d, 0, 0, d, 0, 0); g.clearRect(0, 0, w, h);
  const step = Math.max(6, w / 210), n = Math.floor(w / step), still = calm.matches, at = still ? 2 : (ms / 14000) % 1.06;
  for (let i = 0; i < n; i++) {
    const x = i / n, kick = Math.exp(-(i % 8) / 2.2), wob = .5 + .5 * Math.sin(i * 1.7) * Math.cos(i * .53), intro = x < .26, outro = x > .76, near = Math.exp(-(((x - at) * 26) ** 2));
    const a = intro ? .2 + .5 * kick * (.4 + x * 2.2) : outro ? (.18 + .5 * wob) * (1 - (x - .76) * 2.6) : .36 + .42 * kick + .2 * wob;
    g.globalAlpha = still || x <= at ? 1 : .42; g.fillStyle = intro ? C.inst : outro ? C.voice : C.text; const y = Math.max(2, Math.min(.98, a * (1 + .16 * near)) * h * .5);
    g.beginPath(); g.roundRect(i * step + 1, h / 2 - y, step * .58, 2 * y, 2); g.fill();
  }
  g.globalAlpha = 1; if (still) { heroOn = false; return; }
  if (at < 1) { g.fillStyle = C.voice; g.fillRect(at * w - 1, 0, 2, h); }
  requestAnimationFrame(heroFrame);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden && !$("empty").hidden) hero(); });
const recent = guard(async () => {
  const l = (await api("")).filter(p => p.bpm), id = localStorage.last; l.sort((a, b) => (b.id === id) - (a.id === id)); $("lastbox").hidden = !l.length;
  $("lastlist").replaceChildren(...l.slice(0, 5).map(p => {
    const li = document.createElement("li"), b = document.createElement("button"), n = document.createElement("b"), t = document.createElement("span"), k = document.createElement("span");
    n.textContent = p.name; t.textContent = `${+p.bpm.toFixed(1)} BPM`; if (p.key) { k.className = "key"; k.textContent = p.key; k.style.setProperty("--h", keyHue(p.key)); k.title = NOTES[p.key]; }
    b.append(n, t, k); b.onclick = guard(async () => { if (savePending) await flushGrid(); if (song?.id === p.id) view("song"); else await show(await api("/" + p.id)); }); li.append(b); return li;
  }));
});
async function addMany(files) {
  view("batch"); bfail(null); if (bnone()) return bfail(new Error("Marca al menos una opción: extended, pistas o hot cues."));
  const options = JSON.stringify(boptions()), first = !copying.length;
  copying.push(...files.map(file => ({ file, options }))); blist(); if (!first) return;
  while (copying.length) { // se copian de una en una; la primera empieza a analizarse enseguida
    const { file, options: o } = copying[0], d = new FormData(); d.append("file", file); d.append("options", o);
    try { await bapi("", "POST", d); } catch (e) { refused.push([file.name, e.message]); }
    copying.shift(); await bpoll();
  }
}
$("badd").onclick = () => $("files").click();
$("files").onchange = e => { const l = [...e.target.files]; e.target.value = ""; if (l.length) addMany(l); };
const btry = fn => async (...a) => { bfail(null); try { await fn(...a); } catch (e) { console.error(e); bfail(e); } };
const btodo = () => batch.items.filter(i => i.bpm && ["ready", "error"].includes(i.state));
$("bstart").onclick = btry(async () => { await flushGrid(); batch = await bapi("/start", "POST", { ids: btodo().map(i => i.id), options: boptions() }); blist(); ui(); bpoll(); });
$("bcancel").onclick = btry(async () => { copying.splice(1); batch = await bapi("/cancel", "POST"); blist(); ui(); });
$("bclear").onclick = btry(async () => {
  const l = batch.items.filter(i => i.state === "done"); refused = [];
  if (l.length && !confirm(`¿Quitar ${many(l.length, "canción terminada", "canciones terminadas")} de la lista? Los archivos que ya están en tu carpeta de Música no se tocan.`)) return blist();
  await bremove(l.map(i => i.id));
});
async function bremove(ids) {
  if (song && ids.includes(song.id)) { player.clear(); clearTimeout(pollTimer); song = params = null; }
  batch = await bapi("/remove", "POST", { ids }); view("batch"); blist(); list();
}
const bopen = guard(async id => { if (savePending) await flushGrid(); if (song?.id !== id) await show(await api("/" + id), "batch"); seen.add(id); blist(); $("work").scrollIntoView({ behavior: "smooth", block: "start" }); });
const bready = () => batch.items.filter(i => i.bpm);
function bstep(d) { const l = bready(), i = l.findIndex(q => q.id === song.id) + d; if (l[i]) bopen(l[i].id); }
$("bprev").onclick = () => bstep(-1); $("bnext").onclick = () => bstep(1);
function bnav() { const l = bready(), i = l.findIndex(q => q.id === song?.id); $("bnav").hidden = place !== "batch" || i < 0; $("bpos").textContent = `Canción ${i + 1} de ${l.length}`; $("bprev").disabled = i < 1; $("bnext").disabled = i < 0 || i >= l.length - 1; }
async function bpoll() {
  clearTimeout(batchTimer); const was = batch.items;
  try {
    batch = await bapi(); blist(); const it = song && batch.items.find(i => i.id === song.id), old = it && was.find(i => i.id === it.id);
    if (it && live(old) && !live(it)) { // la que está abierta acaba de terminar
      const id = song.id, m = await api("/" + id); if (song?.id === id) { player.pause(); player.src = "mix"; for (const k in player.buffers) if (k !== "mix") delete player.buffers[k]; song = m; params = initial(m); dirty = stalled(m); if (m.extended) setSource("extended"); ui(); loadWave(); }
    } else if (it && place === "batch") ui();
    const first = bready().find(i => !live(i)); if (place === "batch" && $("b_review").checked && first && !inBatch() && !seen.size) { seen.add(first.id); await show(await api("/" + first.id), "batch"); blist(); }
  } catch (e) { console.error(e); }
  if (copying.length || batch.items.some(live)) batchTimer = setTimeout(bpoll, 1000); else if (batch.items.length) list().catch(() => { });
}
function blist() {
  const l = batch.items, on = l.filter(live).length + copying.length, n = l.length + copying.length + refused.length, done = l.filter(i => i.state === "done").length, todo = btodo().length;
  badge("many", on); $("bbox").hidden = !n;
  $("bcount").textContent = copying.length || l.some(i => live(i) && i.stage === "analysis") ? `Analizando: ${bready().length} de ${n}` : done || on ? `${done} de ${n} terminadas` : `${many(todo, "canción lista", "canciones listas")} para revisar`;
  $("btotal").hidden = !on; $("btotal").value = n ? l.reduce((s, i) => s + (live(i) ? i.progress : 1), refused.length) / n : 0;
  $("bcancel").hidden = !l.some(i => i.state === "queued") && copying.length < 2; $("bclear").hidden = !refused.length && !done;
  $("bstart").hidden = !todo; $("bstart").disabled = bnone(); $("bstart").textContent = `${$("b_extended").checked ? "Crear" : $("b_stems").checked ? "Separar" : "Marcar"} ${todo === 1 ? "la canción" : `las ${todo} canciones`}`;
  const row = (name, i) => {
    const li = document.createElement("li"), b = document.createElement("button"), t = document.createElement("small"), s = document.createElement("span"), c = document.createElement("span"), x = document.createElement("button");
    b.className = "open"; b.textContent = name; t.textContent = i.bpm ? `${+i.bpm.toFixed(2)} BPM` + (i.key ? ` · ${i.key}` : "") + (seen.has(i.id) ? " · Revisada" : "") : ""; b.append(t); b.disabled = !i.bpm; if (i.id) b.onclick = () => bopen(i.id); if (i.id && i.id === song?.id) { li.className = "now"; b.setAttribute("aria-current", "true"); }
    s.textContent = i.note && !live(i) && i.state !== "error" ? i.note : i.message; s.className = i.state === "error" ? "bad" : i.note && !live(i) ? (i.known ? "ok" : "warn") : i.state === "done" ? "ok" : "";
    if (i.state === "running") { const p = document.createElement("progress"); p.max = 1; p.value = i.progress; p.setAttribute("aria-label", "Progreso de " + name); c.append(p); }
    x.textContent = "Quitar"; x.className = "quiet"; x.hidden = !i.id || live(i); x.setAttribute("aria-label", `Quitar de la lista: ${name}`); x.onclick = btry(async () => { if (i.state === "done" || confirm(`¿Quitar «${name}» de la lista? Tu archivo original no se toca.`)) await bremove([i.id]); });
    li.append(b, s, c, x); return li;
  };
  const top = $("blist").scrollTop; $("blist").replaceChildren(...l.map(i => row(i.name, i)), ...copying.map(q => row(q.file.name, { state: "", message: "Copiando", note: "" })), ...refused.map(([n, m]) => row(n, { state: "error", message: m, note: "" }))); $("blist").scrollTop = top; bnav();
}
bform(); bpoll();

// ---------- Hot cues para rekordbox ----------
let clib = null, cstate = new Map(), crev = 0, cpend = 0, ctimer = 0, cshown = 100, cpicked = new Set(), cbegan = null;
const chear = new Audio(); let cplaying = "", cstopAt = 0;
const cfail = e => { $("cerror").textContent = e ? e.message || String(e) : ""; $("cerror").hidden = !e; if (e) $("cerror").scrollIntoView({ block: "nearest" }); };
const ctry = fn => async (...a) => { cfail(null); try { await fn(...a); } catch (e) { console.error(e); cfail(e); } };
async function capi(path = "", body) {
  const opt = body === undefined ? {} : body instanceof FormData ? { method: "POST", body } : { method: "POST", body: JSON.stringify(body), headers: { "Content-Type": "application/json" } };
  const r = await fetch("/api/cues" + path, opt), j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof j.detail === "string" ? j.detail : "Ha fallado la operación"); return j;
}
// Las canciones abiertas en el programa ya traen sus puntos: solo hay que elegir y exportar
let ctab = "mine", csel = new Set(), csongs = { songs: [], loaded: false }, ctouched = false;
const cext = () => document.querySelector("[name=cver]:checked").value === "1";
const cfits = q => cext() ? !!q.extended?.length : !!q.original.length && (!csongs.loaded || q.found !== null);
function ctabs() {
  const mine = ctab === "mine", ext = cext(); $("cmine").setAttribute("aria-pressed", mine); $("ccol").setAttribute("aria-pressed", !mine);
  $("cprog").hidden = $("cexp").hidden = !mine; $("copenbox").hidden = mine && ext; $("copentitle").textContent = mine ? "2. Abre tu colección" : "1. Abre tu colección"; $("cexptitle").textContent = ext ? "2. Expórtalos" : "3. Expórtalos";
  $("cpick").hidden = mine || !clib?.loaded; $("ccopies").hidden = mine && ext || !clib?.copies.length; $("ckeep2").hidden = ext; if (mine) $("csend").hidden = true; else ctotals();
  $("cexpnote").textContent = ext ? "Se guarda cada extended en su carpeta, si aún no lo estaba, y se crea el archivo que se importa en rekordbox con su cuadrícula y sus hot cues." : "Se busca cada canción en tu colección y se le ponen los hot cues. Su cuadrícula, su valoración y tus comentarios se quedan como están.";
}
$("cmine").onclick = () => { ctab = "mine"; $("cdone").hidden = true; csload(); }; $("ccol").onclick = () => { ctab = "all"; $("cdone").hidden = true; ctabs(); };
document.querySelectorAll("[name=cver]").forEach(q => q.onchange = () => { $("cdone").hidden = true; csrows(); });
async function csload() { csongs = await capi("/songs"); csongs.pads = csongs.pads || song?.pads; csrows(); }
function csrows() {
  const ext = cext(), l = csongs.songs; ctabs(); $("csempty").hidden = l.length > 0; $("csalll").hidden = l.length < 2;
  if (!ctouched && !csel.size) l.filter(cfits).forEach(q => csel.add(q.id));
  $("csongs").replaceChildren(...l.map(q => {
    const li = document.createElement("li"), c = document.createElement("input"), n = document.createElement("label"), i = document.createElement("small"), b = document.createElement("button"), box = document.createElement("div"), list = ext ? q.extended : q.original, ok = cfits(q);
    c.type = "checkbox"; c.id = n.htmlFor = "cs" + q.id; c.checked = ok && csel.has(q.id); c.disabled = !ok; c.onchange = () => { ctouched = true; c.checked ? csel.add(q.id) : csel.delete(q.id); cstotals(); };
    n.textContent = q.name; i.textContent = [`${+q.bpm.toFixed(2)} BPM` + (q.key ? ` · ${q.key}` : ""), ext ? (q.extended ? (q.extended.length ? many(q.extended.length, "punto", "puntos") : "Sin hot cues: ábrela y pulsa Marcar hot cues") : "Todavía no tiene extended") : !q.original.length ? "Sin hot cues: ábrela y pulsa Marcar hot cues" : csongs.loaded ? (q.found !== null ? "Está en tu colección" : "No la encuentro en la colección abierta") : many(q.original.length, "punto", "puntos")].join(" · "); n.append(i);
    b.textContent = "Abrir y retocar"; b.className = "quiet"; b.setAttribute("aria-label", `Abrir y retocar: ${q.name}`); b.onclick = ctry(async () => { if (savePending) await flushGrid(); const m = await api("/" + q.id); await show(m); if (ext && m.extended) setSource("extended"); });
    box.className = "pads"; if (list?.length) box.append(...padBox(list, (d, g, p) => { const id = `${q.id}${ext}${p.key}`; g.dataset.id = id; g.setAttribute("aria-pressed", cplaying === id); g.onclick = ctry(() => chearAt(`/api/projects/${q.id}/audio/${ext ? "extended" : "mix"}`, p.time, id)); }));
    li.append(c, n, b); if (list?.length) li.append(box); return li;
  }));
  cstotals();
}
function cstotals() {
  const l = csongs.songs.filter(cfits), on = l.filter(q => csel.has(q.id)).length; $("csall").checked = l.length > 0 && on === l.length; $("csall").indeterminate = on > 0 && on < l.length;
  $("cgo").disabled = !on || !cext() && !csongs.loaded; $("cgo").textContent = on ? `Exportar a rekordbox (${many(on, "canción", "canciones")})` : "Exportar a rekordbox";
}
$("csall").onchange = e => { ctouched = true; for (const q of csongs.songs.filter(cfits)) e.target.checked ? csel.add(q.id) : csel.delete(q.id); csrows(); };
$("cgo").onclick = ctry(async () => {
  const ext = cext(), ids = csongs.songs.filter(q => cfits(q) && csel.has(q.id)).map(q => q.id), b = $("cgo"); b.disabled = true; b.textContent = "Preparando…";
  try {
    const r = await capi("/export", { ids, extended: ext, keep: document.querySelector("[name=ckeepm]:checked").value === "1", fmt: prefs.fmt });
    cfinish(r, `Archivo listo con ${many(r.songs, "canción", "canciones")}. Ahora, en rekordbox:`, [...r.notes.slice(0, 5), r.missing.length ? `No se han incluido: ${r.missing.slice(0, 5).join(", ")}${r.missing.length > 5 ? "…" : ""}.` : ""].filter(Boolean).join(" "), ext);
  } finally { cstotals(); }
});
const cday = t => new Date(t * 1000).toLocaleString("es-ES", { day: "numeric", month: "long", year: "numeric", hour: "2-digit", minute: "2-digit" });
function clibrary(l, fresh) {
  clib = l; if (fresh) { cstate.clear(); crev = 0; cpicked.clear(); cshown = 100; $("cdone").hidden = true; }
  $("cinfo").textContent = l.loaded ? `${many(l.tracks.length, "canción", "canciones")}, exportadas el ${cday(l.when)}. Copia guardada.` : "";
  $("copen").textContent = l.loaded ? "Abrir otro archivo" : "Abrir el archivo de rekordbox"; $("copen").classList.toggle("primary", !l.loaded); 
  if (l.loaded && fresh) $("clist").replaceChildren(new Option("Toda la colección", ""), ...l.lists.map((p, i) => new Option(`${p.name} (${p.tracks.length})`, i)));
  const prev = l.copies[l.copies.length - 1]; $("clast").hidden = l.loaded || !prev;
  if (prev) { $("clast").textContent = `Seguir con el del ${cday(prev.when)}`; $("clast").onclick = ctry(async () => { clibrary(await capi("/reopen", { name: prev.name }), true); await csload(); await cpoll(); }); }
  $("ccopylist").replaceChildren(...l.copies.map((c, i) => {
    const li = document.createElement("li"), t = document.createElement("span"), s = document.createElement("small"), b = document.createElement("button");
    t.textContent = cday(c.when); s.textContent = `${many(c.with, "canción", "canciones")} con hot cues` + (i ? "" : ". La más antigua: tus hot cues antes de usar esta función"); t.append(s); b.textContent = "Volver a estos"; b.onclick = ctry(() => crestore(c)); li.append(t, b); return li;
  }));
  crows(); ctabs();
}
async function cload() { try { await csload(); clibrary(await capi(), !clib); await cpoll(); } catch (e) { cfail(e); } }
const copenFile = ctry(async f => {
  if (cext()) ctab = "all"; view("cues"); if (cpend && !confirm("Hay canciones en marcha. Si abres otro archivo se cancelan las pendientes. ¿Continuar?")) return;
  $("copen").disabled = true; $("copen").textContent = "Abriendo…"; hush();
  try { const d = new FormData(); d.append("file", f); clibrary(await capi("/open", d), true); await csload(); await cpoll(); } finally { $("copen").disabled = false; $("copen").textContent = clib?.loaded ? "Abrir otro archivo" : "Abrir el archivo de rekordbox"; }
});
$("copen").onclick = () => $("xml").click();
$("xml").onchange = e => { const f = e.target.files[0]; e.target.value = ""; if (f) copenFile(f); };
function cfilter() {
  if (!clib?.loaded) return []; const q = $("cfind").value.trim().toLowerCase(), l = clib.lists[$("clist").value], src = l ? l.tracks.map(i => clib.tracks[i]) : clib.tracks;
  return src.filter(t => (!q || `${t.name} ${t.artist}`.toLowerCase().includes(q)) && (!$("cempty").checked || !t.hot));
}
for (const id of ["clist", "cempty"]) $(id).onchange = () => { cshown = 100; $("crows").scrollTop = 0; crows(); };
$("cfind").oninput = () => { cshown = 100; crows(); }; $("cmore").onclick = () => { cshown += 200; crows(); };
$("call").onchange = e => { for (const t of cfilter()) if (!t.problem) e.target.checked ? cpicked.add(t.i) : cpicked.delete(t.i); crows(); };
function crow(t) {
  const li = document.createElement("li"), c = document.createElement("input"), n = document.createElement("label"), a = document.createElement("small"), st = document.createElement("span"), s = cstate.get(t.i);
  c.type = "checkbox"; c.id = n.htmlFor = "ct" + t.i; c.checked = cpicked.has(t.i); c.disabled = !!t.problem; c.onchange = () => { c.checked ? cpicked.add(t.i) : cpicked.delete(t.i); ctotals(); };
  n.textContent = t.name; a.textContent = [t.artist, t.bpm && +t.bpm ? `${+(+t.bpm).toFixed(1)} BPM` : "", t.hot ? `ahora tiene ${many(t.hot, "hot cue", "hot cues")}` : "sin hot cues"].filter(Boolean).join(" · "); n.append(a);
  st.className = "st" + (t.problem || s?.state === "error" ? " bad" : ""); st.textContent = t.problem || (!s ? "" : s.state === "running" ? `${s.message} ${Math.round(s.progress * 100)} %` : s.state === "done" ? many(s.cues.length - s.off.length, "punto", "puntos") : s.message);
  li.dataset.i = t.i; li.append(c, n, st); if (s?.state !== "done") return li;
  if (s.note) { const w = document.createElement("span"); w.className = "warn"; w.textContent = s.note; li.append(w); }
  const box = document.createElement("div"); box.className = "pads";
  box.append(...padBox(s.cues, (d, g, q) => {
    const off = s.off.includes(q.key), x = document.createElement("button"), id = `${t.i}-${q.key}`; d.classList.toggle("off", off); g.dataset.id = id; g.setAttribute("aria-pressed", cplaying === id); g.onclick = ctry(() => chearAt(`/api/cues/audio/${t.i}`, q.time, id));
    x.className = "x"; x.textContent = off ? "↺" : "✕"; x.title = off ? "Volver a ponerlo" : "Quitar este punto"; x.setAttribute("aria-label", `${x.title}: ${q.name}`); x.onclick = ctry(async () => cmerge(await capi("/toggle", { i: t.i, key: q.key, on: off }))); d.append(x);
  }));
  li.append(box); return li;
}
function crows() {
  const l = cfilter(), top = $("crows").scrollTop; $("crows").replaceChildren(...l.slice(0, cshown).map(crow)); $("crows").scrollTop = top; $("cmore").hidden = l.length <= cshown; $("cmore").textContent = `Mostrar más (quedan ${l.length - cshown})`; ctotals();
}
function ctotals() {
  if (!clib?.loaded) return; const l = cfilter().filter(t => !t.problem), on = l.filter(t => cpicked.has(t.i)).length, todo = [...cpicked].filter(i => !["queued", "running", "done"].includes(cstate.get(i)?.state)).length, ready = [...cpicked].filter(i => cstate.get(i)?.state === "done").length;
  $("call").checked = l.length > 0 && on === l.length; $("call").indeterminate = on > 0 && on < l.length; $("call").disabled = !l.length; $("calltext").textContent = l.length ? `Marcar las ${l.length.toLocaleString("es-ES")} de esta vista` : "No hay canciones que se puedan marcar aquí";
  $("ccount").textContent = cpicked.size ? `${many(cpicked.size, "marcada", "marcadas")}` : ""; $("cstart").disabled = !todo; $("cstart").textContent = todo ? `Buscar hot cues en ${many(todo, "canción", "canciones")}` : "Buscar hot cues"; $("cstart").classList.toggle("primary", todo > 0 || !ready);
  $("csend").hidden = ctab === "mine" || ![...cstate.values()].some(s => s.state === "done"); $("csave").disabled = !ready; $("csave").textContent = ready ? `Crear el archivo para rekordbox (${many(ready, "canción", "canciones")})` : "Marca arriba alguna canción lista";
  const all = [...cstate.values()], work = all.filter(s => ["queued", "running"].includes(s.state)); $("cstop").hidden = !work.some(s => s.state === "queued"); $("cbar").hidden = !work.length;
  if (work.length) {
    const set = all.filter(s => s.batch), got = set.reduce((v, s) => v + (["queued", "running"].includes(s.state) ? s.progress : 1), 0), el = cbegan ? (Date.now() - cbegan) / 1000 : 0; $("cbar").value = got / Math.max(1, set.length);
    const left = got > .3 && el > 15 ? el / got * (set.length - got) : 0; $("cleft").textContent = `Quedan ${work.length}` + (left ? left < 90 ? ", alrededor de un minuto" : `, unos ${Math.round(left / 60)} minutos` : "") + ". Puedes dejarlo trabajando.";
  } else $("cleft").textContent = "";
}
function cmerge(s) {
  crev = s.rev; cpend = s.pending; badge("hot", cpend);
  for (const it of s.items) {
    const was = cstate.get(it.i); it.batch = was?.batch || ["queued", "running"].includes(it.state); cstate.set(it.i, it);
    const li = $("crows").querySelector(`[data-i="${it.i}"]`); if (li && clib?.loaded) li.replaceWith(crow(clib.tracks[it.i]));
  }
  if (!cpend) for (const it of cstate.values()) it.batch = false; ctotals();
}
async function cpoll() {
  clearTimeout(ctimer); try { cmerge(await capi("/state?since=" + crev)); } catch { }
  if (cpend) { cbegan ||= Date.now(); ctimer = setTimeout(cpoll, 1000); } else cbegan = null;
}
$("cstart").onclick = ctry(async () => { if (!cpend) cbegan = Date.now(); await capi("/start", { ids: [...cpicked] }); await cpoll(); });
$("cstop").onclick = ctry(async () => { await capi("/cancel", {}); await cpoll(); });
function hush() { chear.pause(); cplaying = ""; document.querySelectorAll(".pad .go[aria-pressed=true]").forEach(b => b.setAttribute("aria-pressed", false)); }
async function chearAt(url, at, id) {
  const again = cplaying === id; hush(); if (again) return;
  if (!chear.src.endsWith(url)) chear.src = url; cplaying = id; document.querySelectorAll(".pad .go[data-id]").forEach(b => { if (b.dataset.id === id) b.setAttribute("aria-pressed", true); });
  chear.currentTime = at; try { await chear.play(); } catch (e) { if (e.name === "AbortError") return; hush(); throw new Error("Este formato no se puede escuchar aquí, pero sus hot cues funcionan igual en rekordbox."); }
}
chear.onended = hush;
function cfinish(r, title, note, fresh = false) {
  document.querySelectorAll("#cdone [data-new]").forEach(e => e.hidden = !fresh); document.querySelectorAll("#cdone [data-old]").forEach(e => e.hidden = fresh);
  $("cdonetitle").textContent = title; $("cdonenote").textContent = note || ""; $("cdonenote").hidden = !note; $("cpath").textContent = r.path; $("cplay").textContent = r.playlist; $("cdone").hidden = false; $("cdone").scrollIntoView({ behavior: "smooth", block: "start" });
}
$("csave").onclick = ctry(async () => {
  const r = await capi("/save", { ids: [...cpicked], keep: document.querySelector("[name=ckeep]:checked").value === "1" }); cfinish(r, `Archivo listo con ${many(r.songs, "canción", "canciones")}. Ahora, en rekordbox:`);
});
async function crestore(c) {
  const r = await capi("/restore", { name: c.name }), n = r.empty.length;
  cfinish(r, `Listo para volver a los hot cues del ${cday(c.when)} (${many(r.songs, "canción", "canciones")}). Ahora, en rekordbox:`, n ? `${n === 1 ? "Una canción no tenía" : `${n} canciones no tenían`} ningún hot cue. Si al importar siguen viéndose los nuevos, bórralos en rekordbox o restaura la copia completa: ${r.empty.slice(0, 5).join(", ")}${n > 5 ? "…" : ""}` : "");
}
$("ccopy").onclick = ctry(async () => { await navigator.clipboard.writeText($("cpath").textContent); $("ccopy").textContent = "Copiada ✓"; setTimeout(() => $("ccopy").textContent = "Copiar la ruta", 1800); });
$("cfolder").onclick = ctry(() => capi("/folder", {})); $("ccopyfolder").onclick = ctry(() => capi("/folder", { copies: true }));
cpoll();

// ---------- Guardar, espacio y actualizaciones ----------
$("keep").onclick = guard(async () => { const id = song.id, m = await api(`/${id}/saved`, "PUT", { saved: !song.saved }); if (song?.id === id) { song.saved = m.saved; ui(); } list(); });
const mega = b => b >= 1e9 ? (b / 1e9).toFixed(1).replace(".", ",") + " GB" : Math.round(b / 1e6) + " MB";
async function erase(l) {
  for (const p of l) { if (song?.id === p.id) { player.clear(); clearTimeout(pollTimer); song = params = null; } await api("/" + p.id, "DELETE"); }
}
let lsongs = [], lmarked = new Set();
const lfail = e => { $("lerror").textContent = e ? e.message || String(e) : ""; $("lerror").hidden = !e; };
const ltry = fn => async (...a) => { lfail(null); try { await fn(...a); } catch (e) { console.error(e); lfail(e); } };
const openFolder = async path => { const r = await fetch(path, { method: "POST" }); if (!r.ok) throw new Error("No se ha podido abrir la carpeta."); };
let ltimer = 0;
const library = ltry(async () => {
  clearTimeout(ltimer); const l = await fetch("/api/space").then(r => r.json()), same = $("slist").childElementCount && JSON.stringify(l) === JSON.stringify(lsongs); lsongs = l;
  if (l.some(p => p.shrinking)) ltimer = setTimeout(() => { if (!$("library").hidden) library(); }, 2000); // el tamaño baja al terminar
  if (same) return; lmarked = new Set([...lmarked].filter(i => lsongs.some(p => p.id === i))); lrows();
});
const lview = () => { const q = $("lfind").value.trim().toLowerCase(); return lsongs.filter(p => p.name.toLowerCase().includes(q)); };
function lrows() {
  const kept = lsongs.filter(p => p.saved), loose = lsongs.length - kept.length, l = lview();
  $("stotal").textContent = !lsongs.length ? "Todavía no hay ninguna canción. Abre una y pulsa «Guardar» para que se quede aquí."
    : (kept.length ? `${many(kept.length, "canción guardada", "canciones guardadas")}: ${mega(kept.reduce((s, p) => s + p.kept, 0))}.` : "No hay canciones guardadas.") + (loose ? ` ${many(loose, "abierta sin guardar, que se borrará", "abiertas sin guardar, que se borrarán")} al cerrar el programa.` : "");
  $("lfind").hidden = lsongs.length < 6; $("lbar").hidden = !lsongs.length;
  $("slist").replaceChildren(...l.map(p => {
    const li = document.createElement("li"), c = document.createElement("input"), n = document.createElement("label"), i = document.createElement("small"), z = document.createElement("span"), a = document.createElement("span");
    c.type = "checkbox"; c.id = n.htmlFor = "ls" + p.id; c.checked = lmarked.has(p.id); c.onchange = () => { c.checked ? lmarked.add(p.id) : lmarked.delete(p.id); lmarks(); };
    n.textContent = p.name; i.textContent = [p.bpm && `${+p.bpm.toFixed(1)} BPM`, p.key, p.duration && mmss(p.duration), p.extended && "Extended", p.separated && "Pistas", p.lossy ? "Comprimida" : "Sin pérdida"].filter(Boolean).join(" · "); n.append(i);
    z.className = "size"; z.textContent = !p.saved ? "Sin guardar" : p.shrinking ? "Pasando a MP3" : mega(p.kept); if (p.saved && p.size > p.kept * 1.1) z.title = `Ahora ocupa ${mega(p.size)}. Se reduce al cerrar el programa.`; z.classList.toggle("warn", !p.saved);
    a.className = "actions"; const add = (text, fn, label) => { const b = document.createElement("button"); b.textContent = text; b.setAttribute("aria-label", `${label || text}: ${p.name}`); b.onclick = ltry(fn); a.append(b); };
    add("Abrir", async () => { if (savePending) await flushGrid(); await show(await api("/" + p.id)); });
    if (!p.saved) add("Guardar", async () => { await api(`/${p.id}/saved`, "PUT", { saved: true }); if (song?.id === p.id) song.saved = true; await library(); list(); });
    add("Ver archivos", () => openFolder(`/api/projects/${p.id}/folder`));
    add("Eliminar", async () => { if (confirm(`¿Eliminar «${p.name}» del programa, con sus pistas y su extended? Tu archivo original no se toca.`)) await ldrop([p]); });
    li.append(c, n, z, a); return li;
  }));
  lmarks();
}
function lmarks() {
  const l = lview(), on = l.filter(p => lmarked.has(p.id)).length; $("lall").checked = l.length > 0 && on === l.length; $("lall").indeterminate = on > 0 && on < l.length;
  $("swipe").disabled = !lmarked.size; $("swipe").textContent = lmarked.size ? `Eliminar ${many(lmarked.size, "marcada", "marcadas")}` : "Eliminar las marcadas";
}
async function ldrop(l) { try { await erase(l); } finally { await library(); list(); } }
$("lall").onchange = e => { for (const p of lview()) e.target.checked ? lmarked.add(p.id) : lmarked.delete(p.id); lrows(); };
$("lfind").oninput = lrows; $("lfolder").onclick = ltry(() => openFolder("/api/library/folder"));
$("swipe").onclick = ltry(async () => { const l = lsongs.filter(p => lmarked.has(p.id)); if (confirm(`¿Eliminar ${many(l.length, "canción", "canciones")} del programa? Tus archivos originales y lo que ya has descargado no se tocan.`)) await ldrop(l); });
async function updates(method = "GET") {
  const opt = method === "PUT" ? { method, body: JSON.stringify({ repo: $("repo").value }), headers: { "Content-Type": "application/json" } } : {}, r = await fetch("/api/update", opt), u = await r.json();
  if (!r.ok) { $("repomsg").textContent = u.detail; return; }
  $("ver").textContent = u.version; if (document.activeElement !== $("repo")) $("repo").value = u.repo;
  $("repomsg").textContent = u.error || (u.newer ? `Hay una versión nueva: ${u.latest}. Cierra el programa y vuelve a abrirlo para instalarla.` : u.latest ? "Conectado. Tienes la última versión." : "Sin repositorio: no se buscan actualizaciones.");
  $("news").hidden = !u.newer; $("news").textContent = u.newer ? `Hay una versión nueva de DJ Studio Extended (${u.latest}). Se instalará sola la próxima vez que abras el programa.` : "";
}
async function recalled(method = "GET") {
  const m = await (await fetch("/api/memory", { method })).json(), kb = m.bytes / 1024;
  $("memsize").textContent = m.songs ? `${many(m.songs, "canción recordada", "canciones recordadas")}: ${kb < 1000 ? `${Math.max(1, Math.round(kb))} KB` : `${(kb / 1024).toFixed(1).replace(".", ",")} MB`} en total.` : "Todavía no hay ninguna."; $("memdrop").disabled = !m.songs;
}
$("memdrop").onclick = () => { if (confirm("¿Olvidar todos los análisis? Las canciones guardadas conservan el suyo; las demás habrá que analizarlas otra vez.")) recalled("DELETE").catch(() => { }); };
$("reposave").onclick = () => updates("PUT").catch(() => { }); updates().catch(() => { }); setInterval(() => updates().catch(() => { }), 3600e3);

setInterval(() => player.tick(), 25);
let last = 0, shown = "", loud = 0;
const vu = $("vu"), gv = vu.getContext("2d"), heard = new Float32Array(1024), LEDS = [...$("beats").children];
function meter() { // nivel de lo que suena, como los vúmetros de la mesa
  let top = 0; if (player.playing && player.ear) { player.ear.getFloatTimeDomainData(heard); for (const v of heard) if (Math.abs(v) > top) top = Math.abs(v); }
  const was = loud; loud = Math.max(top, loud * .9); if (loud < .003 && was < .003 && !stale) return;
  const [w, h] = fit(vu, gv), n = 14, lit = Math.max(0, 1 + 20 * Math.log10(loud + 1e-6) / 42) * n, gap = 3, bw = (w - gap * (n - 1)) / n;
  for (let i = 0; i < n; i++) { gv.globalAlpha = i < lit ? 1 : .16; gv.fillStyle = i > n - 3 ? C.voice : i > n - 6 ? C.drums : C.inst; gv.fillRect(i * (bw + gap), 0, bw, h); }
}
(function frame(ms = 0) {
  const dt = Math.min(.1, (ms - last) / 1000); last = ms;
  if (song && !$("work").hidden) {
    meter();
    // el reloj del audio avanza a saltos: se suaviza y se descuenta lo que tarda en sonar
    const goal = player.playing ? Math.max(0, player.now() - Math.min(.3, player.ctx.outputLatency || 0)) : player.now(), was = vis;
    vis = player.playing && Math.abs(goal - vis) < .08 ? vis + dt + (goal - vis - dt) * .08 : goal;
    const n = player.now(); $("clock").textContent = `${mmss(n)} / ${mmss(player.duration)}`; if (!seeking) $("seek").value = player.duration ? n / player.duration : 0;
    if (stale || vis !== was) {
      stale = false; bpmField(); draw(); drawOver();
      const k = song.grid ? lineAt(vis + .005) : -1, t = k >= 0 && lines()[k][2] ? `${lines()[k][2]}.${lines()[k][3]}` : "–"; if (t !== shown) { $("barpos").textContent = shown = t; const b = +t.split(".")[1]; LEDS.forEach((e, i) => e.classList.toggle("on", i + 1 === b)); }
      $("disc").style.transform = `rotate(${(vis * 200 % 360).toFixed(1)}deg)`; // 33⅓ vueltas por minuto
    }
  }
  requestAnimationFrame(frame);
})();
guard(async () => {
  const [sys, first] = await Promise.all(["/api/system", "/api/settings"].map(u => fetch(u).then(r => r.json()))); gpu = !!sys.gpu; applyPrefs(first);
  if (localStorage.batch) { // lo que se había elegido en versiones anteriores pasa a los ajustes
    const o = JSON.parse(localStorage.batch), old = { fmt: o.b_fmt }; for (const k of ["intro_style", "outro_style"]) old[k] = o["b_" + k]; for (const k of ["intro_bars", "outro_bars", "mix_bars"]) old[k] = +o["b_" + k];
    localStorage.removeItem("batch"); await savePrefs(old).catch(() => { });
  }
  $("speed").textContent = sys.gpu ? `Se usa tu tarjeta ${sys.gpu}.` : "Este ordenador no tiene una tarjeta NVIDIA compatible: usa la rápida. Las otras pueden tardar media hora o más por canción.";
})();
view("home");
guard(async () => { fetch("/api/batch").then(r => r.json()).then(b => $("outpath").textContent = b.folder); await list(); })();
