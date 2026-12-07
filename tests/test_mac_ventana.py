# -*- coding: utf-8 -*-
"""La ventana y la barra de menus en macOS (_app/mac_ventana.py) sin AppKit de verdad: AppKit, Foundation y AppHelper
son dobles, asi que corre igual en Linux, Windows y Mac (sin pyobjc y sin poner nada en la barra de menus). Las
senales son de verdad (SIGUSR1, SIGTERM y SIGHUP a este mismo proceso; fuera de Windows). La ventana real, el icono
real y SIGUSR1 desde fuera los prueba mac/ci_ventana.py en la CI de macOS."""
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(HERE), "_app")
if APP not in sys.path:
    sys.path.insert(0, APP)

import mac_ventana as mv  # noqa: E402
import window  # noqa: E402

TOPE = 5.0  # ningun hilo ni espera de estos tests pasa de aqui
SENALES = sys.platform != "win32"  # SIGUSR1 y SIGHUP no existen en Windows


def esperar(cond, tope=TOPE):
    fin = time.monotonic() + tope
    while time.monotonic() < fin:
        if cond():
            return True
        time.sleep(0.005)
    return cond()


# ----------------------------------------------------------------------------- dobles de AppKit
class Boton:
    def __init__(self):
        self.image = self.position = None
        self._title, self.tooltip = "", None

    def setImage_(self, img):
        self.image = img

    def setImagePosition_(self, p):
        self.position = p

    def setTitle_(self, t):
        self._title = t

    def title(self):
        return self._title

    def setToolTip_(self, t):
        self.tooltip = t


class StatusItem:
    def __init__(self, largo):
        self.largo, self._button, self.menu = largo, Boton(), None

    def button(self):
        return self._button

    def setMenu_(self, m):
        self.menu = m


class MenuItem:
    @classmethod
    def alloc(cls):
        return cls()

    @classmethod
    def separatorItem(cls):
        it = cls()
        it._title = "-"
        return it

    def initWithTitle_action_keyEquivalent_(self, titulo, sel, tecla):
        self._title, self.sel, self.tecla = titulo, sel, tecla
        self.target, self.state, self.enabled = None, 0, True
        return self

    def setTarget_(self, t):
        self.target = t

    def setTitle_(self, t):
        self._title = t

    def title(self):
        return self._title

    def setState_(self, s):
        self.state = s

    def setEnabled_(self, e):
        self.enabled = e


class Menu:
    @classmethod
    def alloc(cls):
        return cls()

    def init(self):
        self.items, self.delegate, self.auto = [], None, True
        return self

    def setAutoenablesItems_(self, v):
        self.auto = v

    def addItem_(self, it):
        self.items.append(it)

    def setDelegate_(self, d):
        self.delegate = d


class NSObject:
    @classmethod
    def alloc(cls):
        return cls()

    def init(self):
        return self


class Ventana:
    """La NSWindow de pywebview (w.native)."""
    def __init__(self, minimizada=False):
        self.calls, self.minimizada = [], minimizada

    def isMiniaturized(self):
        return self.minimizada

    def deminiaturize_(self, s):
        self.calls.append("deminiaturize")

    def makeKeyAndOrderFront_(self, s):
        self.calls.append("makeKeyAndOrderFront")

    def orderFrontRegardless(self):
        self.calls.append("orderFrontRegardless")


class Imagen:
    def __init__(self):
        self.template = None

    def setTemplate_(self, v):
        self.template = v


def doble_appkit(falla=None, con_imagen=False):
    """Un espacio de nombres como el de mac_ventana.appkit(). callAfter encola: pump() hace de hilo principal."""
    cola, registro = [], []

    class App:
        policy, activado = None, []

        def setActivationPolicy_(self, p):
            registro.append(("policy", p))
            App.policy = p

        def activateIgnoringOtherApps_(self, v):
            registro.append(("activate", v))

    app = App()

    class NSApplication:
        @staticmethod
        def sharedApplication():
            return app

    class Barra:
        items, quitados = [], []

        def statusItemWithLength_(self, largo):
            if falla:
                raise falla
            registro.append(("statusItem", largo))
            it = StatusItem(largo)
            Barra.items.append(it)
            return it

        def removeStatusItem_(self, it):
            Barra.quitados.append(it)

    barra = Barra()

    class NSStatusBar:
        @staticmethod
        def systemStatusBar():
            return barra

    A = types.SimpleNamespace(NSApplication=NSApplication, NSStatusBar=NSStatusBar, NSMenu=Menu, NSMenuItem=MenuItem,
                              NSApplicationActivationPolicyAccessory=1, NSVariableStatusItemLength=-1.0, NSImageLeft=2)
    if con_imagen:
        A.NSImage = types.SimpleNamespace(imageWithSize_flipped_drawingHandler_=lambda tam, flip, fn: Imagen())

    def call_after(fn, *a, **k):
        cola.append((fn, a, k))

    def pump():
        while cola:
            fn, a, k = cola.pop(0)
            fn(*a, **k)

    ak = types.SimpleNamespace(AppKit=A, Foundation=types.SimpleNamespace(NSObject=NSObject),
                               AppHelper=types.SimpleNamespace(callAfter=call_after))
    ak.cola, ak.pump, ak.app, ak.barra, ak.registro = cola, pump, app, barra, registro
    return ak


