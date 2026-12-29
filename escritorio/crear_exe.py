"""Crea «Extended Studio.exe» con el compilador de C# que ya trae Windows.

Uso: python escritorio/crear_exe.py <carpeta del paquete Microsoft.Web.WebView2 descomprimido> <salida.exe>
"""
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
wv, out = Path(sys.argv[1]), Path(sys.argv[2]).resolve()
tmp = Path(tempfile.mkdtemp())

with zipfile.ZipFile(tmp / "programa.zip", "w", zipfile.ZIP_DEFLATED) as z:
    for name in ("run.py", "Extended Studio.bat", "requirements.txt", "repositorio.txt", "README.md"):
        z.write(ROOT / name, name)
    for f in sorted((ROOT / "app").rglob("*")):
        if f.is_file() and "__pycache__" not in f.parts:
            z.write(f, f.relative_to(ROOT).as_posix())

S = 256
im = Image.new("RGBA", (S * 4, S * 4), (0, 0, 0, 0))
d = ImageDraw.Draw(im)
d.rounded_rectangle((0, 0, S * 4 - 1, S * 4 - 1), 200, fill="#1a1c20")
for x, h, c in ((150, 260, "#45bdb2"), (330, 520, "#ff7d5c"), (510, 700, "#ff7d5c"), (690, 440, "#ff7d5c"), (870 - 60, 200, "#cfd5dd")):
    d.rounded_rectangle((x, 512 - h // 2, x + 96, 512 + h // 2), 40, fill=c)
im.resize((S, S), Image.LANCZOS).save(tmp / "icono.ico", sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])

lib = wv / "lib" / "net462"
core, forms = lib / "Microsoft.Web.WebView2.Core.dll", lib / "Microsoft.Web.WebView2.WinForms.dll"
res = {"programa.zip": tmp / "programa.zip", "requisitos_v1.txt": HERE / "requisitos_v1.txt", core.name: core, forms.name: forms,
       "WebView2Loader.dll": wv / "runtimes" / "win-x64" / "native" / "WebView2Loader.dll"}
version = (ROOT / "app" / "version.txt").read_text("utf-8").strip()
code = (HERE / "Programa.cs").read_text("utf-8")
assert code.count('"0.0.0.0"') == 1
(tmp / "Programa.cs").write_text(code.replace('"0.0.0.0"', f'"{version}.0.0"'), "utf-8")
csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
cmd = [csc, "/nologo", "/target:winexe", "/platform:x64", "/optimize+", "/codepage:65001", f"/win32icon:{tmp / 'icono.ico'}", f"/out:{out}",
       "/r:System.IO.Compression.dll", "/r:System.IO.Compression.FileSystem.dll", "/r:Microsoft.CSharp.dll", f"/r:{core}", f"/r:{forms}",
       *[f"/resource:{p},{n}" for n, p in res.items()], tmp / "Programa.cs"]
r = subprocess.run(list(map(str, cmd)), capture_output=True, text=True, errors="replace")
print(r.stdout, r.stderr)
r.check_returncode()
print(out, round(out.stat().st_size / 1e6, 1), "MB")
