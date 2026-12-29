@echo off
chcp 65001 >nul
title Extended Studio
cd /d "%~dp0"
if exist ".venv\listo.txt" goto run
py -3.13 --version >nul 2>nul || goto nopython
echo Primera vez: preparando la aplicacion. Se descargan unos 3 GB; al separar la primera cancion, otros 2 GB.
py -3.13 -m venv .venv || goto error
.venv\Scripts\python.exe -m pip install torch==2.14.1 torchaudio==2.11.0 torchvision==0.29.1 --index-url https://download.pytorch.org/whl/cu126 || goto error
.venv\Scripts\python.exe -m pip install -r requirements.txt || goto error
if not exist bin mkdir bin
if not exist bin\ffmpeg.exe .venv\Scripts\python.exe -c "import imageio_ffmpeg,shutil;shutil.copy(imageio_ffmpeg.get_ffmpeg_exe(),'bin/ffmpeg.exe')" || goto error
.venv\Scripts\python.exe -W ignore -c "import torch,audio_separator,beat_this,fastapi,uvicorn,soundfile,soxr,scipy" || goto error
if not exist bin\ffmpeg.exe goto error
echo ok> .venv\listo.txt
:run
.venv\Scripts\python.exe -W ignore run.py %*
if errorlevel 1 goto error
exit /b
:nopython
echo Falta Python 3.13. Instalalo desde https://www.python.org/downloads/ y vuelve a abrir este archivo.
pause
exit /b 1
:error
echo.
echo Algo ha fallado. Copia el texto de arriba para poder revisarlo.
pause