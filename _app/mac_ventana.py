# -*- coding: utf-8 -*-
"""macOS: la barra de menus (NSStatusItem) donde Windows pone el icono de la bandeja (bandeja.py), y lo que llega del
lanzador Tenca.app (mac/lanzador): reabrir, salir y su muerte.

  - Una app de barra de menus, como en Windows una de bandeja: politica de activacion Accessory siempre (sin icono en
    el Dock ni menu propio arriba), la ventana se ensena delante al abrirla y cerrarla la oculta (window.py: con barra,
    cerrar = ocultar sin preguntar a la pagina). Menu: Abrir, Grabar o Parar la grabacion, Salir; las mismas acciones
    del servidor que la bandeja (apagado.tray_abrir, tray_grabar, tray_salir), cada una en un hilo aparte: el hilo
    principal (el de AppKit) no espera.
  - El mismo contrato que bandeja.Bandeja para window.py: create(form) en el hilo de la ventana (before_show, que en
    pywebview cocoa es el principal), alive, balloon(), update() y close() desde cualquier hilo. AppKit solo se toca en
    el hilo principal: los demas hilos piden con AppHelper.callAfter.
  - Las senales no van por un manejador de Python: AppKit tiene el hilo principal dentro de [NSApp run] (codigo C) y
    Python solo ejecuta sus manejadores cuando ese hilo vuelve a ejecutar Python, cosa que con la ventana oculta y sin
    tocar nada puede no pasar nunca (lo dice PyObjCTools.MachSignals). El manejador de C de Python escribe el numero
    de la senal en el fd de signal.set_wakeup_fd en el momento, y un hilo propio lo lee y actua: SIGUSR1 (el lanzador
    la manda al reabrir Tenca.app con doble clic) abre la ventana; SIGTERM y SIGHUP (el lanzador las reenvia al salir
    con Cmd+Q del Dock o al cerrar la sesion, y espera 10 s) apagan limpio, como el fin de sesion de Windows.
  - Si muere el lanzador (lo matan, o se cae), el proceso pasa a ser hijo de launchd (os.getppid() deja de ser
    TENCA_LANZADOR_PID): apagado limpio. Un solo hilo que sondea cada VIGIA_S s; nunca un proceso por consulta.
  - Cerrar la sesion, reiniciar o apagar: macOS manda el Apple Event «salir» tambien a este proceso, y pywebview lo
    pasa a events.closing (applicationShouldTerminate:), donde cerrar = ocultar lo cancelaria y macOS diria que Tenca
    impide cerrar la sesion. salir_pedido() lo distingue del boton de la ventana, apaga limpio y deja cerrar.
  - Sin TENCA_LANZADOR (lanzado a mano desde una terminal) todo funciona igual, sin el vigilante del lanzador.
  - Nada de esto se importa fuera de macOS: server.py solo importa este modulo en darwin, y AppKit solo se carga al
    crear la barra (ya lo ha cargado pywebview con su backend cocoa).
  - Sin avisos del sistema por ahora (balloon() devuelve False): en macOS van por UNUserNotificationCenter, que pide
    permiso; el aviso sale por el otro camino de la app.
  - «Salir» con trabajos en marcha pregunta (pregunta(): «display dialog» de osascript, como el MessageBox Si/No de
    Windows en apagado.ask_yes_no), con el icono de Tenca si esta. osascript no habla con otra app: no pide el permiso
    de Automatizacion.
"""
import os
import signal
import socket
import sys
import threading

from bandeja import tooltip
from common import APP_NAME, log, log_exc

