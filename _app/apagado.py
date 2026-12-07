# -*- coding: utf-8 -*-
"""El icono de la bandeja (bandeja.py: abrir, grabar, salir, arrancar con Windows), los avisos de Windows (tell,
ask_yes_no) y el apagado ordenado (shutdown).

Salio tal cual de server.py al partirlo (15/11/2026); server.py lo reexporta. SERVER, WINDOW y DATA_DIR los fija
main() al arrancar: server.py los copia aqui (server.COMPARTIDAS)."""
import json
import logging
import os
import subprocess
import sys
import threading
import time

from api import SERVER, WINDOW, Handler
from bandeja import Bandeja
from common import APP_NAME, WINDOWS, ApiError, log, log_exc
from inicio_windows import inicio_windows_leer, inicio_windows_poner
from instancia import open_ui, remove_token
from rutas import DATA_DIR


def tray_estado():
    """Lo que dice el icono: segundos de la grabacion en curso (o None) y trabajos en cola o en marcha."""
    a = Handler.app
    if a is None:
        return {"grabando": None, "trabajos": 0}
    rec = a.rec
    with a.jobs.lock:
        n = sum(1 for j in a.jobs.list if j.status in ("queued", "running"))
    return {"grabando": time.time() - rec.started if rec and rec.alive() else None, "trabajos": n}


def tray_balloon(titulo, texto):
    w = WINDOW
    return bool(w is not None and w.tray is not None and w.tray.alive and w.tray.balloon(titulo, texto))


def tray_abrir():
    """Clic en el icono (o «Abrir»): la ventana propia, delante."""
    w = WINDOW
    if w is not None and w.request_show() is None:
        open_ui()


def tray_grabar():
    """«Grabar» / «Parar la grabación» del menu: lo mismo que Ctrl+Alt+R (los avisos los da rec_toggle)."""
    if Handler.app is not None:
        try:
            Handler.app.rec_toggle({"source": "bandeja"})
        except ApiError:
            pass  # rec_toggle ya lo ha dicho (toast) y anotado


def tell(titulo, texto, de_tenca=False):
    """Aviso de Windows (MessageBox, delante de todo) desde un hilo cualquiera; fuera de Windows, al log. Para lo que no
    puede quedarse en un globo de la bandeja (con «No molestar» Windows no los ensena). de_tenca: un texto corto (una
    linea), con el aviso de Tenca (recording._aviso_de_tenca, una ventana propia: sale tambien con «No molestar»); si
    no se puede, el MessageBox."""
    log(f"   aviso: {titulo}")
    if not WINDOWS:
        return
    if de_tenca:
        try:
            from recording import _aviso_de_tenca  # aqui: recording ya lo ha cargado server
            if _aviso_de_tenca(titulo, texto):
                return
        except Exception:
            log_exc()
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, texto, titulo, 0x0 | 0x40 | 0x10000 | 0x40000)  # MB_OK, ICONINFORMATION
    except Exception:
        log_exc()


def ask_yes_no(titulo, texto):
    """Pregunta Si/No de Windows (MessageBox delante de todo), desde un hilo cualquiera. En Mac, abierta desde
    Tenca.app, la de osascript (mac_ventana.pregunta). Si no se puede preguntar, si."""
    if not WINDOWS:
        from common import MAC  # (aqui, y no arriba: el resto del modulo no cambia en Mac)
        r = None
        if MAC:
            import mac_ventana
            r = mac_ventana.pregunta(titulo, texto)
        return True if r is None else r
    try:
        import ctypes
        # MB_YESNO | MB_ICONQUESTION | MB_DEFBUTTON2 | MB_SETFOREGROUND | MB_TOPMOST; IDYES = 6
        return ctypes.windll.user32.MessageBoxW(None, texto, titulo, 0x4 | 0x20 | 0x100 | 0x10000 | 0x40000) == 6
    except Exception:
        log_exc()
        return False


