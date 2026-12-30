"""Servidor local. Todo ocurre en este equipo: ninguna canción sale de él."""
import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import traceback
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from functools import partial
from itertools import count
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Body, FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import analysis, audioio, batch, cues, exports, extend, memory, rekordbox, separation, settings, tonality

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)
STEMS = {"vocals": "Voz", "instrumental": "Instrumental", "drums": "Batería", "bass": "Bajo", "other": "Melodía"}

# De cada canción solo hace falta guardar el original y estas tres pistas: lo demás se recalcula al abrirla.
CORE = ("vocals", "drums", "bass")
SMALL = {"vocals": "Voz.mp3", "drums": "Batería.mp3", "bass": "Bajo.mp3"}      # así quedan si la canción ya venía comprimida
DERIVED = ("mix.flac", "instrumental.flac", "other.flac", "extended.flac", "extended.wav")


@asynccontextmanager
async def lifespan(_):
    sweep()
    separation.drop_old()
    for m in projects():        # las guardadas con versiones anteriores también se pasan a MP3
        if m["saved"] and m["separated"]:
            tidy.submit(partial(shrink, m["id"]))
        if m["saved"] and m["bpm"] and not m["key"]:        # y se les busca la tonalidad
            tidy.submit(partial(find_key, m["id"]))
        if m["saved"] and m["bpm"] and not m["audio"]:      # y su análisis se apunta también aparte
            tidy.submit(partial(adopt, m["id"]))
    yield
    sweep()


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


class Worker:
    """Un trabajo pesado a la vez (la GPU no admite más). Lo que pide el usuario pasa delante del lote."""

    def __init__(self):
        self.q, self.n = queue.PriorityQueue(), count()
        threading.Thread(target=self._loop, daemon=True).start()

    def submit(self, fn, priority=0):
        self.q.put((priority, next(self.n), fn))

    def _loop(self):
        while True:
            fn = self.q.get()[2]
            try:
                fn()
            except Exception:
                traceback.print_exc()
            del fn


worker = Worker()                # análisis y separación
montage = ThreadPoolExecutor(1)  # montaje de la extended: no usa la GPU, puede ir a la vez
packing = ThreadPoolExecutor(2)  # archivos para la carpeta de Música
tidy = Worker()                  # pasa a MP3 las pistas de lo guardado, sin estorbar
tidying = {"pid": None, "stop": set()}
jobs: dict[str, dict] = {}
lock = threading.RLock()
_cache: dict = {}


@app.middleware("http")
async def same_origin(request: Request, call_next):
    """Impide que otra web abierta en el navegador dé órdenes a la aplicación."""
    origin = request.headers.get("origin")
    if request.method not in ("GET", "HEAD") and origin and urlparse(origin).netloc != request.headers.get("host"):
        return JSONResponse({"detail": "Origen no permitido"}, 403)
    response = await call_next(request)
    # el audio no se queda copiado en la memoria del navegador
    response.headers["Cache-Control"] = "no-store" if request.url.path.startswith("/api/") else "no-cache"
    return response