MAC = sys.platform == "darwin"
REFRESH_S = 1.0     # el estado del boton (grabando y su tiempo): cada segundo, para que el reloj no salte
VIGIA_S = 2.0       # cada cuanto se mira si el lanzador sigue vivo
ESPERA_S = 5.0      # lo que un hilo espera a que el principal ponga o quite la barra
ACCESSORY = 1       # NSApplicationActivationPolicyAccessory (por si el modulo no trae la constante)
VARIABLE = -1.0     # NSVariableStatusItemLength
IMAGEN_IZQ = 2      # NSImageLeft: con icono y texto (grabando), el icono a la izquierda
LADO = 18.0         # el icono de la barra de menus, en puntos (el alto util de la barra es 22)
SALIR_ESPERA_S = 12.0  # macOS pide salir: lo que el hilo principal espera a que el apagado limpio termine el proceso
AE_SALIR = (0x61657674, 0x71756974)  # 'aevt' 'quit' (kCoreEventClass, kAEQuitApplication)
# una pregunta sin contestar en este tiempo es un «No». 60 s: en la CI de macOS el dialogo de osascript no queda
# delante (Finder sigue siendolo, `activate` no basta: activacion cooperativa); si en un Mac de verdad queda
# detras, «Salir» se queda callado como mucho esto
PREGUNTA_S = 60
_PREGUNTA = threading.Lock()  # una pregunta abierta cada vez
ICONO = os.path.join("~", "Applications", "Tenca.app", "Contents", "Resources", "Tenca.icns")  # mac/instalar.sh
# los textos llegan como argumentos (argv), nunca dentro del script; «No» es el boton por defecto (Intro) y el de
# Escape (cancel button: error -128). Con el icono de Tenca si esta instalado (p), y si no sin icono: en la CI de
# macos-26-intel un segundo dialogo con «caution» tras fallar el del icono se quedo colgado
PREGUNTA_SCRIPT = """on run argv
set {t, x, s, n, p} to items 1 thru 5 of argv
set g to (item 6 of argv) as integer
set b to {n, s}
activate
try
if p is "" then
set r to display dialog x with title t buttons b default button n cancel button n giving up after g
else
set i to (POSIX file p) as alias
set r to display dialog x with title t buttons b default button n cancel button n with icon i giving up after g
end if
on error number -128
return "no"
end try
if gave up of r then return "no"
if button returned of r is s then return "si"
return "no"
end run"""


def pregunta(titulo, texto, si="Sí", no="No", espera=PREGUNTA_S, run=None):
    """Pregunta Si/No desde un hilo cualquiera (no toca AppKit: es otro proceso, osascript). True o False (tambien si
    nadie contesta en `espera` s), o None si no se puede preguntar: sin el lanzador (lanzada a mano, los tests), con
    TENCA_SIN_DIALOGO, o si osascript falla; entonces quien pregunta sigue como sin pregunta."""
    if not os.environ.get("TENCA_LANZADOR") or os.environ.get("TENCA_SIN_DIALOGO"):
        return None
    if not _PREGUNTA.acquire(blocking=False):  # otro clic en «Salir» con la pregunta abierta: no se apila otra
        log(f"   pregunta «{titulo}»: ya hay una abierta")
        return False
    import subprocess
    run = run or subprocess.run
    try:
        icono = os.path.expanduser(ICONO)
        r = run(["/usr/bin/osascript", "-e", PREGUNTA_SCRIPT, str(titulo), str(texto), str(si), str(no),
                 icono if os.path.isfile(icono) else "", str(int(espera))], timeout=espera + 30, capture_output=True,
                text=True)
    except Exception:  # noqa: BLE001 (sin osascript o colgado: como sin pregunta)
        log_exc()
        return None
    finally:
        _PREGUNTA.release()
    res = (r.stdout or "").strip()
    if r.returncode != 0 or res not in ("si", "no"):
        err = (r.stderr or "").strip()[:200]
        log(f"   pregunta «{titulo}»: osascript no la ha podido ensenar ({r.returncode}: {err})")
        return None
    log(f"   pregunta «{titulo}»: {'sí' if res == 'si' else 'no'}")
    return res == "si"


def appkit():
    """AppKit, Foundation y AppHelper de pyobjc, como un espacio de nombres. Solo macOS (los tests ponen un doble)."""
    import AppKit
    import Foundation
    from PyObjCTools import AppHelper
    ns = type("AppKitNS", (), {})()
    ns.AppKit, ns.Foundation, ns.AppHelper = AppKit, Foundation, AppHelper
    return ns