def pregunta_de_tenca(titulo, texto, boton, segundos=30):
    """Una pregunta Si/No con el aviso de Tenca (aviso.py --pregunta: la cabecera con el pajaro, el tema de los avisos y
    un boton que dice si; la ✕ o el tiempo dicen no), en vez del MessageBox de Windows, que no parecia de Tenca.
    Espera la respuesta. True o False, o None si no se ha podido ensenar (sin tkinter o
    sin escritorio): entonces, el de Windows. Titulo y texto, de una linea."""
    try:
        from recording import AVISO_ASPECTO, AVISO_OCULTAR, tk_disponible  # aqui: recording ya lo ha cargado server
        if not tk_disponible():
            return None
        app_dir = os.path.dirname(os.path.abspath(__file__))
        r = subprocess.run(
            [sys.executable, os.path.join(app_dir, "aviso.py"), "--pregunta", f"--titulo={titulo}", f"--sub={texto}",
             f"--boton={boton}", "--segundos", str(segundos), f"--aspecto={AVISO_ASPECTO[0]}"]
            + (["--ocultar-captura"] if AVISO_OCULTAR[0] else []), cwd=app_dir, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=segundos + 30,
            creationflags=0x08000000 if WINDOWS else 0)  # CREATE_NO_WINDOW
        res = json.loads(r.stdout.strip().splitlines()[-1]).get("resultado")
    except Exception:  # sin respuesta (timeout, sin python, salida rota): la de Windows
        log_exc()
        return None
    if res in ("si", "cerrar", "tiempo"):
        log(f"   pregunta «{titulo}»: {'sí' if res == 'si' else 'no'} (aviso de {APP_NAME})")
        return res == "si"
    return None


def tray_salir():
    """«Salir» del icono de la bandeja: el mismo apagado que Ajustes > Apagar (App.apagar). Grabando, no (un globo lo
    dice); con trabajos en marcha, la misma pregunta que la pagina antes de apagar."""
    a = Handler.app
    if a is None:
        return
    if a.rec and a.rec.alive():
        log("   salir desde la bandeja: está grabando, no se sale")
        tell(f"{APP_NAME} está grabando", "Párala antes de salir (Ctrl+Alt+R).", de_tenca=True)
        return
    n = tray_estado()["trabajos"]
    if n:
        si = pregunta_de_tenca(f"Hay {n} trabajo{'s' if n != 1 else ''} en marcha",
                               "Se cancelan. Podrás relanzarlos.", "Salir") if WINDOWS else None
        if si is None:  # sin el aviso de Tenca: el Si/No de Windows, con todo el texto
            si = ask_yes_no(f"Salir de {APP_NAME}",
                            f"Hay {n} trabajo{'s' if n != 1 else ''} en marcha (transcripciones o resúmenes): se "
                            "cancelan (lo ya escrito se conserva) y podrás relanzarlos al volver.\n\n"
                            f"¿Salir de {APP_NAME}?")
        if not si:
            log("   salir desde la bandeja: cancelado (trabajos en marcha)")
            return
    try:
        a.apagar({"origen": "bandeja"})
    except ApiError as e:  # ha empezado a grabar entretanto
        tell(APP_NAME, e.msg)


def make_tray(ico_path):
    """El icono de la bandeja (solo Windows, con la ventana propia): bandeja.Bandeja, aun sin poner."""
    if not WINDOWS:
        return None
    return Bandeja(ico_path, {"abrir": tray_abrir, "grabar": tray_grabar, "salir": tray_salir,
                              "inicio": (inicio_windows_leer, inicio_windows_poner)}, tray_estado)


# Apagar termina el proceso en pocos segundos pase lo que pase (lookfeel-e2e: «e.apagar_proceso_muere_5s», que fallaba
# de vez en cuando: el proceso seguia vivo a los 5 s de «apagado»). Cada paso que espera a otro hilo (cerrar la ventana
# de pywebview, parar el servidor HTTP) tiene un tope, y el hilo principal, cuando la ventana se cierra al apagar, no
# sale por su cuenta: la finalizacion de Python (pythonnet, hilos de fondo) podia tardar segundos y dejar a medias el
# hilo que apaga, que es quien llama a os._exit.
SALIDA_TOPE_S = 1.5         # cada paso que espera a otro hilo
SALIDA_PRINCIPAL_S = 8.0    # el hilo principal termina el proceso si shutdown() no lo ha hecho en este tiempo
SALIDA_TOTAL_S = 20.0       # y, pase lo que pase en shutdown() (tambien en shutdown_prepare), en este
_APAGANDO = threading.Event()


