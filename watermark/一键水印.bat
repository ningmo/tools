@echo off
setlocal

rem Prefer the standalone exe when present (no Python needed).
if exist "%~dp0watermark.exe" (
  start "" "%~dp0watermark.exe"
  exit /b 0
)
if exist "%~dp0快捷水印.exe" (
  start "" "%~dp0快捷水印.exe"
  exit /b 0
)

rem Fallback: run the Python source with any pythonw.exe found on this machine.
set "PYW="
if exist "%~dp0pythonw.exe" set "PYW=%~dp0pythonw.exe"
if not defined PYW for /f "delims=" %%i in ('where pythonw 2^>nul') do if not defined PYW set "PYW=%%i"

if not defined PYW (
  echo pythonw.exe not found.
  echo Install Python 3.9+ with Pillow, or just run watermark.exe.
  pause
  exit /b 1
)

start "" "%PYW%" "%~dp0watermark_gui.pyw"
endlocal