def _principal():
    return threading.current_thread() is threading.main_thread()


def _cte(mod, nombre, defecto):
    return getattr(mod, nombre, defecto)


def icono(ak, lado=LADO):
    """El logo de Tenca (logo.svg: la tenca sobre tres renglones) dibujado como imagen plantilla monocroma: macOS la
    pinta clara u oscura segun la barra, como los iconos del sistema. Dibujado y no leido del .svg: NSImage no lee SVG
    en macOS 13. None si no se puede (entonces el boton lleva el nombre)."""
    try:
        A = ak.AppKit
        s = lado / 64.0  # el viewBox de logo.svg es 64 x 64 (con y hacia abajo: flipped)

        def oval(cx, cy, r):
            return A.NSBezierPath.bezierPathWithOvalInRect_(((s * (cx - r), s * (cy - r)), (s * 2 * r, s * 2 * r)))

        def dibujar(_rect):
            try:
                A.NSColor.blackColor().set()
                cabeza = oval(43, 21, 10)
                cabeza.appendBezierPath_(oval(45.6, 18.8, 2))  # el ojo: un hueco (evenodd), como en el svg
                cabeza.setWindingRule_(_cte(A, "NSWindingRuleEvenOdd", 1))
                cabeza.fill()
                pico = A.NSBezierPath.bezierPath()
                pico.moveToPoint_((s * 51.6, s * 16.6))
                pico.lineToPoint_((s * 62.5, s * 21))
                pico.lineToPoint_((s * 51.6, s * 25.4))
                pico.closePath()
                pico.fill()
                for y, ancho in ((32, 40), (43, 29), (54, 18)):  # los tres renglones
                    A.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                        ((s * 6, s * y), (s * ancho, s * 7)), s * 3.5, s * 3.5).fill()
                return True
            except Exception:
                log_exc()
                return False
        img = A.NSImage.imageWithSize_flipped_drawingHandler_((lado, lado), True, dibujar)
        img.setTemplate_(True)
        return img
    except Exception:
        log_exc()
        return None


_CLASES = {}  # el objetivo de los menus, una clase de Objective-C por NSObject (pyobjc no deja definirla dos veces)


def _clase_objetivo(ak):
    NSObject = ak.Foundation.NSObject
    c = _CLASES.get(id(NSObject))
    if c is None:
        class TencaBarraObjetivo(NSObject):
            """Recibe los clics del menu (en el hilo principal) y se los pasa a su BarraMenus (atributo `barra`)."""
            def abrir_(self, sender):
                self.barra._run("abrir")

            def grabar_(self, sender):
                self.barra._run("grabar")

            def inicio_(self, sender):
                self.barra._run("inicio")

            def salir_(self, sender):
                self.barra._run("salir")

            def menuNeedsUpdate_(self, menu):  # NSMenuDelegate: justo antes de ensenar el menu
                self.barra._al_abrir_menu()
        c = _CLASES[id(NSObject)] = TencaBarraObjetivo
    return c


def titulo_boton(estado, con_icono=True):
    """El texto junto al icono: nada si no graba; «● 12:34» grabando (sin icono, el nombre delante)."""
    s = (estado or {}).get("grabando")
    texto = ""
    if s is not None:
        s = max(0, int(s))
        texto = "● " + (f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}")
    if not con_icono:
        return f"{APP_NAME} {texto}".strip()
    return texto