def apagando():
    """shutdown() ya esta en marcha (de verdad: va a terminar el proceso)."""
    return _APAGANDO.is_set()


def arranca():
    """main() al empezar: nada esta apagandose (en los tests, main() corre varias veces en el mismo proceso)."""
    _APAGANDO.clear()


def _con_tope(fn, que, tope=None):
    """fn() en un hilo aparte, esperando como mucho `tope` s (sus errores, al log). Si no termina, lo dice en el log
    (`que`) y se sigue. True si termino a tiempo."""
    tope = SALIDA_TOPE_S if tope is None else tope

    def correr():
        try:
            fn()
        except Exception:
            log_exc()
    try:
        t = threading.Thread(target=correr, daemon=True, name="apagado-paso")
        t.start()
        t.join(tope)
    except Exception:  # (ni siquiera un hilo: se sigue, que lo importante es terminar)
        log_exc()
        return False
    if t.is_alive():
        log(f"   apagar: {que} no ha terminado en {tope:.1f} s; se sigue")
        return False
    return True


def esperar_salida(tope=None, exit_fn=os._exit):
    """El hilo principal, al volver de la ventana o del servidor durante un apagado: espera a que shutdown() termine
    el proceso y, si en `tope` s no lo ha hecho, lo termina el (nunca deja que Python empiece a finalizar mientras el
    otro hilo apaga)."""
    time.sleep(SALIDA_PRINCIPAL_S if tope is None else tope)
    exit_fn(0)


def _grabacion_cerrada_primero(a):
    """Cerrar la consola: lo primero, la grabacion en curso (si la hay), con tope (CONSOLA_GRABACION_S, y Recorder.stop
    la mata y cierra el WAV si no para sola). True si no habia o ha quedado cerrada a tiempo."""
    hecho = []

    def parar():
        with a.rec_lock:
            rec = a.rec
            if rec and rec.alive():
                rec.stop(timeout=CONSOLA_GRABACION_S)
                if rec.alive():
                    return
        hecho.append(True)
    _con_tope(parar, "parar la grabación", CONSOLA_GRABACION_S + 1.0)
    return bool(hecho)