class Silencio(unittest.TestCase):
    def setUp(self):
        for n in ("log", "log_exc"):
            p = mock.patch.object(mv, n)
            p.start()
            self.addCleanup(p.stop)


# ----------------------------------------------------------------------------- la barra
class BarraMenusTests(Silencio):
    def make(self, acciones=None, estado=None, **kw):
        self.ak = doble_appkit(**kw)
        self.hechos = []
        acc = acciones or {k: (lambda k=k: self.hechos.append(k)) for k in ("abrir", "grabar", "salir")}
        self.estado = {"grabando": None, "trabajos": 0}
        b = mv.BarraMenus(acc, estado or (lambda: dict(self.estado)), ak=self.ak, refresco=3600)
        self.addCleanup(b._stop.set)
        return b

    def titulos(self, b):
        return [it.title() for it in b.menu.items]

    def test_se_pone_en_la_barra_sin_dock_y_con_el_menu_de_la_bandeja(self):
        b = self.make()
        self.assertTrue(b.create(object()))
        self.assertTrue(b.alive)
        # Accessory (sin Dock) antes de poner el icono
        self.assertEqual(self.ak.registro[:2], [("policy", 1), ("statusItem", -1.0)])
        self.assertEqual(self.titulos(b), ["Abrir Tenca", "Grabar", "-", "Salir de Tenca"])
        self.assertIs(b.menu.delegate, b.objetivo)
        self.assertFalse(b.menu.auto)
        self.assertEqual(b.item.button().title(), "Tenca")  # sin icono (el doble no dibuja): el nombre
        self.assertEqual(b.item.button().tooltip, "Tenca")
        self.assertTrue(all(it.target is b.objetivo for it in b.menu.items if it.title() != "-"))

    def test_con_icono_plantilla_y_sin_texto(self):
        b = self.make(con_imagen=True)
        self.assertTrue(b.create())
        boton = b.item.button()
        self.assertIsInstance(boton.image, Imagen)
        self.assertTrue(boton.image.template)  # monocromo: macOS lo pinta claro u oscuro
        self.assertEqual(boton.position, 2)
        self.assertEqual(boton.title(), "")
        self.assertTrue(b.con_icono)

    def test_las_acciones_del_menu_llaman_a_las_del_servidor_en_otro_hilo(self):
        hilos = []
        acc = {k: (lambda k=k: (self.hechos.append(k), hilos.append(threading.current_thread())))
               for k in ("abrir", "grabar", "salir")}
        b = self.make(acc)
        b.create()
        b.objetivo.abrir_(None)
        b.objetivo.grabar_(None)
        b.objetivo.salir_(None)
        self.assertTrue(esperar(lambda: sorted(self.hechos) == ["abrir", "grabar", "salir"]))
        self.assertNotIn(threading.main_thread(), hilos)  # el hilo de AppKit no espera a ninguna

    def test_el_menu_dice_parar_si_graba(self):
        b = self.make()
        b.create()
        self.estado["grabando"] = 12
        b.objetivo.menuNeedsUpdate_(b.menu)
        self.assertEqual(b.items["grabar"].title(), "Parar la grabación")
        self.assertFalse(b.items["salir"].enabled)  # grabando no se sale: lo dice el menu
        self.assertIn("para antes la grabación", b.items["salir"].title())
        self.estado["grabando"] = None
        b.objetivo.menuNeedsUpdate_(b.menu)
        self.assertEqual(b.items["grabar"].title(), "Grabar")
        self.assertEqual((b.items["salir"].title(), b.items["salir"].enabled), ("Salir de Tenca", True))

    def test_abrir_al_iniciar_sesion_si_se_da(self):
        puesto = []
        acc = {"abrir": int, "grabar": int, "salir": int, "inicio": (lambda: False, puesto.append)}
        b = self.make(acc)
        b.create()
        self.assertIn("Abrir al iniciar sesión", self.titulos(b))
        b.objetivo.menuNeedsUpdate_(b.menu)
        self.assertEqual((b.items["inicio"].state, b.items["inicio"].enabled), (0, True))
        b.objetivo.inicio_(None)
        self.assertTrue(esperar(lambda: puesto == [True]))

    def test_el_estado_grabando_sale_junto_al_icono_por_el_hilo_principal(self):
        b = self.make()
        b.create()
        self.estado["grabando"] = 75
        b.update()
        self.assertEqual(b.item.button().title(), "Tenca")  # aun no: va por callAfter
        self.ak.pump()
        self.assertEqual(b.item.button().title(), "Tenca ● 1:15")
        self.assertEqual(b.item.button().tooltip, "Tenca · grabando 1:15")
        b.update()
        self.assertEqual(self.ak.cola, [])  # sin cambios, nada que pedir
        self.estado["grabando"] = None
        b.update()
        self.ak.pump()
        self.assertEqual(b.item.button().title(), "Tenca")

    def test_titulo_boton(self):
        self.assertEqual(mv.titulo_boton({"grabando": None}), "")
        self.assertEqual(mv.titulo_boton({"grabando": 3725.4}), "● 1:02:05")
        self.assertEqual(mv.titulo_boton({"grabando": 5}, con_icono=False), "Tenca ● 0:05")
        self.assertEqual(mv.titulo_boton({}, con_icono=False), "Tenca")

    def test_sin_avisos_del_sistema(self):
        b = self.make()
        b.create()
        self.assertFalse(b.balloon("Tenca sigue aquí", "texto"))

    def test_cerrar_desde_el_hilo_principal_quita_el_icono(self):
        b = self.make()
        b.create()
        item = b.item
        b.close()
        self.assertFalse(b.alive)
        self.assertEqual(self.ak.barra.quitados, [item])
        b.close()  # dos veces: nada
        self.assertEqual(self.ak.barra.quitados, [item])

    def test_cerrar_desde_otro_hilo_lo_pide_al_principal(self):
        b = self.make()
        b.create()
        item = b.item
        t = threading.Thread(target=b.close, kwargs={"wait": TOPE})
        t.start()
        self.assertTrue(esperar(lambda: self.ak.cola))
        self.assertEqual(self.ak.barra.quitados, [])
        self.ak.pump()  # el hilo principal lo atiende
        t.join(TOPE)
        self.assertFalse(t.is_alive())
        self.assertEqual(self.ak.barra.quitados, [item])

    def test_apagando_antes_de_crear_no_se_pone(self):
        b = self.make()
        b.close()
        self.assertFalse(b.create())
        self.assertEqual(self.ak.barra.items, [])

    def test_si_falla_no_hay_icono_y_la_app_sigue(self):
        b = self.make(falla=RuntimeError("sin barra"))
        self.assertFalse(b.create())
        self.assertFalse(b.alive)