class BarraMenus:
    """El icono de Tenca en la barra de menus y su menu (ver el docstring del modulo).

    acciones: {"abrir": fn(), "grabar": fn(), "salir": fn(), "inicio": (leer() -> bool | None, poner(bool)) o None};
    estado(): {"grabando": segundos o None, "trabajos": n}. `ak`: el espacio de nombres de appkit() (los tests ponen un
    doble)."""

    def __init__(self, acciones, estado, ak=None, refresco=REFRESH_S):
        self.acciones, self.estado, self._ak, self.refresco = acciones, estado, ak, refresco
        self.item = self.menu = self.objetivo = None
        self.items = {}
        self.alive = False
        self.con_icono = False
        self._puesto = None  # (tooltip, titulo) que lleva ahora el boton
        self._stop = threading.Event()
        self._lock = threading.Lock()

    # --- crear (hilo principal)
    def create(self, form=None):
        """Pone el icono en la barra de menus y pasa la app a Accessory. True si queda puesto; si no, False y al log
        (la app sigue: cerrar la ventana avisa en la pagina y reabrir Tenca.app la vuelve a ensenar). Si ya se ha
        pedido quitarla (close(): se apaga mientras arranca), no la pone."""
        if self._stop.is_set():
            return False
        try:
            self._ak = self._ak or appkit()
            if _principal():
                self._poner()
            else:  # (pywebview cocoa llama a before_show en el principal; por si no)
                hecho = threading.Event()

                def aqui():
                    try:
                        self._poner()
                    except Exception:
                        log_exc()
                        self._quitar()
                    finally:
                        hecho.set()
                self._ak.AppHelper.callAfter(aqui)
                if not hecho.wait(ESPERA_S):
                    log("   barra de menús: el hilo principal no contesta; sin icono")
                    return False
        except Exception as e:
            log(f"   sin icono en la barra de menús ({e.__class__.__name__}): cerrar la ventana la deja en segundo "
                "plano como antes")
            log_exc()
            self._quitar()
            return False
        if not self.alive:
            return False
        log(f"icono en la barra de menús ({'logo' if self.con_icono else 'texto'})")
        threading.Thread(target=self._refresh_loop, daemon=True, name="barra-menus").start()
        return True

    def _poner(self):
        A = self._ak.AppKit
        app = A.NSApplication.sharedApplication()
        # sin icono en el Dock: pywebview la pone Regular al cargarse su backend; aqui, lo antes que se puede (antes de
        # [NSApp run]), se pasa a Accessory
        app.setActivationPolicy_(_cte(A, "NSApplicationActivationPolicyAccessory", ACCESSORY))
        item = self.item = A.NSStatusBar.systemStatusBar().statusItemWithLength_(
            _cte(A, "NSVariableStatusItemLength", VARIABLE))
        boton = item.button()
        img = icono(self._ak)
        if img is not None:
            boton.setImage_(img)
            boton.setImagePosition_(_cte(A, "NSImageLeft", IMAGEN_IZQ))
            self.con_icono = True
        else:
            boton.setTitle_(APP_NAME)
        boton.setToolTip_(APP_NAME)
        menu = self.menu = A.NSMenu.alloc().init()
        menu.setAutoenablesItems_(False)  # Arrancar al iniciar sesion se habilita a mano (_al_abrir_menu)
        obj = self.objetivo = _clase_objetivo(self._ak).alloc().init()
        obj.barra = self

        def item_menu(clave, titulo, sel):
            it = A.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(titulo, sel, "")
            it.setTarget_(obj)
            menu.addItem_(it)
            self.items[clave] = it
        item_menu("abrir", f"Abrir {APP_NAME}", "abrir:")
        item_menu("grabar", "Grabar", "grabar:")
        menu.addItem_(A.NSMenuItem.separatorItem())
        if self.acciones.get("inicio"):
            item_menu("inicio", "Abrir al iniciar sesión", "inicio:")
            menu.addItem_(A.NSMenuItem.separatorItem())
        item_menu("salir", f"Salir de {APP_NAME}", "salir:")
        menu.setDelegate_(obj)
        item.setMenu_(menu)
        with self._lock:
            self.alive = not self._stop.is_set()
        if not self.alive:  # close() llego mientras se ponia
            self._quitar()

    # --- el menu (hilo principal)
    def _al_abrir_menu(self):
        """Justo antes de ensenar el menu: Grabar o Parar la grabacion, y la marca de Abrir al iniciar sesion."""
        try:
            e = self.estado() or {}
            grabando = e.get("grabando") is not None
            self.items["grabar"].setTitle_("Parar la grabación" if grabando else "Grabar")
            # grabando no se sale (tray_salir lo dice con apagado.tell, que fuera de Windows solo va al log): que lo
            # diga el propio menu
            self.items["salir"].setTitle_(f"Salir de {APP_NAME} (para antes la grabación)" if grabando
                                          else f"Salir de {APP_NAME}")
            self.items["salir"].setEnabled_(not grabando)
            inicio = self.acciones.get("inicio")
            if inicio and "inicio" in self.items:
                v = inicio[0]()
                self.items["inicio"].setState_(1 if v else 0)
                self.items["inicio"].setEnabled_(v is not None)
        except Exception:
            log_exc()

    def _run(self, nombre):
        threading.Thread(target=self._act, args=(nombre,), daemon=True, name=f"barra-{nombre}").start()

    def _act(self, nombre):
        try:
            if nombre == "inicio":
                leer, poner = self.acciones["inicio"]
                poner(not leer())
            else:
                self.acciones[nombre]()
        except Exception:
            log_exc()

    # --- desde cualquier hilo
    def _en_principal(self, fn):
        """fn() en el hilo principal sin esperarlo. fn no puede lanzar (se anota). False si ya no hay barra."""
        def seguro():
            try:
                if self.item is not None:
                    fn()
            except Exception:
                log_exc()
        with self._lock:
            if not self.alive:
                return False
        try:
            self._ak.AppHelper.callAfter(seguro)
            return True
        except Exception:
            log_exc()
            return False

    def update(self):
        """El boton segun el estado: el tooltip de siempre y, grabando, el tiempo junto al icono. Solo si cambia."""
        try:
            e = self.estado() or {}
            nuevo = (tooltip(e), titulo_boton(e, self.con_icono))
        except Exception:
            log_exc()
            return
        if nuevo == self._puesto:
            return

        def poner():
            boton = self.item.button()
            boton.setToolTip_(nuevo[0])
            boton.setTitle_(nuevo[1])
        if self._en_principal(poner):
            self._puesto = nuevo

    def _refresh_loop(self):
        while not self._stop.wait(self.refresco):
            self.update()

    def balloon(self, titulo, texto, segundos=8):
        """Sin avisos del sistema en macOS por ahora (piden permiso): False, el aviso va por otro lado."""
        return False

    def close(self, wait=ESPERA_S):
        """Quita el icono de la barra (en el hilo principal: directo desde el, si no por callAfter, esperando hasta
        `wait` s; tras [NSApp stop] nadie lo atenderia, y el icono se va igual con el proceso). Antes de create(), hace
        que create() ya no lo ponga."""
        self._stop.set()
        with self._lock:
            if not self.alive:
                return
            self.alive = False
        if _principal():
            self._quitar()
        else:
            hecho = threading.Event()

            def aqui():
                try:
                    self._quitar()
                finally:
                    hecho.set()
            try:
                self._ak.AppHelper.callAfter(aqui)
                if not hecho.wait(wait):
                    log("   barra de menús: el hilo principal no contesta; el icono se va con el proceso")
            except Exception:
                log_exc()
        log("icono de la barra de menús retirado")

    def _quitar(self):
        item = self.item
        self.item = self.menu = None
        if item is None:
            return
        try:
            self._ak.AppKit.NSStatusBar.systemStatusBar().removeStatusItem_(item)
        except Exception:
            log_exc()


