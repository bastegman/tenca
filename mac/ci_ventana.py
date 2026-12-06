# -*- coding: utf-8 -*-
"""CI de macOS: la ventana de Tenca de verdad (pywebview, WKWebView) con su icono en la barra de menus
(_app/mac_ventana.py), con el servidor real en un puerto libre y datos temporales. Solo en GitHub Actions: fuera sale
con 2 sin hacer nada (abre una ventana y pone un icono en la barra de menus).

Tres arranques, cada uno en su proceso (el codigo de la app se copia a una carpeta temporal, como ~/Tenca/_app):
  1. «salir», a mano (sin lanzador): el icono en la barra (logo plantilla y el menu de la bandeja), politica Accessory
     (sin Dock), la ventana visible con la interfaz cargada (titulo del documento «Tenca» leido de WKWebView y ningun
     aviso «Algo ha fallado en la interfaz» en la pagina), se oculta, SIGUSR1 desde fuera (lo que manda Tenca.app al
     reabrirla) la vuelve a ensenar, y «Salir de Tenca» del menu apaga limpio (codigo 0, «apagado» en server.log).
  2. «lanzador», como lo arranca Tenca.app (TENCA_LANZADOR y TENCA_LANZADOR_PID, hijo de un lanzador falso) y con
     --oculta: la ventana oculta y el icono puesto; se mata el lanzador con SIGKILL y Tenca se apaga sola.
  3. «terminar», a mano y con la ventana visible: NSRunningApplication.terminate() sobre ESE proceso manda el Apple
     Event «salir», el mismo que manda macOS al cerrar la sesion o reiniciar. Tenca no puede cancelarlo (eso pararia el
     cierre de sesion): sale sola en <=15 s y con el apagado limpio.

Uso: "$RUNNER_TEMP/venv-lock/bin/python" mac/ci_ventana.py   (sale con 0 si todo va bien, 1 si no, 2 fuera de la CI)
"""
import json
import os
import re
import runpy
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback

AQUI = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(AQUI), "_app")
ARRANQUE_S = 120.0  # la primera ventana de WebKit en un runner recien arrancado puede tardar
PASO_S = 30.0
# lo que mira la pagina: los avisos de error que pone app.js (avisoError -> toast «err») y que hay interfaz
JS = ("JSON.stringify({estado: document.readyState, cuerpo: document.body ? document.body.children.length : 0,"
      " errores: Array.from(document.querySelectorAll('#toasts .toast.err')).map(e => e.textContent.slice(0, 300))})")


def puerto_libre():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ----------------------------------------------------------------------------- el hijo: la app con un guion
def hijo(modo, app_dir, puerto, datos, informe, oculta):
    sys.path.insert(0, app_dir)
    os.chdir(app_dir)
    server_py = os.path.join(app_dir, "server.py")
    sys.argv = [server_py, "--port", str(puerto), "--data", datos] + (["--oculta"] if oculta else [])
    hecho = {}

    def escribir(**kw):
        hecho.update(kw)
        tmp = informe + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(hecho, f, ensure_ascii=False, indent=1)
        os.replace(tmp, informe)

    def esperar(cond, tope):
        fin = time.monotonic() + tope
        while time.monotonic() < fin:
            try:
                v = cond()
            except Exception:
                v = None
            if v:
                return v
            time.sleep(0.2)
        raise TimeoutError(f"no se cumple en {tope:.0f} s")

    def en_principal(fn, tope=10.0):
        from PyObjCTools import AppHelper
        caja, listo = {}, threading.Event()

        def aqui():
            try:
                caja["v"] = fn()
            except Exception:
                caja["e"] = traceback.format_exc()
            finally:
                listo.set()
        AppHelper.callAfter(aqui)
        if not listo.wait(tope):
            raise TimeoutError("el hilo principal no contesta")
        if "e" in caja:
            raise RuntimeError(caja["e"])
        return caja["v"]

    def guion():
        try:
            import AppKit
            W = esperar(lambda: getattr(sys.modules.get("api"), "WINDOW", None), ARRANQUE_S)
            esperar(lambda: W.has_tray, ARRANQUE_S)

            def leer_barra():
                it = W.tray.item
                bt = it.button()
                img = bt.image()
                return {"titulo": str(bt.title()), "imagen": img is not None,
                        "plantilla": bool(img is not None and img.isTemplate()),
                        "menu": [str(x.title()) for x in it.menu().itemArray()],
                        "politica": int(AppKit.NSApplication.sharedApplication().activationPolicy()),
                        # (informativo) el icono en su ventana de la barra: macOS puede esconderlo si no cabe
                        "item_visible": bool(it.isVisible()) if hasattr(it, "isVisible") else None,
                        "en_pantalla": bool(bt.window() is not None and bt.window().isVisible())}

            def visible():
                return bool(W.w.native.isVisible())
            escribir(etapa="barra", pid=os.getpid(), barra=en_principal(leer_barra),
                     vigia=any(t.name == "vigia-lanzador" for t in threading.enumerate()))
            if modo != "salir":
                time.sleep(2.0)  # (por si se fuera a ensenar tarde)
                escribir(etapa="lista", visible=en_principal(visible))
                return
            esperar(lambda: W.w.events.loaded.is_set(), ARRANQUE_S)
            from webview.platforms.cocoa import BrowserView

            def titulo_doc():
                return str(BrowserView.instances[W.w.uid].webview.title() or "")
            esperar(lambda: en_principal(titulo_doc) == "Tenca", PASO_S)
            time.sleep(3.0)  # que arranquen los modulos de la pagina y, si fallan, salga su aviso
            caja = {}
            t = threading.Thread(target=lambda: caja.update(r=W.w.run_js(JS)), daemon=True)
            t.start()
            t.join(PASO_S)  # (run_js espera a WebKit sin tope)
            escribir(etapa="cargada", visible=en_principal(visible), titulo_doc=en_principal(titulo_doc),
                     js=json.loads(caja["r"]) if isinstance(caja.get("r"), str) else caja.get("r"))
            W.hide()
            esperar(lambda: not en_principal(visible), PASO_S)
            escribir(etapa="oculta")
            esperar(lambda: en_principal(visible), PASO_S)  # SIGUSR1 desde el proceso padre
            escribir(etapa="reabierta", politica_reabierta=en_principal(
                lambda: int(AppKit.NSApplication.sharedApplication().activationPolicy())))
            en_principal(lambda: W.tray.objetivo.salir_(None))  # como un clic en «Salir de Tenca»
            escribir(etapa="saliendo")
        except Exception:
            escribir(etapa="error", error=traceback.format_exc())

    threading.Thread(target=guion, daemon=True, name="ci-guion").start()
    runpy.run_path(server_py, run_name="__main__")