# ----------------------------------------------------------------------------- con la ventana (window.py)
class Pywebview:
    """El Window de pywebview en cocoa: native es la NSWindow (sin FormClosing de WinForms)."""
    def __init__(self):
        self.native, self.calls = Ventana(), []
        self.events = types.SimpleNamespace()

    def evaluate_js(self, js):
        self.calls.append("js")
        return "no"

    def hide(self):
        self.calls.append("hide")

    def show(self):
        self.calls.append("show")


class AE:
    """Un NSAppleEventDescriptor: clase e id del Apple Event que se esta atendiendo."""
    def __init__(self, clase, ident):
        self.clase, self.ident = clase, ident

    def eventClass(self):
        return self.clase

    def eventID(self):
        return self.ident


def ak_con_evento(ev):
    mgr = types.SimpleNamespace(currentAppleEvent=lambda: ev)
    return types.SimpleNamespace(Foundation=types.SimpleNamespace(
        NSAppleEventManager=types.SimpleNamespace(sharedAppleEventManager=lambda: mgr)))


class SalirMacosTests(Silencio):
    """Cerrar la sesion o reiniciar: macOS manda «salir» (aevt/quit) y pywebview lo pasa a events.closing."""

    def test_solo_el_apple_event_salir(self):
        self.assertTrue(mv.pide_salir_macos(ak_con_evento(AE(*mv.AE_SALIR))))
        self.assertFalse(mv.pide_salir_macos(ak_con_evento(None)))  # el boton de la ventana o Cmd+Q
        self.assertFalse(mv.pide_salir_macos(ak_con_evento(AE(0x61657674, 0x6f646f63))))  # aevt/odoc: abrir
        self.assertFalse(mv.pide_salir_macos(types.SimpleNamespace()))  # si falla la consulta: como siempre

    def test_macos_pide_salir_apaga_limpio_y_deja_cerrar(self):
        apagados, barra = [], []
        parar = threading.Event()
        parar.set()
        with mock.patch.object(mv, "_APAGAR", [apagados.append]):
            self.assertTrue(mv.salir_pedido(lambda: barra.append(1), ak=ak_con_evento(AE(*mv.AE_SALIR)),
                                            parar=parar))
        self.assertTrue(esperar(lambda: len(apagados) == 1))
        self.assertIn("macOS pide salir", apagados[0])
        self.assertEqual(barra, [1])  # la barra se quita antes, en el hilo principal

    def test_espera_al_apagado_con_tope_y_luego_deja_cerrar(self):
        """Espera al apagado como mucho `espera` s (SALIR_ESPERA_S si no se dice) y luego deja cerrar. Se mira con
        que tope espera, no cuanto tarda: en Windows el reloj va a saltos de ~15 ms y una espera de 0,2 s medida con
        time.monotonic dio 0,187 (CI de Windows 3.11, 07/12/2026)."""
        for espera, tope in ((0.2, 0.2), (None, mv.SALIR_ESPERA_S)):
            esperas = []
            parar = mock.Mock(wait=esperas.append)
            with mock.patch.object(mv, "_APAGAR", [lambda motivo: None]):
                self.assertTrue(mv.salir_pedido(None, ak=ak_con_evento(AE(*mv.AE_SALIR)), espera=espera,
                                                parar=parar))
            self.assertEqual(esperas, [tope])

    def test_el_boton_de_la_ventana_no_apaga(self):
        apagados, barra = [], []
        with mock.patch.object(mv, "_APAGAR", [apagados.append]):
            self.assertFalse(mv.salir_pedido(lambda: barra.append(1), ak=ak_con_evento(None)))
        self.assertEqual((apagados, barra), ([], []))