def al_frente(w, ak=None):
    """La ventana de pywebview `w` delante y con el foco, aunque otra app lo tenga: una app Accessory no se activa
    sola al ensenar una ventana, y desde macOS 14 activarse es una peticion que el sistema puede no atender
    (orderFrontRegardless la pone delante igual). Desde cualquier hilo; False si no se ha podido pedir."""
    try:
        ak = ak or appkit()
    except ImportError:  # (sin pyobjc: los dobles de los tests de window.py)
        return False
    try:
        def aqui():
            try:
                nsw = getattr(w, "native", None)
                if nsw is not None:
                    if nsw.isMiniaturized():
                        nsw.deminiaturize_(None)
                    nsw.makeKeyAndOrderFront_(None)
                    nsw.orderFrontRegardless()
                ak.AppKit.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
            except Exception:
                log_exc()
        if _principal():
            aqui()
        else:
            ak.AppHelper.callAfter(aqui)
        return True
    except Exception:
        log_exc()
        return False


def _nada(signum, frame):
    """El manejador de Python de las senales que atiende Senales: no hace nada (lo hace su hilo); existe para que
    Python ponga su manejador de C, que es el que escribe en el fd de set_wakeup_fd."""


class Senales:
    """Senales atendidas por un hilo propio (ver el docstring del modulo). acciones: {signum: fn()}; cada fn corre en
    su propio hilo, asi una lenta (apagar) no retiene la siguiente senal. instalar() solo en el hilo principal."""

    def __init__(self, acciones):
        self.acciones = dict(acciones)
        self._previos = {}
        self._fd_previo = None
        self._r = self._w = None
        self.hilo = None

    def instalar(self):
        if not _principal():
            log("   señales: no se instalan fuera del hilo principal")
            return False
        try:
            self._r, self._w = socket.socketpair()
            self._w.setblocking(False)  # set_wakeup_fd lo exige: el manejador de C nunca espera
            for s in self.acciones:
                self._previos[s] = signal.signal(s, _nada)
                signal.siginterrupt(s, False)  # SA_RESTART: que no corte las llamadas al sistema de AppKit
            self._fd_previo = signal.set_wakeup_fd(self._w.fileno(), warn_on_full_buffer=False)
            if self._fd_previo != -1:
                log(f"   señales: ya había un wakeup fd ({self._fd_previo}); se sustituye")
        except Exception:
            log_exc()
            self.desinstalar()
            return False
        self.hilo = threading.Thread(target=self._bucle, daemon=True, name="senales")
        self.hilo.start()
        return True

    def _bucle(self):
        r = self._r
        while r is not None:
            try:
                datos = r.recv(64)
            except OSError:
                return
            if not datos:  # desinstalar() ha cerrado el par
                return
            for b in datos:
                fn = self.acciones.get(b)
                if fn is not None:
                    threading.Thread(target=self._act, args=(b, fn), daemon=True, name=f"senal-{b}").start()

    @staticmethod
    def _act(signum, fn):
        try:
            fn()
        except Exception:
            log_exc()

    def desinstalar(self):
        """Lo deja como estaba (los tests; la app no lo necesita: se va con el proceso)."""
        if _principal():
            try:
                if self._fd_previo is not None:
                    signal.set_wakeup_fd(self._fd_previo)
                for s, h in self._previos.items():
                    signal.signal(s, h if h is not None else signal.SIG_DFL)
            except Exception:
                log_exc()
        self._previos, self._fd_previo = {}, None
        for sk in (self._w, self._r):
            try:
                if sk is not None:
                    sk.close()
            except OSError:
                pass
        self._r = self._w = None


