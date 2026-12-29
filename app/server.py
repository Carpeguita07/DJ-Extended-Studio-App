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
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from itertools import count
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Body, FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import analysis, audioio, batch, extend, rekordbox, separation

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)
STEMS = {"vocals": "Voz", "instrumental": "Instrumental", "drums": "Batería", "bass": "Bajo", "other": "Melodía"}

# De cada canción solo hace falta guardar el original y estas tres pistas: lo demás se recalcula al abrirla.
CORE = ("vocals", "drums", "bass")
DERIVED = ("mix.flac", "instrumental.flac", "other.flac", "extended.flac", "extended.wav")


@asynccontextmanager
async def lifespan(_):
    sweep()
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
packing = ThreadPoolExecutor(2)  # archivos para descargar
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
        return meta


def source(pid):
    f = folder(pid)
    dec = f / "decoded.wav"
    return audioio.read(dec if dec.exists() else f / load(pid)["file"])


def material(pid):
    """Canción y pistas en memoria (solo se guarda la última)."""
    with lock:
        if _cache.get("pid") != pid:
            _cache.clear()
            x, sr = source(pid)
            st = {k: audioio.read_internal(folder(pid) / f"{k}.flac")[0] for k in CORE}
            st["instrumental"] = x - st["vocals"]
            st["other"] = st["instrumental"] - st["drums"] - st["bass"]
            _cache.update(pid=pid, x=x, sr=sr, stems=st)
        return _cache["x"], _cache["stems"], _cache["sr"]


def ensure(pid, name):
    """Ruta de un archivo de la canción. Si es de los que se pueden recalcular y falta, lo rehace."""
    p = folder(pid) / name
    if p.exists() or name not in DERIVED:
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
            for x in [d / n for n in DERIVED] + list(d.glob("*.parte")) + list(d.glob("listo_*")) + list(d.glob("tmp_*")):
                try:
                    shutil.rmtree(x) if x.is_dir() else x.unlink(missing_ok=True)
                except OSError:
                    pass


def suggestion(pid, grid):
    x, st, sr = material(pid)
    return extend.suggest(st, x, sr, grid)


def public(meta):
    return {**meta, "job": jobs.get(meta["id"]), "algo": extend.ALGO}


