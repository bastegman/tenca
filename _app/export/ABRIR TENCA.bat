@echo off
rem Abre Tenca sin ventana de consola (lo mismo que el acceso directo "Tenca" del escritorio).
rem Con una ventana de mensajes, para ver que pasa si no abre: _app\Tenca.bat
set "PY="
set "PYW="
if exist "%~dp0_app\python.txt" set /p PY=<"%~dp0_app\python.txt"
if defined PY if exist "%PY%" for %%I in ("%PY%") do set "PYW=%%~dpIpythonw.exe"
if defined PYW if exist "%PYW%" (
  start "" /d "%~dp0_app" "%PYW%" "%~dp0_app\server.py" %*
  exit /b 0
)
rem sin pythonw.exe: con la ventana de mensajes, como antes
call "%~dp0_app\Tenca.bat" %*
