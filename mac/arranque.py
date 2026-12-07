# -*- coding: utf-8 -*-
"""Arranque de Tenca en macOS: lo ejecuta el lanzador Tenca.app como hijo suyo, con el Python del entorno de la app.

    ~/Library/Application Support/Tenca/venv/bin/python3 ~/Library/Application Support/Tenca/arranque.py [args]

El instalador (mac/instalar.sh) lo copia a ~/Library/Application Support/Tenca/arranque.py en cada versión, así que
puede cambiar libremente; el lanzador, no (macOS ata los permisos de micrófono y audio del sistema a su firma).

- PATH: añade ~/.local/bin, /opt/homebrew/bin y /usr/local/bin (una app abierta desde el Finder hereda un PATH mínimo
  y no encontraría, por ejemplo, la CLI de un agente local), PYTHONUTF8=1 y PYTHONIOENCODING=utf-8.
- SIGUSR1 ignorada: el lanzador la manda al reabrir Tenca con ella ya abierta; una señal ignorada sigue ignorada tras
  exec, así que el servidor no muere por ella hasta que la use para enseñar la ventana.
- Sin ~/Tenca/_app/server.py lo apunta en ~/Library/Logs/Tenca/arranque.log y sale con 3 (el lanzador lo enseña como
  «instalación incompleta»).
- Si no, entra en ~/Tenca/_app y se sustituye por el servidor con os.execv: el mismo proceso, que sigue siendo hijo
  del lanzador (el proceso responsable de los permisos para macOS).

Solo usa la biblioteca estándar.
"""
import datetime
import os
import signal
import sys

RUTAS_EXTRA = ("/opt/homebrew/bin", "/usr/local/bin")  # detrás de ~/.local/bin, que depende del HOME
RUTAS_BASE = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
SALIDA_INCOMPLETA = 3


def carpeta_app():
    """~/Tenca/_app: el código de la app (su carpeta padre, ~/Tenca, es la de las reuniones)."""
    return os.path.join(os.path.expanduser("~"), "Tenca", "_app")


def fichero_log():
    return os.path.join(os.path.expanduser("~"), "Library", "Logs", "Tenca", "arranque.log")


def preparar_entorno(env):
    """Fija en `env` (os.environ) el PATH con las rutas extra al final, sin repetir ninguna, y la codificación."""
    partes = [p for p in env.get("PATH", "").split(os.pathsep) if p] or list(RUTAS_BASE)
    for ruta in (os.path.join(os.path.expanduser("~"), ".local", "bin"), *RUTAS_EXTRA):
        if ruta not in partes:
            partes.append(ruta)
    env["PATH"] = os.pathsep.join(partes)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"


def apuntar(texto):
    """Una línea con fecha en arranque.log; si no se puede escribir, a stderr (el lanzador la ve)."""
    linea = f"{datetime.datetime.now().isoformat(timespec='seconds')} {texto}\n"
    try:
        os.makedirs(os.path.dirname(fichero_log()), exist_ok=True)
        with open(fichero_log(), "a", encoding="utf-8") as f:
            f.write(linea)
    except OSError:
        pass
    try:
        sys.stderr.write(linea)
    except (OSError, ValueError, AttributeError):
        pass


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # lo que escriban el servidor y sus hijos (reuniones, audios, notas, datos), solo para esta cuenta: abierta por
    # LaunchServices o por el LaunchAgent, hereda el 022 de launchd y las demas cuentas del Mac podian leerlo
    os.umask(0o077)
    sigusr1 = getattr(signal, "SIGUSR1", None)  # no existe en Windows (los tests corren también allí)
    if sigusr1 is not None:
        signal.signal(sigusr1, signal.SIG_IGN)
    preparar_entorno(os.environ)
    app = carpeta_app()
    server = os.path.join(app, "server.py")
    if not os.path.isfile(server):
        apuntar(f"falta {server}: Tenca no está instalada del todo; vuelve a ejecutar la línea de instalación")
        return SALIDA_INCOMPLETA
    os.chdir(app)
    os.execv(sys.executable, [sys.executable, "-u", server, *argv])
    return 0  # solo con un execv de prueba: el de verdad no vuelve


if __name__ == "__main__":
    sys.exit(main())