class VentanaMacTests(Silencio):
    def make(self, tray):
        self.data = tempfile.mkdtemp(prefix="tenca-mac-ventana-")
        w = window.Window("http://127.0.0.1:8765/", self.data, os.path.join(APP, "static", "tenca.ico"),
                          webview=object(), tray=tray)
        w.w, w.alive = Pywebview(), True
        return w

    def test_la_barra_se_pone_en_before_show_y_cerrar_oculta(self):
        ak = doble_appkit()
        barra = mv.BarraMenus({"abrir": int, "grabar": int, "salir": int}, dict, ak=ak, refresco=3600)
        self.addCleanup(barra._stop.set)
        w = self.make(barra)
        with mock.patch.object(window, "MAC", True), mock.patch.object(window, "log"):
            self.assertFalse(w._hook_native())  # (no hay manejadores de WinForms)
            self.assertTrue(w.has_tray)
            self.assertEqual(len(ak.barra.items), 1)
            w._hook_native()  # otra vez (desde shown): no pone otro icono
            self.assertEqual(len(ak.barra.items), 1)
            w._ask_page_then_hide()
        self.assertEqual(w.w.calls, ["hide"])  # oculta sin preguntar a la pagina
        self.assertFalse(os.path.exists(os.path.join(self.data, "bandeja.json")))  # sin globo: no se da por avisado

    def test_ensenarla_la_trae_al_frente(self):
        ak = doble_appkit()
        w = self.make(None)
        w.w.native = Ventana(minimizada=True)
        w.shown_once = True
        with mock.patch.object(window, "MAC", True), mock.patch.object(mv, "appkit", return_value=ak):
            self.assertTrue(w.show())
        self.assertEqual(w.w.calls, ["show"])
        self.assertEqual(w.w.native.calls, ["deminiaturize", "makeKeyAndOrderFront", "orderFrontRegardless"])
        self.assertIn(("activate", True), ak.registro)

    def test_desde_otro_hilo_al_frente_va_por_el_principal(self):
        ak = doble_appkit()
        nsw = Ventana()
        t = threading.Thread(target=mv.al_frente, args=(types.SimpleNamespace(native=nsw), ak))
        t.start()
        t.join(TOPE)
        self.assertEqual(nsw.calls, [])
        ak.pump()
        self.assertEqual(nsw.calls, ["makeKeyAndOrderFront", "orderFrontRegardless"])

    def test_si_lo_pide_macos_la_ventana_deja_cerrar(self):
        # applicationShouldTerminate: -> events.closing: con «salir» de macOS no se cancela (ni se oculta)
        apagados, tray = [], mock.Mock()
        w = self.make(tray)
        with mock.patch.object(window, "MAC", True), mock.patch.object(mv, "SALIR_ESPERA_S", 0.0), \
                mock.patch.object(mv, "_APAGAR", [apagados.append]), \
                mock.patch.object(mv, "appkit", return_value=ak_con_evento(AE(*mv.AE_SALIR))):
            self.assertIs(w._on_closing(), True)
        self.assertTrue(esperar(lambda: len(apagados) == 1))
        tray.close.assert_called_once_with()
        self.assertEqual(w.w.calls, [])
        with mock.patch.object(window, "MAC", True), mock.patch.object(mv, "_APAGAR", [apagados.append]), \
                mock.patch.object(mv, "appkit", return_value=ak_con_evento(None)):
            self.assertIs(w._on_closing(), False)  # el boton de la ventana: cerrar = ocultar, como siempre
        self.assertEqual(len(apagados), 1)

    def test_fuera_de_mac_la_ventana_no_toca_la_barra(self):
        tray = mock.Mock()
        w = self.make(tray)
        with mock.patch.object(window, "MAC", False):
            self.assertFalse(w._hook_native())  # sin Form de WinForms: como siempre
            w._to_front()
        tray.create.assert_not_called()