def lanzador(args):
    """Un lanzador falso: el hijo con el entorno que le pone Tenca.app, y espera."""
    env = dict(os.environ, TENCA_LANZADOR="1", TENCA_LANZADOR_PID=str(os.getpid()))
    sys.exit(subprocess.call([sys.executable, "-u", os.path.abspath(__file__), "--hijo"] + args, env=env))


# ----------------------------------------------------------------------------- el padre: arranca, mira y decide
class Fallos(list):
    def mira(self, ok, que):
        print(("  OK    " if ok else "  FALLA ") + que, flush=True)
        if not ok:
            self.append(que)


def leer(informe):
    try:
        with open(informe, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def esperar_etapa(informe, etapas, proc, tope):
    fin = time.monotonic() + tope
    while time.monotonic() < fin:
        d = leer(informe)
        if d.get("etapa") in etapas or d.get("etapa") == "error":
            return d
        if proc.poll() is not None:
            return leer(informe)
        time.sleep(0.2)
    return leer(informe)


def vivo(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def log_de(datos):
    try:
        with open(os.path.join(datos, "server.log"), encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def apagado(log):
    """La ultima linea de shutdown() («apagado», justo antes de os._exit): el apagado limpio llego al final."""
    return re.search(r"(^|\s)apagado\s*$", log, re.M) is not None


def matar(proc):
    if proc.poll() is None:
        proc.kill()
        proc.wait(10)


def comun(f, d):
    b = d.get("barra") or {}
    f.mira(d.get("etapa") not in (None, "error"), f"arranca con el icono puesto ({d.get('error') or d.get('etapa')})")
    f.mira(b.get("politica") == 1, f"política Accessory, sin Dock ({b.get('politica')})")
    f.mira(b.get("imagen") and b.get("plantilla"), "icono: el logo como imagen plantilla")
    menu = b.get("menu") or []
    f.mira(all(x in menu for x in ("Abrir Tenca", "Grabar", "Salir de Tenca")), f"menú de la bandeja ({menu})")
    print(f"  (info) icono visible {b.get('item_visible')}, en pantalla {b.get('en_pantalla')}, texto "
          f"{b.get('titulo')!r}", flush=True)


def escenario_salir(base, root_app, f):
    print("== 1. a mano: ventana, barra, SIGUSR1 y Salir del menú", flush=True)
    datos, informe = os.path.join(base, "datos1"), os.path.join(base, "informe1.json")
    p = subprocess.Popen([sys.executable, "-u", os.path.abspath(__file__), "--hijo", "salir", root_app,
                          str(puerto_libre()), datos, informe],
                         env={k: v for k, v in os.environ.items() if not k.startswith("TENCA_LANZADOR")})
    try:
        d = esperar_etapa(informe, ("oculta",), p, ARRANQUE_S + 2 * PASO_S)
        comun(f, d)
        js = d.get("js") or {}
        f.mira(d.get("visible") is True, "la ventana se ve al arrancar")
        f.mira(d.get("titulo_doc") == "Tenca", f"interfaz cargada: título del documento ({d.get('titulo_doc')!r})")
        f.mira(js.get("estado") == "complete" and (js.get("cuerpo") or 0) > 0, f"página completa ({js})")
        f.mira(js.get("errores") == [], f"sin avisos de error en la página ({js.get('errores')})")
        f.mira(d.get("etapa") == "oculta", "ocultarla la quita de la pantalla")
        if d.get("etapa") == "oculta":
            os.kill(p.pid, signal.SIGUSR1)  # lo que hace Tenca.app al reabrirla con doble clic
            d = esperar_etapa(informe, ("saliendo",), p, PASO_S + 10)
            f.mira(d.get("etapa") in ("reabierta", "saliendo"), f"SIGUSR1 la vuelve a enseñar ({d.get('etapa')})")
            f.mira(d.get("politica_reabierta") == 1, "sigue sin Dock con la ventana abierta")
        try:
            rc = p.wait(PASO_S)
        except subprocess.TimeoutExpired:
            rc = None
        log = log_de(datos)
        f.mira(rc == 0, f"«Salir de Tenca» termina el proceso con 0 ({rc})")
        f.mira("apagando (bandeja > Salir)" in log and apagado(log), "apagado limpio en server.log")
    finally:
        matar(p)
        if f:
            print(log_de(datos)[-4000:], flush=True)


def escenario_lanzador(base, root_app, f):
    print("== 2. como Tenca.app, oculta: si muere el lanzador, Tenca se apaga", flush=True)
    datos, informe = os.path.join(base, "datos2"), os.path.join(base, "informe2.json")
    p = subprocess.Popen([sys.executable, "-u", os.path.abspath(__file__), "--lanzador", "lanzador", root_app,
                          str(puerto_libre()), datos, informe, "--oculta"])
    pid = None
    try:
        d = esperar_etapa(informe, ("lista",), p, ARRANQUE_S + PASO_S)
        comun(f, d)
        pid = d.get("pid")
        f.mira(d.get("visible") is False, "con --oculta la ventana no se ve")
        f.mira(d.get("vigia") is True, "vigila al lanzador")
        if pid and d.get("etapa") == "lista":
            p.send_signal(signal.SIGKILL)
            p.wait(10)
            fin = time.monotonic() + PASO_S
            while vivo(pid) and time.monotonic() < fin:
                time.sleep(0.2)
            log = log_de(datos)
            f.mira(not vivo(pid), "sin lanzador, el proceso termina")
            f.mira("ha terminado: apagado limpio" in log and apagado(log), "y lo hace con el apagado limpio")
    finally:
        matar(p)
        if pid and vivo(pid):
            os.kill(pid, signal.SIGKILL)
        if f:
            print(log_de(datos)[-4000:], flush=True)


def escenario_terminar(base, root_app, f):
    print("== 3. macOS pide salir (como al cerrar la sesión o reiniciar): terminate() a este proceso", flush=True)
    datos, informe = os.path.join(base, "datos3"), os.path.join(base, "informe3.json")
    p = subprocess.Popen([sys.executable, "-u", os.path.abspath(__file__), "--hijo", "terminar", root_app,
                          str(puerto_libre()), datos, informe],
                         env={k: v for k, v in os.environ.items() if not k.startswith("TENCA_LANZADOR")})
    try:
        d = esperar_etapa(informe, ("lista",), p, ARRANQUE_S + PASO_S)
        comun(f, d)
        f.mira(d.get("visible") is True, "la ventana se ve")
        if d.get("etapa") == "lista":
            import AppKit  # (solo aqui: el padre no necesita AppKit para los otros escenarios)
            app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(p.pid)
            f.mira(app is not None, "macOS lo ve como una app (NSRunningApplication)")
            f.mira(app is not None and bool(app.terminate()), "terminate(): «salir» enviado")
            try:
                rc = p.wait(15)
            except subprocess.TimeoutExpired:
                rc = None
            log = log_de(datos)
            f.mira(rc == 0, f"sale en <=15 s con 0, sin cancelar el «salir» ({rc})")
            f.mira("macOS pide salir" in log and apagado(log), "y con el apagado limpio en server.log")
    finally:
        matar(p)
        if f:
            print(log_de(datos)[-4000:], flush=True)


def main():
    if os.environ.get("GITHUB_ACTIONS") != "true":
        print("ci_ventana.py abre una ventana y pone un icono en la barra de menús: solo en la CI (GITHUB_ACTIONS)")
        return 2
    base = tempfile.mkdtemp(prefix="tenca-ci-ventana-")
    root_app = os.path.join(base, "Tenca", "_app")
    shutil.copytree(APP, root_app, ignore=shutil.ignore_patterns("__pycache__"))
    total = []
    for escenario in (escenario_salir, escenario_lanzador, escenario_terminar):
        f = Fallos()
        try:
            escenario(base, root_app, f)
        except Exception:
            traceback.print_exc()
            f.append(f"{escenario.__name__}: excepción")
        total += f
    shutil.rmtree(base, ignore_errors=True)
    print("ci_ventana: " + ("todo bien" if not total else f"{len(total)} fallos: {total}"), flush=True)
    return 0 if not total else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--hijo"]:
        a = sys.argv[2:]
        hijo(a[0], a[1], int(a[2]), a[3], a[4], "--oculta" in a[5:])
    elif sys.argv[1:2] == ["--lanzador"]:
        lanzador(sys.argv[2:])
    else:
        sys.exit(main())