def folder(pid: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{12}", pid) or not (DATA / pid / "meta.json").exists():
        raise HTTPException(404, "Canción no encontrada")
    return DATA / pid


def load(pid):
    meta = json.loads((folder(pid) / "meta.json").read_text("utf-8"))
    meta.setdefault("saved", True)      # las de versiones anteriores se guardaban siempre
    for k in ("grid", "auto_grid"):     # canciones guardadas con la primera versión
        g = meta.get(k)
        if g and "marks" not in g:
            g.update(marks=[g.pop("down", 0)], sections=[{"start": g["beats"][0], "bpm": g["bpm"]}], free=not g["constant"])
    return meta


def save(meta):
    with lock:
        p = DATA / meta["id"] / "meta.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False), "utf-8")
        tmp.replace(p)


def update(pid, **kw):
    with lock:
        meta = load(pid)
        meta.update(kw)
        save(meta)
        if any(k in kw for k in (*memory.KEEP, "params", "audio")):
            memory.remember(meta, bool(kw.get("params")))
        return meta


def adopt(pid):
    """Las canciones guardadas con versiones anteriores no tenían huella."""
    try:
        update(pid, audio=memory.fingerprint(source(pid)[0]))
    except (HTTPException, OSError, ValueError):
        pass


def source(pid):
    f = folder(pid)
    dec = f / "decoded.wav"
    return audioio.read(dec if dec.exists() else audioio.to_native(f / load(pid)["file"], f))


def compact(f):
    """¿Están ya en MP3 las pistas de esta carpeta?"""
    return all((f / n).exists() for n in SMALL.values())


def leftovers(f):
    """Lo que sobra en la carpeta de una canción guardada, porque se puede rehacer."""
    out = [f / n for n in DERIVED if (f / n).exists()]
    for g in ("*.parte", "listo_*", "tmp_*", "decoded.wav"):      # listo_ y tmp_: de versiones anteriores
        out += f.glob(g)
    if compact(f):
        out += [f / f"{k}.flac" for k in CORE if (f / f"{k}.flac").exists()]
    return out


def shrink(pid):
    """Pasa a MP3 las pistas de una canción guardada que ya venía comprimida: ocupan la mitad y no se nota.

    Las FLAC se quedan hasta cerrar, para que lo que se descargue ahora salga de ellas.
    """
    f, src = DATA / pid, [DATA / pid / f"{k}.flac" for k in CORE]
    stamp = lambda: [p.stat().st_mtime_ns if p.exists() else 0 for p in src]
    parts = [f / f"{k}_mp3.parte" for k in CORE]

    def report(_):
        if pid in tidying["stop"]:
            raise InterruptedError

    with lock:
        try:
            meta = load(pid)
        except (HTTPException, OSError, ValueError):
            return
        if pid in tidying["stop"] or not (meta["saved"] and meta.get("lossy") and meta["separated"]) \
                or meta["sr"] not in audioio.MP3_RATES or compact(f) or not all(stamp()):
            return
        tidying["pid"], before = pid, stamp()
    try:
        for k, p, q in zip(CORE, src, parts):
            x, sr = audioio.read_internal(p)
            audioio.write_small(q, x, sr, f"{meta['name']} ({STEMS[k]})", report)
        with lock:
            if stamp() == before and all(q.exists() for q in parts):      # si se han vuelto a separar, estas ya no valen
                for k, q in zip(CORE, parts):
                    q.replace(f / SMALL[k])
    except InterruptedError:
        pass
    finally:
        for q in parts:
            q.unlink(missing_ok=True)
        tidying["pid"] = None


def material(pid):
    """Canción y pistas en memoria (solo se guarda la última)."""
    with lock:
        if _cache.get("pid") != pid:
            _cache.clear()
            x, sr = source(pid)
            f = folder(pid)
            st = {k: audioio.read_internal(p if (p := f / f"{k}.flac").exists() else f / SMALL[k], len(x))[0] for k in CORE}
            st["instrumental"] = x - st["vocals"]
            st["other"] = st["instrumental"] - st["drums"] - st["bass"]
            _cache.update(pid=pid, x=x, sr=sr, stems=st)
        return _cache["x"], _cache["stems"], _cache["sr"]


def ensure(pid, name):
    """Ruta de un archivo de la canción. Si es de los que se pueden recalcular y falta, lo rehace."""
    p = folder(pid) / name
    if p.exists() or name not in DERIVED and not (p.stem in CORE and compact(p.parent)):
        return p
    with lock:
        if p.exists():
            return p
        meta = load(pid)
        if name == "mix.flac":
            audioio.write_internal(p, *source(pid))
        elif name.startswith("extended"):
            if meta["extended"]:            # con el grid y las opciones con que se hizo
                made = meta["extended"].get("made") or {"grid": meta["grid"], "params": meta["params"] or meta["suggest"]}
                x, st, sr = material(pid)
                y, info = extend.render(x, st, sr, made["grid"], made["params"])
                _store(pid, y, sr)
                if meta["extended"].get("algo") != extend.ALGO:     # hecha con una versión anterior del programa
                    update(pid, extended={**meta["extended"], **info})
        elif meta["separated"]:
            _, st, sr = material(pid)
            audioio.write_internal(p, st[p.stem], sr, 20)
    return p


def _store(pid, y, sr):
    f = folder(pid)
    audioio.export(f / "extended.wav", y, sr, "wav32")
    audioio.write_internal(f / "extended.flac", y, sr, 20)


def sweep():
    """Al abrir y al cerrar: borra lo que no se ha guardado y deja lo guardado en lo imprescindible."""
    with lock:
        _cache.clear()
        for d in DATA.iterdir():
            if not d.is_dir() or not re.fullmatch(r"[0-9a-f]{12}", d.name):
                continue
            try:
                keep = load(d.name)["saved"]
            except HTTPException:
                keep = False            # copia a medias de un cierre inesperado
            except (OSError, ValueError, KeyError):
                continue                # ficha ilegible: mejor no tocarla
            if not keep:
                shutil.rmtree(d, ignore_errors=True)
                continue
            for x in leftovers(d):
                try:
                    shutil.rmtree(x) if x.is_dir() else x.unlink(missing_ok=True)
                except OSError:
                    pass


def suggestion(pid, grid):
    x, st, sr = material(pid)
    return settings.propose(st, x, sr, grid)


def public(meta):
    hot = meta.get("hot")
    return {**meta, "job": jobs.get(meta["id"]), "algo": extend.ALGO, "waiting": batch.owns(meta["id"]), "listed": batch.has(meta["id"]),
            "pads": PADS, "hot": {**hot, "list": cues.placed(hot["list"], meta["grid"])} if hot and meta["grid"] else None}


PADS = [{"key": k, "name": n, "color": c} for k, n, c in cues.PADS]


def start(pid, kind, fn, submit=None):
    if (jobs.get(pid) or {}).get("state") in ("queued", "running") or batch.owns(pid):
        raise HTTPException(409, "Esta canción ya se está procesando")
    job = jobs[pid] = {"kind": kind, "state": "queued", "progress": 0, "message": "En cola", "started": None}

    def report(p, msg):
        job.update(progress=round(float(p), 4), message=msg)

    def run():
        job.update(state="running", started=time.time())
        try:
            fn(report)
            job.update(state="done", progress=1)
        except Exception as e:
            traceback.print_exc()
            text = str(e) if isinstance(e, ValueError) else f"No se ha podido completar: {type(e).__name__}: {e}"
            job.update(state="error", message=text[:300])

    (submit or worker.submit)(run)


@app.get("/api/busy")
def busy():
    """Trabajos sin terminar: la ventana del programa lo consulta antes de cerrarse."""
    n = sum(j["state"] in ("queued", "running") for j in [*jobs.values(), *saving.values()]) + batch.pending() + rekordbox.pending()
    lost = []
    for p in DATA.glob("*/meta.json"):      # trabajo hecho que se perdería al cerrar
        try:
            m = json.loads(p.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if not m.get("saved", True) and not m.get("exported") and m.get("separated"):
            lost.append(m["name"])
    return {"app": "DJ Studio Extended", "pending": n, "unsaved": len(lost), "names": lost[:5]}


@app.post("/api/close")
def close():
    """La ventana se va a cerrar: limpia ahora, para que no quede nada ocupando sitio."""
    for _ in range(100):                # si está terminando de pasar una canción a MP3, unos segundos bastan
        if not tidying["pid"]:
            break
        time.sleep(0.1)
    sweep()
    return {"ok": True}


# ---------- Ajustes ----------

VERSION = (ROOT / "app" / "version.txt").read_text("utf-8").strip()
REPO = ROOT / "repositorio.txt"
REPO_RE = r"[\w.-]+/[\w.-]+"
RAW = os.environ.get("EXTENDED_RAW", "https://raw.githubusercontent.com")


def repository():
    try:
        return next((l.strip() for l in REPO.read_text("utf-8-sig").splitlines() if re.fullmatch(REPO_RE, l.strip())), "")
    except OSError:
        return ""


@app.get("/api/space")
def space():
    """Canciones del programa con lo que ocupan ahora (`size`) y lo que ocuparán al cerrar (`kept`)."""
    out = []
    for m in projects():
        d, size, kept = DATA / m["id"], 0, 0
        spare = set(leftovers(d))
        for f in d.iterdir():
            try:
                n = f.stat().st_size if f.is_file() else 0
            except OSError:
                continue
            size += n
            kept += n if f not in spare else 0
        out.append({**m, "size": size, "kept": kept if m["saved"] else 0,
                    "shrinking": tidying["pid"] == m["id"] and not compact(d)})
    return out


@app.get("/api/settings")
def get_settings():
    return settings.get()


@app.put("/api/settings")
def put_settings(body: dict = Body()):
    return _try(settings.put, body)


@app.delete("/api/settings")
def reset_settings():
    return settings.reset()


@app.get("/api/memory")
def memory_size():
    return memory.size()


@app.delete("/api/memory")
def memory_forget():
    """Olvida los análisis. Las canciones abiertas o guardadas conservan el suyo."""
    return memory.forget()


@app.post("/api/library/folder")
def library_folder():
    os.startfile(DATA)
    return {"ok": True}


@app.get("/api/update")
def update_check():
    """¿Hay una versión más nueva en el repositorio? La instala el programa al abrirse."""
    repo, latest, error = repository(), None, ""
    if repo:
        try:
            with urllib.request.urlopen(f"{RAW}/{repo}/HEAD/app/version.txt", timeout=6) as r:
                latest = r.read(40).decode().strip()
            if not re.fullmatch(r"\d+(\.\d+){1,3}", latest):
                latest, error = None, "Ese repositorio no contiene DJ Studio Extended."
        except urllib.error.HTTPError:
            error = "No encuentro el programa en ese repositorio. Comprueba el nombre y que sea público."
        except OSError:
            error = "No se ha podido consultar GitHub. Comprueba la conexión a internet."
    num = lambda v: [int(k) for k in v.split(".")]
    return {"version": VERSION, "repo": repo, "latest": latest, "error": error, "newer": bool(latest and num(latest) > num(VERSION))}


@app.put("/api/update")
def update_repo(body: dict = Body()):
    repo = re.sub(r"^(https?://)?(www\.)?github\.com/|(\.git)?/*$", "", str(body.get("repo", "")).strip())
    if repo and not re.fullmatch(REPO_RE, repo):
        raise HTTPException(400, "Escríbelo así: usuario/repositorio")
    REPO.write_text("Repositorio público de GitHub del que se actualiza el programa:\n" + repo + "\n", "utf-8")
    return update_check()


@app.get("/api/system")
def system():
    """Tarjeta NVIDIA, si la hay. Sin cargar PyTorch, que tarda varios segundos."""
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], capture_output=True, text=True,
                           timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        gpu = r.stdout.strip().splitlines()[0] if r.returncode == 0 and r.stdout.strip() else None
    except (OSError, subprocess.TimeoutExpired):
        gpu = None
    return {"gpu": gpu}


# ---------- Canciones ----------

@app.get("/api/projects")
def projects():
    out = []
    for p in DATA.glob("*/meta.json"):
        try:
            m = json.loads(p.read_text("utf-8"))
            out.append({**{k: m.get(k) for k in ("id", "name", "created", "separated", "duration", "lossy", "audio")}, "saved": m.get("saved", True),
                        "bpm": (m.get("grid") or {}).get("bpm"), "extended": bool(m.get("extended")), "hot": bool(m.get("hot")), "key": (m.get("key") or {}).get("camelot")})
        except Exception:
            continue
    return sorted(out, key=lambda m: -m["created"])


def ingest(file: UploadFile):
    """Guarda la copia de trabajo de una canción. -> (ficha, audio, frecuencia)"""
    name = Path(file.filename or "cancion").name
    pid = uuid.uuid4().hex[:12]
    f = DATA / pid
    f.mkdir()
    ext = re.sub(r"[^.a-z0-9]", "", Path(name).suffix.lower())[:8]
    src = f / f"original{ext}"
    with src.open("wb") as out:
        shutil.copyfileobj(file.file, out, 1 << 20)
    try:
        native = audioio.to_native(src, f)
        x, sr = audioio.read(native)
        if len(x) < sr * 10:
            raise ValueError("La canción es demasiado corta (mínimo 10 segundos).")
        audioio.write_internal(f / "mix.flac", x, sr)
    except Exception as e:
        shutil.rmtree(f, ignore_errors=True)
        raise HTTPException(400, str(e) if isinstance(e, ValueError) else "No se puede leer este archivo de audio.")
    meta = {"id": pid, "name": Path(name).stem, "filename": name, "bytes": src.stat().st_size, "file": src.name, "created": time.time(), "sr": sr,
            "duration": len(x) / sr, "lossy": ext in (".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wma"),
            "saved": False, "exported": False, "grid": None, "auto_grid": None, "separated": False, "suggest": None, "params": None, "extended": None, "hot": None, "files": {},
            "audio": memory.fingerprint(x), "remembered": False}
    known = memory.recall(meta["audio"])
    if known:                           # ya se analizó otro día: vuelve como la dejaste
        meta.update({k: known.get(k) for k in memory.KEEP}, remembered=True)
    save(meta)
    return meta, x, sr


def find_key(pid, x=None, sr=None):
    """Busca la tonalidad. Si algo falla, la canción se puede usar igual, solo que sin ella."""
    try:
        if x is None:
            if load(pid).get("key"):
                return None
            x, sr = source(pid)
        k = tonality.detect(x, sr)
        with lock:
            now = load(pid).get("key")
            return now if now and now["own"] else update(pid, key=k)["key"]
    except Exception:
        traceback.print_exc()


def analyse(pid, x=None, sr=None):
    def job(report):
        report(0.2, "Analizando BPM y compases")
        a, rate = (x, sr) if x is not None else source(pid)
        g = analysis.analyse(a, rate)
        report(0.85, "Buscando la tonalidad")
        find_key(pid, a, rate)
        update(pid, grid=g, auto_grid=g)

    start(pid, "analysis", job)


@app.post("/api/projects")
def create(file: UploadFile):
    meta, x, sr = ingest(file)
    if not meta["grid"]:
        analyse(meta["id"], x, sr)
    return public(meta)


@app.get("/api/projects/{pid}")
def get(pid: str):
    meta = load(pid)
    if not meta["grid"] and pid not in jobs and not batch.owns(pid):   # se cerró la aplicación a mitad del análisis
        analyse(pid)
    elif meta["grid"] and not meta.get("key") and (jobs.get(pid) or {}).get("state") not in ("queued", "running") and not batch.owns(pid) and pid not in _asked:
        _asked.add(pid)                 # canción de una versión anterior
        start(pid, "key", lambda report: (report(0.3, "Buscando la tonalidad"), find_key(pid)), montage.submit)
    return public(meta)


_asked: set = set()


@app.put("/api/projects/{pid}/key")
def set_key(pid: str, body: dict = Body()):
    """Tonalidad elegida a mano. Sin ella, vuelve a la detectada."""
    with lock:
        old = load(pid).get("key")
        auto = old["auto"] if old and old["own"] else old
        meta = update(pid, key=_try(tonality.chosen, body["camelot"], auto) if body.get("camelot") else auto)
    batch.keyed(pid, meta["key"])
    return public(meta)


@app.delete("/api/projects/{pid}")
def delete(pid: str):
    f = folder(pid)
    if (jobs.get(pid) or {}).get("state") in ("queued", "running") or batch.owns(pid):
        raise HTTPException(409, "Espera a que termine el proceso en curso")
    tidying["stop"].add(pid)
    while tidying["pid"] == pid:
        time.sleep(0.05)
    with lock:
        if _cache.get("pid") == pid:
            _cache.clear()
        try:
            shutil.rmtree(f)
        except OSError:                 # algún archivo está abierto en otro programa: lo demás ya se ha borrado
            shutil.rmtree(f, ignore_errors=True)
            if (f / "meta.json").exists():
                tidying["stop"].discard(pid)
                raise HTTPException(409, "Un archivo de esta canción está abierto en otro programa. Ciérralo y vuelve a intentarlo.")
    jobs.pop(pid, None)
    return {"ok": True}


@app.put("/api/projects/{pid}/saved")
def set_saved(pid: str, body: dict = Body()):
    meta = update(pid, saved=bool(body.get("saved")))
    if meta["saved"]:
        tidy.submit(partial(shrink, pid))
    return public(meta)


@app.post("/api/projects/{pid}/folder")
def project_folder(pid: str):
    """Abre en el Explorador la carpeta donde el programa guarda esta canción."""
    os.startfile(folder(pid))
    return {"ok": True}


@app.put("/api/projects/{pid}/grid")
def set_grid(pid: str, body: dict = Body()):
    beats = [float(b) for b in body["beats"]]
    if len(beats) < 8 or any(b <= a for a, b in zip(beats, beats[1:])):
        raise HTTPException(400, "Grid no válido")
    marks = sorted({int(m) for m in body["marks"]})
    if not marks or marks[0] < 0 or marks[-1] >= len(beats):
        raise HTTPException(400, "Grid no válido")
    old = load(pid)
    g = {**(old["grid"] or {}), "beats": beats, "marks": marks, "bpm": float(body["bpm"]),
         "constant": bool(body["constant"]), "free": bool(body.get("free")),
         "sections": [{"start": float(q["start"]), "bpm": float(q["bpm"])} for q in body["sections"]]}
    kw = {"grid": g}
    if old["separated"] and body.get("resuggest"):
        kw.update(suggest=suggestion(pid, g), suggest_algo=extend.ALGO, params=None)
    if old.get("hot") and body.get("resuggest"):
        if old["separated"] and not old["hot"]["own"]:
            x, st, sr = material(pid)
            kw["hot"] = {"list": cues.find(st, x, sr, g), "own": False}
        else:
            kw["hot"] = {**old["hot"], "list": cues.regrid(old["hot"]["list"], old["grid"], g)}
    batch.touched(pid, g["bpm"])
    return public(update(pid, **kw))


@app.post("/api/projects/{pid}/suggest")
def suggest_again(pid: str):
    """Vuelve a elegir las partes, para las canciones que se separaron con una versión anterior."""
    meta = load(pid)
    if not meta["separated"]:
        raise HTTPException(409, "Primero hay que separar las pistas")
    return public(update(pid, suggest=suggestion(pid, meta["grid"]), suggest_algo=extend.ALGO))


@app.post("/api/projects/{pid}/separate")
def separate(pid: str, body: dict = Body()):
    meta = load(pid)
    if not meta["grid"]:
        raise HTTPException(409, "Primero tiene que terminar el análisis")
    quality = body.get("quality") if body.get("quality") in ("fast", "max") else "high"

    start(pid, "separation", lambda report: split(pid, quality, report))
    return public(meta)


def split(pid, quality, report):
    x, sr = source(pid)
    st = separation.separate(x, sr, quality, lambda p, m: report(p * 0.95, m))
    report(0.97, "Guardando pistas")
    with lock:
        if _cache.get("pid") == pid:
            _cache.clear()
        for k in CORE:
            audioio.write_internal(folder(pid) / f"{k}.flac", st[k], sr, 20)
        for old in [folder(pid) / n for n in DERIVED[1:]]:  # de la separación anterior
            old.unlink(missing_ok=True)
        for n in SMALL.values():
            (folder(pid) / n).unlink(missing_ok=True)
    report(0.98, "Buscando las mejores partes y los hot cues")
    meta = load(pid)
    g, hot = meta["grid"], meta.get("hot")
    if not (hot and hot["own"]):
        hot = {"list": cues.find(st, x, sr, g), "own": False}
    mine = (memory.recall(meta.get("audio")) or {}).get("options")      # lo que cambiaste la última vez en su extended
    update(pid, separated=quality, split_at=int(time.time() * 1000), suggest=settings.propose(st, x, sr, g), suggest_algo=extend.ALGO,
           params=mine["params"] if mine and mine["grid"] == g else None, extended=None, exported=False, hot=hot)
    tidy.submit(partial(shrink, pid))


# ---------- Extended ----------

@app.post("/api/projects/{pid}/render")
def render(pid: str, p: dict = Body()):
    meta = load(pid)
    if not meta["separated"]:
        raise HTTPException(409, "Primero hay que separar las pistas")
    if p.get("intro_style") not in extend.INTRO_STYLES or p.get("outro_style") not in extend.OUTRO_STYLES:
        raise HTTPException(400, "Opciones no válidas")
    start(pid, "render", lambda report: assemble(pid, p, report), montage.submit)
    return public(meta)


def assemble(pid, p, report=lambda f, m: None):
    """Monta la extended con las opciones `p` sobre la propuesta automática y la guarda."""
    with lock:
        meta = load(pid)
        report(0.05, "Cargando las pistas")
        x, st, sr = material(pid)
        p = {"mix_bars": extend.MIX_BARS, **meta["suggest"], **p, "auto_exit": meta["suggest"]["exit"]}
        p.pop("vocal_bars", None)
        y, info = extend.render(x, st, sr, meta["grid"], p, lambda f, m: report(0.35 + 0.35 * f, m))
        report(0.75, "Guardando la extended")
        _store(pid, y, sr)
        info.update(version=int(time.time() * 1000), algo=extend.ALGO, made={"grid": meta["grid"], "params": p})
        info["hot"] = _extended_hot(meta, info)
        return update(pid, params=p, extended=info, exported=False)


def _extended_hot(meta, info):
    hot = meta.get("hot")
    return {"list": cues.for_extended(cues.placed(hot["list"], meta["grid"]), info, meta["sr"]) if hot else [], "own": False}


# ---------- Hot cues de cada canción ----------

def mark_cues(pid, report=lambda p, m: None):
    """Busca los hot cues. Sin pistas separadas hace una separación rápida que no se guarda."""
    meta = load(pid)
    if meta["separated"]:
        report(0.3, "Buscando los hot cues")
        x, st, sr = material(pid)
    else:
        x, sr = source(pid)
        st = separation.separate(x, sr, "fast", lambda p, m: report(p * 0.95, "Localizando voz y ritmo"))
    report(0.96, "Eligiendo los hot cues")
    hot = {"list": cues.find(st, x, sr, load(pid)["grid"]), "own": False}
    with lock:
        meta = update(pid, hot=hot)
        if meta["extended"]:
            update(pid, extended={**meta["extended"], "hot": _extended_hot(meta, meta["extended"])})


@app.post("/api/projects/{pid}/cues")
def find_cues(pid: str):
    meta = load(pid)
    if not meta["grid"]:
        raise HTTPException(409, "Primero tiene que terminar el análisis")
    start(pid, "cues", lambda report: mark_cues(pid, report), montage.submit if meta["separated"] else None)
    return public(meta)


@app.put("/api/projects/{pid}/cues")
def set_cues(pid: str, body: dict = Body()):
    """Hot cues retocados a mano, en la canción o en su extended."""
    with lock:
        meta = load(pid)
        ext = meta["extended"]
        if not meta["grid"] or body.get("extended") and not ext:
            raise HTTPException(409, "Todavía no se puede")
        if body.get("extended"):
            times = extend.beat_times(ext, (ext.get("made") or meta)["grid"], meta["sr"])
            new = _try(cues.edited, body.get("list"), times[0][times[1] == 0])
            return public(update(pid, extended={**ext, "hot": {"list": new, "own": True}}))
        new = _try(cues.edited, body.get("list"), analysis.bar_edges(meta["grid"])[:-1])
        meta = update(pid, hot={"list": new, "own": True})
        if ext and not (ext.get("hot") or {}).get("own"):
            meta = update(pid, extended={**ext, "hot": _extended_hot(meta, ext)})
        return public(meta)


# ---------- Audio y descargas ----------

@app.get("/api/projects/{pid}/audio/{name}")
def audio(pid: str, name: str):
    if name not in ("mix", "extended", *STEMS):
        raise HTTPException(404)
    f = ensure(pid, f"{name}.flac")
    if not f.exists():
        raise HTTPException(404, "Pista no disponible")
    return FileResponse(f, media_type="audio/flac")


saving: dict[tuple, dict] = {}      # descargas en marcha


@app.post("/api/projects/{pid}/save/{what}")
def save_file(pid: str, what: str, fmt: str = "mp3"):
    """Guarda en la carpeta de Música. Se llama hasta que diga que está: va contando por dónde va."""
    if fmt not in audioio.FORMATS or what not in ("extended", "all", *STEMS):
        raise HTTPException(404)
    meta = load(pid)
    if what == "extended" and not meta["extended"]:
        raise HTTPException(409, "Todavía no has creado la versión extended")
    if what != "extended" and not meta["separated"]:
        raise HTTPException(409, "Todavía no has separado las pistas")
    key = (pid, what, fmt)
    with lock:
        job = saving.get(key)
        if not job:
            job = saving[key] = {"state": "running", "progress": 0.0}
            packing.submit(_save_file, job, *key)
        elif job["state"] != "running":
            del saving[key]
    if job["state"] == "error":
        raise HTTPException(500, job["message"])
    return job


def _save_file(job, pid, what, fmt):
    report = lambda p: job.update(progress=round(float(p), 3))
    try:
        done = exports.write_stems(pid, fmt, report) if what == "all" else [exports.write(pid, what, fmt, report)]
        path = done[0][0].parent if what == "all" else done[0][0]
        hows = {h for _, h in done}
        job.update(path=str(path), how="igual" if hows == {"igual"} else "cambiada" if "cambiada" in hows else "nueva", state="done", progress=1)
    except Exception as e:
        traceback.print_exc()
        text = "No se ha podido guardar en la carpeta de Música. Comprueba el espacio del disco." if isinstance(e, OSError) else f"No se ha podido guardar: {type(e).__name__}"
        job.update(message=text, state="error")


@app.post("/api/downloads/folder")
def downloads_folder(body: dict = Body(default={})):
    """Abre la carpeta de lo descargado: la general, la de las extended o la de las pistas."""
    target = {"extended": exports.EXTENDED, "stems": exports.STEMS}.get(body.get("what"), exports.OUT)
    if body.get("what") == "stems" and body.get("id"):
        own = exports.STEMS / exports.safe(load(body["id"])["name"])
        target = own if own.is_dir() else target
    for d in (exports.EXTENDED, exports.STEMS, target):
        d.mkdir(parents=True, exist_ok=True)
    os.startfile(target)
    return {"ok": True}


# ---------- Varias canciones a la vez ----------

@app.post("/api/batch")
def batch_add(file: UploadFile, options: str = Form()):
    try:
        o = batch.clean(json.loads(options))
    except (ValueError, TypeError, KeyError):
        raise HTTPException(400, "Opciones no válidas")
    return batch.add(ingest(file)[0], o)


@app.get("/api/batch")
def batch_list():
    return batch.state()


@app.post("/api/batch/start")
def batch_start(body: dict = Body()):
    try:
        return batch.start([str(i) for i in body["ids"]], batch.clean(body["options"]))
    except (ValueError, TypeError, KeyError):
        raise HTTPException(400, "Opciones no válidas")


@app.post("/api/batch/remove")
def batch_remove(body: dict = Body()):
    return batch.remove([str(i) for i in body.get("ids", [])])


@app.post("/api/batch/cancel")
def batch_cancel():
    return batch.cancel()


# ---------- Hot cues para rekordbox ----------

def _try(fn, *a):
    try:
        return fn(*a)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except (TypeError, KeyError):
        raise HTTPException(400, "Petición no válida")
    except OSError:
        raise HTTPException(500, "No se ha podido leer o guardar el archivo. Comprueba que hay espacio y que no está abierto en otro programa.")


@app.get("/api/cues")
def cues_library():
    return rekordbox.library()


@app.post("/api/cues/open")
def cues_open(file: UploadFile):
    return _try(rekordbox.open_export, file.file.read())


@app.post("/api/cues/reopen")
def cues_reopen(body: dict = Body()):
    return _try(rekordbox.reopen, body.get("name"))


@app.get("/api/cues/state")
def cues_state(since: int = 0):
    return rekordbox.state(since)


@app.post("/api/cues/start")
def cues_start(body: dict = Body()):
    return _try(rekordbox.start, body.get("ids"))


@app.post("/api/cues/cancel")
def cues_cancel():
    return rekordbox.cancel()


@app.post("/api/cues/toggle")
def cues_toggle(body: dict = Body()):
    return _try(rekordbox.toggle, body.get("i"), body.get("key"), bool(body.get("on")))


@app.post("/api/cues/save")
def cues_save(body: dict = Body()):
    return _try(rekordbox.save, body.get("ids"), bool(body.get("keep")))


@app.get("/api/cues/songs")
def cues_songs():
    return rekordbox.songs()


@app.post("/api/cues/export")
def cues_export(body: dict = Body()):
    return _try(rekordbox.export, body.get("ids"), bool(body.get("extended")), bool(body.get("keep")), body.get("fmt"))


@app.post("/api/cues/restore")
def cues_restore(body: dict = Body()):
    return _try(rekordbox.restore, body.get("name"))


@app.post("/api/cues/folder")
def cues_folder(body: dict = Body()):
    target = rekordbox.COPIES if body.get("copies") else exports.OUT
    target.mkdir(parents=True, exist_ok=True)
    os.startfile(target)
    return {"ok": True}


@app.get("/api/cues/audio/{i}")
def cues_audio(i: int):
    p = rekordbox.sound(i)
    if not p:
        raise HTTPException(404, "No encuentro la canción")
    return FileResponse(p)


app.mount("/", StaticFiles(directory=ROOT / "app" / "static", html=True))