def shutdown(reason, exit_fn=os._exit, consola=False):
    """Apagado ordenado (Ajustes > Apagar): medidor/grabadora, trabajos y procesos de Whisper, servidor HTTP, ventana
    y fin del proceso. recorder.py, worker.py y voices.py mueren solos al quedarse sin padre. No llamarlo desde el
    hilo que ejecuta serve_forever (SERVER.shutdown esperaria a si mismo). Cerrar la ventana y parar el servidor
    tienen un tope (SALIDA_TOPE_S cada uno): el proceso termina aunque se queden colgados.
    consola: se ha cerrado la consola (shutdown_consola) y Windows termina el proceso a los ~5 s: primero la grabacion
    y, si ha quedado cerrada, el token (la sesion siguiente dira que termino bien); trabajos, medidor y destinos
    despues, aunque no les de tiempo. Si la grabacion no se cierra a tiempo, el token se queda hasta que lo este."""
    if exit_fn is os._exit:  # (los tests llaman con otro exit_fn: no es un apagado de verdad del proceso)
        _APAGANDO.set()
        ultimo = threading.Timer(SALIDA_TOTAL_S, exit_fn, args=(0,))  # pase lo que pase aqui abajo
        ultimo.daemon = True
        ultimo.start()
    log(f"apagando ({reason})")
    token_pendiente = True
    if consola:
        try:
            cerrada = Handler.app is None or _grabacion_cerrada_primero(Handler.app)
        except Exception:
            log_exc()
            cerrada = False
        if cerrada:
            remove_token(DATA_DIR, Handler.token)
            token_pendiente = False
        else:  # si Windows corta antes de cerrarla, la sesion siguiente dira que termino sin apagar: es verdad
            log("   apagar: la grabación no se ha cerrado a tiempo; el token se borra cuando lo esté")
    try:
        if Handler.app is not None:
            Handler.app.shutdown_prepare()
    except Exception:
        log_exc()
    if token_pendiente:
        remove_token(DATA_DIR, Handler.token)  # os._exit no pasa por atexit
    try:  # el icono de la bandeja, antes de cerrar el log (window.destroy() lo repetiria sin efecto)
        if WINDOW is not None and getattr(WINDOW, "tray", None) is not None:
            WINDOW.tray.close()
    except Exception:
        log_exc()
    if WINDOW is not None:
        _con_tope(WINDOW.destroy, "cerrar la ventana")
    if SERVER is not None:
        _con_tope(SERVER.shutdown, "parar el servidor")
    # «apagado», justo antes de terminar: si el proceso sigue vivo con esta linea en el log, lo lento es la salida misma
    # (os._exit); sin ella, un paso de arriba. El hilo principal ya no sale por su cuenta (esperar_salida), asi que el
    # log se puede cerrar al final
    log("apagado")
    logging.shutdown()
    exit_fn(0)


CTRL_CLOSE_EVENT = 2  # se cierra la ventana de la consola (la X de Tenca.bat): Windows da 5 s y termina el proceso
CONSOLA_GRABACION_S = 2.5  # al cerrar la consola, lo que se espera a que la grabadora pare sola (luego, se mata)
_CONSOLA = [None]  # el manejador puesto (ctypes no debe soltarlo mientras viva el proceso)


def shutdown_consola(reason, exit_fn=os._exit):
    """El apagado al cerrar la consola (cierre_de_consola): shutdown() con la grabacion y el token primero."""
    shutdown(reason, exit_fn, consola=True)


def cierre_de_consola(evento, apagar=None):
    """El manejador de SetConsoleCtrlHandler: al cerrar la consola (Tenca.bat, modo diagnostico), el apagado ordenado
    de Ajustes > Apagar, en vez de que Windows mate el proceso a medias (y la siguiente sesion diga «termino sin
    apagar»). Ctrl+C y los demas, como siempre (False: los atiende Python). Corre en un hilo que crea Windows."""
    if evento != CTRL_CLOSE_EVENT:
        return False
    if apagando():  # ya se estaba apagando (Ajustes, la bandeja): que termine ese, dentro de los 5 s de Windows
        time.sleep(4.5)
        return True
    try:
        log("se cierra la consola: se apaga como desde Ajustes")
        (apagar or shutdown_consola)("consola cerrada")
    except Exception:
        log_exc()
    return True


def poner_cierre_de_consola():
    """En main, con LA app arrancada: solo si este proceso tiene consola (python.exe con Tenca.bat; con pythonw.exe no
    hay). True si queda puesto."""
    if not WINDOWS or _CONSOLA[0] is not None:
        return False
    try:
        import ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        if not k.GetConsoleWindow():
            return False
        manejador = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)(lambda ev: 1 if cierre_de_consola(ev) else 0)
        k.SetConsoleCtrlHandler.argtypes = [ctypes.c_void_p, ctypes.c_int]
        if not k.SetConsoleCtrlHandler(manejador, 1):
            return False
        _CONSOLA[0] = manejador
        log("   con consola: cerrarla apaga la app como Ajustes > Apagar")
        return True
    except Exception:
        log_exc()
        return False


def schedule_shutdown(reason, delay=0.5):
    """Termina el proceso al cabo de `delay` s: tiempo para que la respuesta de /api/apagar llegue a la pagina."""
    t = threading.Timer(delay, shutdown, args=(reason,))
    t.daemon = True
    t.start()
    return t
