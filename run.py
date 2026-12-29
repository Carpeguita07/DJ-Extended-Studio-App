"""Arranca DJ Studio Extended y abre su ventana."""
import os
import socket
import subprocess
import sys
import threading
import time
import warnings
import webbrowser
from pathlib import Path

warnings.filterwarnings("ignore")
PORT = int(os.environ.get("PORT", 8765))
URL = f"http://127.0.0.1:{PORT}/"


def listening():
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def open_window():
    for base in (os.environ.get("ProgramFiles(x86)", ""), os.environ.get("ProgramFiles", "")):
        edge = Path(base) / "Microsoft/Edge/Application/msedge.exe"
        if edge.exists():
            subprocess.Popen([str(edge), f"--app={URL}", "--window-size=1440,980"])
            return
    webbrowser.open(URL)


def wait_and_open():
    while not listening():
        time.sleep(0.2)
    open_window()


if __name__ == "__main__":
    show = "--no-window" not in sys.argv
    if listening():
        if show:
            open_window()
        sys.exit()
    import uvicorn
    from app.server import app
    if show:
        threading.Thread(target=wait_and_open, daemon=True).start()
    print(f"DJ Studio Extended está en marcha en {URL}\nDeja esta ventana abierta mientras lo uses. Para salir, ciérrala.")
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