# ----------------------------------------------------------------------------- senales y lanzador
@unittest.skipUnless(SENALES, "SIGUSR1 y SIGHUP no existen en Windows")
class SenalesTests(Silencio):
    def setUp(self):
        super().setUp()
        if threading.current_thread() is not threading.main_thread():
            self.skipTest("las señales se instalan en el hilo principal")

    def test_sigusr1_la_atiende_un_hilo_propio(self):
        llegada, hilos = threading.Event(), []
        s = mv.Senales({signal.SIGUSR1: lambda: (hilos.append(threading.current_thread()), llegada.set())})
        self.assertTrue(s.instalar())
        self.addCleanup(s.desinstalar)
        self.assertIs(signal.getsignal(signal.SIGUSR1), mv._nada)
        os.kill(os.getpid(), signal.SIGUSR1)
        self.assertTrue(llegada.wait(TOPE))
        self.assertNotEqual(hilos[0], threading.main_thread())

    def test_desinstalar_lo_deja_como_estaba(self):
        antes_h, antes_fd = signal.getsignal(signal.SIGUSR1), signal.set_wakeup_fd(-1)
        signal.set_wakeup_fd(antes_fd)
        s = mv.Senales({signal.SIGUSR1: int})
        s.instalar()
        s.desinstalar()
        self.assertEqual(signal.getsignal(signal.SIGUSR1), antes_h)
        self.assertEqual(signal.set_wakeup_fd(antes_fd), antes_fd)
        self.assertFalse(s.hilo.join(TOPE) or s.hilo.is_alive())

    def test_preparar_reabrir_y_apagar_una_vez(self):
        abiertas, apagados = [], []
        ak = doble_appkit()
        # en la suite entera de macOS, otros tests arrancan server.main (que en darwin prepara la barra): se empieza
        # sin las senales que hayan dejado
        for s in mv._SENALES:
            s.desinstalar()
        mv._SENALES.clear()
        mv._APAGAR.clear()
        try:
            barra = mv.preparar({"abrir": lambda: abiertas.append(1), "grabar": int, "salir": int}, dict,
                                apagados.append, env={}, ak=ak)
            self.assertIsInstance(barra, mv.BarraMenus)
            self.assertEqual(len(mv._SENALES), 1)
            self.assertIs(signal.getsignal(signal.SIGTERM), mv._nada)  # si no, el SIGTERM de abajo mataria los tests
            self.assertIs(signal.getsignal(signal.SIGHUP), mv._nada)
            os.kill(os.getpid(), signal.SIGUSR1)
            self.assertTrue(esperar(lambda: abiertas == [1]))
            os.kill(os.getpid(), signal.SIGTERM)
            self.assertTrue(esperar(lambda: len(apagados) == 1))
            self.assertIn("SIGTERM", apagados[0])
            os.kill(os.getpid(), signal.SIGHUP)  # ya se esta apagando: no otra vez
            self.assertTrue(mv.salir_pedido(None, ak=ak_con_evento(AE(*mv.AE_SALIR)), espera=0.2))  # ni «salir»
            self.assertEqual(len(apagados), 1)
        finally:
            for s in mv._SENALES:
                s.desinstalar()
            mv._SENALES.clear()
            mv._APAGAR.clear()

    def test_sin_ventana_no_hay_barra_y_si_apagando_no_se_apaga_otra_vez(self):
        apagados = []
        try:
            self.assertIsNone(mv.preparar({"abrir": int}, dict, apagados.append, ventana=False,
                                          apagando=lambda: True, env={}))
            self.assertIs(signal.getsignal(signal.SIGTERM), mv._nada)
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(0.2)
            self.assertEqual(apagados, [])
        finally:
            for s in mv._SENALES:
                s.desinstalar()
            mv._SENALES.clear()
            mv._APAGAR.clear()