def vigilar_lanzador(apagar, env=None, getppid=os.getppid, intervalo=VIGIA_S, parar=None):
    """Si este proceso es hijo de Tenca.app (TENCA_LANZADOR y TENCA_LANZADOR_PID en el entorno, y su padre es ese pid),
    un hilo que mira cada `intervalo` s si el padre sigue siendolo y, si no (el lanzador ha muerto y launchd lo ha
    adoptado), llama a apagar(motivo) una vez. Devuelve el hilo, o None sin lanzador (desde una terminal)."""
    env = os.environ if env is None else env
    if not env.get("TENCA_LANZADOR"):
        return None
    try:
        pid = int(env.get("TENCA_LANZADOR_PID") or "")
    except ValueError:
        log("   lanzador: TENCA_LANZADOR_PID no es un número; sin vigilante")
        return None
    ppid = getppid()
    if ppid != pid:  # el entorno viene de otro sitio (p. ej. heredado en una terminal): no es nuestro padre
        log(f"   lanzador: el padre es {ppid}, no {pid}; sin vigilante")
        return None
    parar = parar or threading.Event()

    def bucle():
        while not parar.wait(intervalo):
            if getppid() != pid:
                log(f"el lanzador de {APP_NAME} (pid {pid}) ha terminado: apagado limpio")
                apagar(f"el lanzador de {APP_NAME} ha terminado")
                return
    t = threading.Thread(target=bucle, daemon=True, name="vigia-lanzador")
    t.start()
    log(f"lanzador {env.get('TENCA_LANZADOR')} (pid {pid}): se apaga si se cierra")
    return t