def start(pid, kind, fn, submit=None):
    if (jobs.get(pid) or {}).get("state") in ("queued", "running"):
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
    n = sum(j["state"] in ("queued", "running") for j in list(jobs.values())) + batch.pending() + rekordbox.pending()
    lost = []
    for p in DATA.glob("*/meta.json"):      # trabajo hecho que se perdería al cerrar
        try:
            m = json.loads(p.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if not m.get("saved", True) and not m.get("exported") and m.get("separated"):
            lost.append(m["name"])
    return {"app": "Extended Studio", "pending": n, "unsaved": len(lost), "names": lost[:5]}


@app.post("/api/close")
def close():
    """La ventana se va a cerrar: limpia ahora, para que no quede nada ocupando sitio."""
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
    out = []
    for m in projects():
        size = sum(f.stat().st_size for f in (DATA / m["id"]).iterdir() if f.is_file())
        out.append({**m, "size": size})
    return out


@app.get("/api/update")
def update_check():
    """¿Hay una versión más nueva en el repositorio? La instala el programa al abrirse."""
    repo, latest, error = repository(), None, ""
    if repo:
        try:
            with urllib.request.urlopen(f"{RAW}/{repo}/HEAD/app/version.txt", timeout=6) as r:
                latest = r.read(40).decode().strip()
            if not re.fullmatch(r"\d+(\.\d+){1,3}", latest):
                latest, error = None, "Ese repositorio no contiene Extended Studio."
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
        raise HTTPException(400, "Escríbelo así: usuario/extended-studio")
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
            out.append({**{k: m.get(k) for k in ("id", "name", "created", "separated")}, "saved": m.get("saved", True)})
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
    meta = {"id": pid, "name": Path(name).stem, "file": src.name, "created": time.time(), "sr": sr,
            "duration": len(x) / sr, "lossy": ext in (".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wma"),
            "saved": False, "exported": False, "grid": None, "auto_grid": None, "separated": False, "suggest": None, "params": None, "extended": None}
    save(meta)
    return meta, x, sr


def analyse(pid, x=None, sr=None):
    def job(report):
        report(0.2, "Analizando BPM y compases")
        a, rate = (x, sr) if x is not None else source(pid)
        g = analysis.analyse(a, rate)
        update(pid, grid=g, auto_grid=g)

    start(pid, "analysis", job)


@app.post("/api/projects")
def create(file: UploadFile):
    meta, x, sr = ingest(file)
    analyse(meta["id"], x, sr)
    return public(meta)


@app.get("/api/projects/{pid}")
def get(pid: str):
    meta = load(pid)
    if not meta["grid"] and pid not in jobs and not batch.owns(pid):   # se cerró la aplicación a mitad del análisis
        analyse(pid)
    return public(meta)


@app.delete("/api/projects/{pid}")
def delete(pid: str):
    f = folder(pid)
    if (jobs.get(pid) or {}).get("state") in ("queued", "running") or batch.owns(pid):
        raise HTTPException(409, "Espera a que termine el proceso en curso")
    with lock:
        if _cache.get("pid") == pid:
            _cache.clear()
        shutil.rmtree(f)
    jobs.pop(pid, None)
    return {"ok": True}


@app.put("/api/projects/{pid}/saved")
def set_saved(pid: str, body: dict = Body()):
    return public(update(pid, saved=bool(body.get("saved"))))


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
        kw["suggest"], kw["params"] = suggestion(pid, g), None
    return public(update(pid, **kw))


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
    st = separation.separate(x, sr, quality, lambda p, m: report(p * 0.96, m))
    report(0.97, "Guardando pistas")
    with lock:
        if _cache.get("pid") == pid:
            _cache.clear()
        for k in CORE:
            audioio.write_internal(folder(pid) / f"{k}.flac", st[k], sr, 20)
        for old in [folder(pid) / n for n in DERIVED[1:]] + list(folder(pid).glob("listo_*")):  # de la separación anterior
            old.unlink(missing_ok=True)
    report(0.99, "Buscando las mejores partes")
    g = load(pid)["grid"]
    update(pid, separated=quality, suggest=extend.suggest(st, x, sr, g), params=None, extended=None, exported=False)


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
        return update(pid, params=p, extended=info, exported=False)


# ---------- Audio y descargas ----------

@app.get("/api/projects/{pid}/audio/{name}")
def audio(pid: str, name: str):
    if name not in ("mix", "extended", *STEMS):
        raise HTTPException(404)
    f = ensure(pid, f"{name}.flac")
    if not f.exists():
        raise HTTPException(404, "Pista no disponible")
    return FileResponse(f, media_type="audio/flac")


_made: dict[Path, dict] = {}       # archivos listos para descargar o en marcha


def _pack(pid, what, fmt):
    """Prepara (una sola vez) el archivo que se va a descargar. -> su ficha, con el trabajo en `future`."""
    if fmt not in audioio.FORMATS or what not in ("extended", "all", *STEMS):
        raise HTTPException(404)
    f, meta = folder(pid), load(pid)
    if what == "extended" and not meta["extended"]:
        raise HTTPException(404, "Todavía no has creado la versión extended")
    if what != "extended" and not meta["separated"]:
        raise HTTPException(404, "Todavía no has separado las pistas")
    base, bpm = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", meta["name"]), f"{meta['grid']['bpm']:g}"
    ext = "zip" if what == "all" else audioio.FORMATS[fmt][0]
    label = f"(Extended) {bpm} BPM" if what == "extended" else "(Pistas)" if what == "all" else f"({STEMS[what]})"
    mark = f"{meta['extended']['version']}_{bpm}" if what == "extended" else str(meta["separated"])
    path = f / f"listo_{what}_{fmt}_{mark}.{ext}"
    with lock:
        item = _made.get(path)
        failed = item and item["future"].done() and item["future"].exception()
        if not item or failed or (item["future"].done() and not path.exists()):
            item = _made[path] = {"progress": 0.0, "path": path, "name": f"{base} {label}.{ext}"}
            item["future"] = packing.submit(_build, item, pid, what, fmt, meta, base)
        return item


def _build(item, pid, what, fmt, meta, base):
    path = item["path"]
    tmp = path.with_name(f"tmp_{uuid.uuid4().hex}")
    tmp.mkdir()
    done = dict.fromkeys(STEMS if what == "all" else [what], 0.0)

    def one(name):
        def report(p):
            done[name] = p
            item["progress"] = round(sum(done.values()) / len(done), 3)

        if name == "extended":
            x, sr = audioio.read(ensure(pid, "extended.wav"))
            title, bpm = f"{meta['name']} (Extended)", meta["grid"]["bpm"]
        else:
            x, sr = audioio.read_internal(ensure(pid, f"{name}.flac"))
            title, bpm = f"{meta['name']} ({STEMS[name]})", None
        out = tmp / f"{base} ({STEMS.get(name, 'Extended')}).{audioio.FORMATS[fmt][0]}"
        gain = audioio.export(out, x, sr, fmt, title, bpm, report)
        report(1)
        return out, gain

    try:
        if what == "all":
            with ThreadPoolExecutor(3) as pool:
                files = [p for p, _ in pool.map(one, STEMS)]
            out, item["gain"] = tmp / "pistas.zip", 0
            with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:
                for p in files:
                    z.write(p, p.name)
                    p.unlink()
        else:
            out, item["gain"] = one(what)
        for old in path.parent.glob(f"listo_{what}_{fmt}_*"):       # de un montaje anterior
            try:
                old.unlink()
            except OSError:
                pass
        out.replace(path)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@app.get("/api/projects/{pid}/prepare/{what}")
def prepare(pid: str, what: str, fmt: str = "wav24"):
    """Va creando el archivo y dice por dónde va, para que la descarga empiece al momento."""
    item = _pack(pid, what, fmt)
    if item["future"].done():
        item["future"].result()
    return {"ready": item["future"].done(), "progress": item["progress"]}


@app.get("/api/projects/{pid}/export/{what}")
def export(pid: str, what: str, fmt: str = "wav24"):
    item = _pack(pid, what, fmt)
    item["future"].result()
    update(pid, exported=True)
    return FileResponse(item["path"], filename=item["name"], headers={"X-Gain-Db": str(item["gain"])})


# ---------- Varias canciones a la vez ----------

@app.post("/api/batch")
def batch_add(file: UploadFile, options: str = Form()):
    try:
        o = batch.clean(json.loads(options))
    except (ValueError, TypeError, KeyError):
        raise HTTPException(400, "Opciones no válidas")
    meta, x, sr = ingest(file)
    return batch.add(meta, o)


@app.get("/api/batch")
def batch_list():
    return batch.state()


@app.post("/api/batch/cancel")
def batch_cancel():
    return batch.cancel()


@app.post("/api/batch/clear")
def batch_clear():
    return batch.clear()


@app.post("/api/batch/folder")
def batch_folder():
    batch.OUT.mkdir(parents=True, exist_ok=True)
    os.startfile(batch.OUT)
    return {"ok": True}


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


@app.post("/api/cues/restore")
def cues_restore(body: dict = Body()):
    return _try(rekordbox.restore, body.get("name"))


@app.post("/api/cues/folder")
def cues_folder(body: dict = Body()):
    target = rekordbox.COPIES if body.get("copies") else batch.OUT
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