class LanzadorTests(Silencio):
    ENV = {"TENCA_LANZADOR": "1", "TENCA_LANZADOR_PID": "4242"}

    def test_si_muere_el_lanzador_se_apaga_una_vez(self):
        padres = iter([4242, 4242, 4242, 1])
        apagados = []
        t = mv.vigilar_lanzador(apagados.append, env=self.ENV, getppid=lambda: next(padres, 1), intervalo=0.01)
        self.assertIsNotNone(t)
        t.join(TOPE)
        self.assertFalse(t.is_alive())
        self.assertEqual(len(apagados), 1)
        self.assertIn("lanzador", apagados[0])

    def test_mientras_vive_no_hace_nada_y_se_para(self):
        parar, apagados = threading.Event(), []
        t = mv.vigilar_lanzador(apagados.append, env=self.ENV, getppid=lambda: 4242, intervalo=0.01, parar=parar)
        time.sleep(0.1)
        parar.set()
        t.join(TOPE)
        self.assertEqual(apagados, [])

    def test_sin_lanzador_no_hay_vigilante(self):
        self.assertIsNone(mv.vigilar_lanzador(int, env={}, getppid=lambda: 1))
        self.assertIsNone(mv.vigilar_lanzador(int, env={"TENCA_LANZADOR": "1"}, getppid=lambda: 1))
        self.assertIsNone(mv.vigilar_lanzador(int, env={"TENCA_LANZADOR": "1", "TENCA_LANZADOR_PID": "x"},
                                              getppid=lambda: 1))
        # el entorno heredado en una terminal: su padre no es ese lanzador
        self.assertIsNone(mv.vigilar_lanzador(int, env=self.ENV, getppid=lambda: 999))


# ----------------------------------------------------------------------------- fuera de macOS
class SoloMacTests(unittest.TestCase):
    def test_importar_no_carga_nada_de_mac(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import bandeja, window, mac_ventana; "
                "mac_ventana.BarraMenus({}, dict); "
                "print(sorted(m for m in sys.modules if m.split('.')[0] in "
                "('AppKit', 'Foundation', 'PyObjCTools', 'objc', 'webview')))")
        r = subprocess.run([sys.executable, "-c", code, APP], capture_output=True, text=True, timeout=60, cwd=HERE)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "[]")

    def test_server_y_window_solo_la_importan_en_mac(self):
        for nombre, guarda in (("server.py", 'if sys.platform == "darwin":'), ("window.py", "if MAC")):
            with open(os.path.join(APP, nombre), encoding="utf-8") as f:
                lineas = f.read().splitlines()
            i = [n for n, x in enumerate(lineas) if x.strip() == "import mac_ventana"]
            self.assertTrue(i, nombre)
            for n in i:  # cada import, justo debajo de la guarda de Mac
                self.assertTrue(lineas[n - 1].strip().startswith(guarda), (nombre, lineas[n - 1]))
        self.assertEqual(window.MAC, sys.platform == "darwin")
        self.assertEqual(mv.MAC, sys.platform == "darwin")


if __name__ == "__main__":
    unittest.main()