def pide_salir_macos(ak=None):
    """¿Esta el hilo principal atendiendo un Apple Event «salir» (aevt/quit)? Lo manda loginwindow al cerrar la sesion,
    reiniciar o apagar (y NSRunningApplication.terminate o «quit» de AppleScript). El boton de cerrar de la ventana y
    Cmd+Q no llegan como Apple Event: currentAppleEvent() es nil."""
    try:
        ak = ak or appkit()
        ev = ak.Foundation.NSAppleEventManager.sharedAppleEventManager().currentAppleEvent()
        return ev is not None and (int(ev.eventClass()), int(ev.eventID())) == AE_SALIR
    except Exception:
        log_exc()
        return False


def salir_pedido(cerrar_barra=None, ak=None, espera=None, parar=None):
    """window._on_closing en Mac (hilo principal, tambien desde applicationShouldTerminate: de pywebview). Si quien
    cierra es macOS (pide_salir_macos), apaga limpio y devuelve True: hay que dejar cerrar. Cancelarlo (cerrar =
    ocultar, lo del boton de la ventana) es contestar NO al «salir»: macOS cancela el cierre de sesion o el reinicio y
    dice que Tenca lo ha impedido. El apagado es el de preparar (una sola vez, aunque el lanzador mande tambien SIGTERM)
    y termina el proceso el mismo (os._exit): mientras, este hilo espera como mucho `espera` s y, si sigue vivo, deja
    cerrar a AppKit (que termina el proceso). Contestar YES antes cortaria el apagado a medias (AppKit sale con exit()).
    La barra se quita antes, aqui: el apagado la quitaria desde otro hilo esperando a este. False si no es macOS."""
    if not pide_salir_macos(ak):
        return False
    log(f"macOS pide salir de {APP_NAME} (cerrar la sesión, reiniciar o apagar): apagado limpio")
    if cerrar_barra is not None:
        try:
            cerrar_barra()
        except Exception:
            log_exc()
    if _APAGAR:
        threading.Thread(target=_APAGAR[0], args=(f"macOS pide salir de {APP_NAME}",), daemon=True,
                         name="salir-macos").start()
        (parar or threading.Event()).wait(SALIR_ESPERA_S if espera is None else espera)
    return True


_SENALES = []  # las de la app (preparar); los tests las desinstalan
_APAGAR = []   # [apagar una sola vez] de preparar, para salir_pedido


def preparar(acciones, estado, apagar, ventana=True, apagando=None, env=None, ak=None):
    """server.main, en el hilo principal y solo en macOS, antes de crear la ventana: SIGUSR1 abre (acciones["abrir"]),
    SIGTERM y SIGHUP apagan limpio, y el vigilante del lanzador. Devuelve la BarraMenus (aun sin poner: la pone
    window.py en before_show) o None sin ventana propia (--no-browser)."""
    una = threading.Lock()

    def apagar_una_vez(motivo):
        if not una.acquire(blocking=False) or (apagando is not None and apagando()):
            return  # ya se esta apagando (Salir, Ajustes > Apagar o la otra senal)
        apagar(motivo)

    abrir = acciones.get("abrir")
    s = Senales({signal.SIGUSR1: (lambda: abrir()) if abrir else (lambda: None),
                 signal.SIGTERM: lambda: apagar_una_vez(f"macOS pide cerrar {APP_NAME} (SIGTERM)"),
                 signal.SIGHUP: lambda: apagar_una_vez(f"se cierra la sesión o la terminal de {APP_NAME} (SIGHUP)")})
    if s.instalar():
        _SENALES.append(s)
    _APAGAR[:] = [apagar_una_vez]
    vigilar_lanzador(apagar_una_vez, env=env)
    return BarraMenus(acciones, estado, ak=ak) if ventana else None
