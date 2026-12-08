# -*- coding: utf-8 -*-
"""macOS: la píldora flotante mientras se graba (la de Windows es pildora.py, con Tk; la lógica es la de allí). Un
proceso aparte que la app lanza al empezar a grabar (pildora.Lanzador), con los mismos argumentos.

Un NSPanel sin borde y «no activador» (NSWindowStyleMaskNonactivatingPanel) con forma de pastilla:
  - NO roba el foco: el proceso es una app «accesoria» (sin icono en el Dock ni menú arriba), el panel se enseña con
    orderFrontRegardless (sin activar la app) y nunca es la ventana clave. Acepta el primer clic sin activar nada.
  - Encima de las demás ventanas (nivel de estado), en todos los escritorios y también sobre una app a pantalla
    completa.
  - Con --ocultar-captura, NSWindowSharingNone: no sale al compartir pantalla ni en capturas (lo que hace
    WDA_EXCLUDEFROMCAPTURE en Windows). Si el ajuste cambia mientras se graba, se aplica al momento.
  - Al pasar el ratón enseña el tiempo; un clic abre Tenca (POST /api/mostrar, y le cede el primer plano); arrastrarla
    la mueve y se recuerda dónde (pildora.json).
  - Se va sola cuando ya no se graba o si la app deja de contestar.
  - Sin permisos: ni Accesibilidad, ni notificaciones, ni grabación de pantalla. Solo pyobjc (AppKit), que ya trae
    Tenca para su ventana.

    python mac_pildora.py --puerto 8765 [--datos CARPETA] [--aspecto …] [--ocultar-captura] [--pid-app PID]
                          [--estado fichero.json] [--auto-hover-ms N] [--auto-clic-ms N] [--auto-arrastre-ms N]

Al salir escribe una línea JSON en stdout, como pildora.py.
"""
import json
import os
import sys
import time

from common import data_dir_default
from pildora import (ALTO, ANCHO, ANCHO_TIEMPO, BARRA_HUECO, BARRA_MAX, BARRA_MIN, BARRA_W, MARGEN, N_BARRAS,
                     PINTAR_MS, TITULO, UMBRAL_CLIC, Sondeo, ajustes_vivos, argumentos, barras, encajar, es_clic,
                     fmt_tiempo, guardar_posicion, leer_posicion, nivel_de, posicion_de_serie, segundos_de, suavizar,
                     x_al_crecer)

NO_ACTIVADOR = 1 << 7        # NSWindowStyleMaskNonactivatingPanel
ACCESORIA = 1                # NSApplicationActivationPolicyAccessory
NIVEL = 25                   # NSStatusWindowLevel: encima de las ventanas normales y de las flotantes
# NSWindowCollectionBehavior: en todos los escritorios, también sobre una app a pantalla completa, fija y fuera de Cmd+`
COMPORTAMIENTO = (1 << 0) | (1 << 8) | (1 << 4) | (1 << 6)
SIN_COMPARTIR, COMPARTIR = 0, 1  # NSWindowSharingNone y NSWindowSharingReadOnly (el de serie)
_CLASES = {}
# los colores de los avisos de Tenca (aviso.py: C_OSCURO y C_CLARO), los que usa la píldora
C_OSCURO = {"fondo": "#18201c", "texto": "#e8ede9", "suave": "#a2aca5", "boton": "#7cc7a6", "rojo": "#f87171",
            "borde": "#2a332e"}
C_CLARO = {"fondo": "#ffffff", "texto": "#18211d", "suave": "#56615a", "boton": "#1e5a46", "rojo": "#c9281c",
           "borde": "#e2ddd0"}


def tema_mac(aspecto):
    """"claro" u "oscuro": el elegido en Tenca o, con «windows» (el del sistema), el de macOS (AppleInterfaceStyle)."""
    if aspecto in ("claro", "oscuro"):
        return aspecto
    try:
        from Foundation import NSUserDefaults
        estilo = NSUserDefaults.standardUserDefaults().stringForKey_("AppleInterfaceStyle")
        return "oscuro" if str(estilo or "").lower() == "dark" else "claro"
    except Exception:
        return "oscuro"


def area_cocoa_a_tk(visible, alto_pantalla):
    """El área visible de Cocoa (x, y, ancho, alto; origen abajo a la izquierda) como la de pildora.py (izquierda,
    arriba, derecha, abajo; y hacia abajo), para usar las mismas cuentas."""
    vx, vy, vw, vh = visible
    arriba = alto_pantalla - (vy + vh)
    return int(vx), int(arriba), int(vx + vw), int(arriba + vh)


def _clases():
    """Las clases de Objective-C (pyobjc no deja definirlas dos veces en un proceso)."""
    if _CLASES:
        return _CLASES
    import AppKit

    class TencaPildoraVista(AppKit.NSView):
        """El contenido: origen arriba a la izquierda (como en Tk), acepta el primer clic sin activar la app y pasa
        el ratón (entrar, salir, pulsar, arrastrar y soltar) a su `dueno` (la Píldora, en Python)."""
        def isFlipped(self):
            return True

        def acceptsFirstMouse_(self, event):
            return True

        def mouseDownCanMoveWindow(self):
            return False

        def mouseEntered_(self, event):
            d = getattr(self, "dueno", None)
            if d is not None:
                d.ver_tiempo(True)

        def mouseExited_(self, event):
            d = getattr(self, "dueno", None)
            if d is not None:
                d.ver_tiempo(False)

        def mouseDown_(self, event):
            d = getattr(self, "dueno", None)
            if d is not None:
                d.pulsar(AppKit.NSEvent.mouseLocation())

        def mouseDragged_(self, event):
            d = getattr(self, "dueno", None)
            if d is not None:
                d.mover(AppKit.NSEvent.mouseLocation())

        def mouseUp_(self, event):
            d = getattr(self, "dueno", None)
            if d is not None:
                d.soltar(AppKit.NSEvent.mouseLocation())

    _CLASES.update(vista=TencaPildoraVista)
    return _CLASES


def _color(hexa):
    import AppKit
    h = hexa.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    return AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, 1.0)


class PildoraMac:
    def __init__(self, args):
        import AppKit
        import Quartz  # noqa: F401  registra CGColorRef: sin él, layer().setBackgroundColor_ recibe un puntero suelto
        from PyObjCTools import AppHelper
        self.args, self.ak, self.helper = args, AppKit, AppHelper
        self.datos = args.datos or data_dir_default()
        self.sondeo = Sondeo(args.puerto, self.datos)
        self.resultado, self.clics, self.arrastres = None, 0, 0
        self.nivel, self.hover, self.pulsado, self.movida = 0.0, False, None, False
        self.ocultar, self.aspecto = bool(args.ocultar_captura), args.aspecto
        self.colores()
        self.app = AppKit.NSApplication.sharedApplication()
        self.app.setActivationPolicy_(ACCESORIA)  # sin icono en el Dock ni menú propio: nunca se pone delante
        delante = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        self.activa_antes = int(delante.processIdentifier()) if delante is not None else None
        pantalla = AppKit.NSScreen.screens()[0]  # la principal (la de la barra de menús)
        self.alto_pantalla = pantalla.frame().size.height
        vf = pantalla.visibleFrame()
        self.visible = [vf.origin.x, vf.origin.y, vf.size.width, vf.size.height]
        self.area = area_cocoa_a_tk(self.visible, self.alto_pantalla)
        self.w0, self.h, self.w = ANCHO, ALTO, ANCHO
        self.w1 = ANCHO + ANCHO_TIEMPO
        guardada = leer_posicion(self.datos)
        self.x, self.y = (encajar(*guardada, self.w0, self.h, self.area) if guardada
                          else posicion_de_serie(self.area, self.w0, self.h, MARGEN))
        estilo = AppKit.NSWindowStyleMaskBorderless | NO_ACTIVADOR
        p = self.panel = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            self.marco(), estilo, AppKit.NSBackingStoreBuffered, False)
        p.setFloatingPanel_(True)
        p.setLevel_(NIVEL)
        p.setHidesOnDeactivate_(False)
        p.setBecomesKeyOnlyIfNeeded_(True)
        p.setCollectionBehavior_(COMPORTAMIENTO)
        p.setOpaque_(False)
        p.setBackgroundColor_(AppKit.NSColor.clearColor())
        p.setHasShadow_(True)
        p.setReleasedWhenClosed_(False)
        p.setTitle_(TITULO)
        p.setSharingType_(SIN_COMPARTIR if self.ocultar else COMPARTIR)
        cls = _clases()
        v = self.vista = cls["vista"].alloc().initWithFrame_(((0, 0), (self.w0, self.h)))
        v.dueno = self
        v.setWantsLayer_(True)
        v.layer().setCornerRadius_(self.h / 2.0)  # pastilla: los extremos redondos
        v.layer().setBorderWidth_(1.0)
        v.setAccessibilityLabel_(TITULO)
        p.setContentView_(v)
        icono = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "tenca.png")
        img = AppKit.NSImage.alloc().initWithContentsOfFile_(icono) if os.path.isfile(icono) else None
        cx = 12
        self.logo = img is not None
        if img is not None:
            iv = AppKit.NSImageView.imageViewWithImage_(img)
            iv.setFrame_(((cx, (self.h - 18) / 2.0), (18, 18)))
            v.addSubview_(iv)
        cx += 18
        punto = self.punto = AppKit.NSView.alloc().initWithFrame_(((cx - 3, 4), (6, 6)))
        punto.setWantsLayer_(True)
        punto.layer().setCornerRadius_(3.0)
        v.addSubview_(punto)
        self.bx = cx + 9
        self.ids = []
        for _ in range(N_BARRAS):
            b = AppKit.NSView.alloc().initWithFrame_(((0, 0), (BARRA_W, BARRA_MIN)))
            b.setWantsLayer_(True)
            b.layer().setCornerRadius_(1.0)
            v.addSubview_(b)
            self.ids.append(b)
        self.alturas = barras(0.0, 0.0)
        tx = self.bx + N_BARRAS * (BARRA_W + BARRA_HUECO) + 6
        t = self.t = AppKit.NSTextField.labelWithString_("")
        t.setFrame_(((tx, (self.h - 18) / 2.0), (ANCHO_TIEMPO - 4, 18)))
        t.setFont_(AppKit.NSFont.monospacedDigitSystemFontOfSize_weight_(12.5, 0.3))
        t.setHidden_(True)
        v.addSubview_(t)
        opciones = (AppKit.NSTrackingMouseEnteredAndExited | AppKit.NSTrackingActiveAlways
                    | AppKit.NSTrackingInVisibleRect)
        v.addTrackingArea_(AppKit.NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
            ((0, 0), (0, 0)), opciones, v, None))
        self.repintar_tema()

    def colores(self):
        self.tema = tema_mac(self.aspecto)
        self.c = dict(C_CLARO if self.tema == "claro" else C_OSCURO)

    def repintar_tema(self):
        self.colores()
        v = self.vista
        v.layer().setBackgroundColor_(_color(self.c["fondo"]).CGColor())
        v.layer().setBorderColor_(_color(self.c["borde"]).CGColor())
        self.punto.layer().setBackgroundColor_(_color(self.c["rojo"]).CGColor())
        self.t.setTextColor_(_color(self.c["texto"]))

    def marco(self):
        """(x, y, ancho, alto) de Cocoa (origen abajo a la izquierda) para la x, y de arriba (y hacia abajo)."""
        return ((self.x, self.alto_pantalla - self.y - self.h), (self.w, self.h))

    # --- ratón (posiciones de NSEvent.mouseLocation: pantalla, y hacia arriba)
    def ver_tiempo(self, si):
        if si == self.hover or self.pulsado is not None:
            return
        self.hover = si
        w2 = self.w1 if si else self.w0
        self.x = x_al_crecer(self.x, self.w, w2, self.area)
        self.w = w2
        self.panel.setFrame_display_(self.marco(), True)
        self.vista.setFrame_(((0, 0), (self.w, self.h)))
        self.t.setHidden_(not si)
        self.pintar_tiempo()

    def pulsar(self, p):
        self.pulsado = (p.x, p.y, self.x, self.y)
        self.movida = False

    def mover(self, p):
        if self.pulsado is None:
            return
        x0, y0, wx, wy = self.pulsado
        dx, dy = p.x - x0, -(p.y - y0)  # en Cocoa la y crece hacia arriba
        if not self.movida and es_clic(dx, dy, UMBRAL_CLIC):
            return
        self.movida = True
        self.x, self.y = encajar(wx + dx, wy + dy, self.w, self.h, self.area)
        self.panel.setFrameOrigin_(self.marco()[0])

    def soltar(self, p):
        if self.pulsado is None:
            return
        self.pulsado = None
        if self.movida:
            self.arrastres += 1
            guardar_posicion(self.datos, x_al_crecer(self.x, self.w, self.w0, self.area), self.y)
            return
        self.abrir()

    def abrir(self):
        self.clics += 1
        self.ceder_primer_plano()
        self.sondeo.abrir_tenca()

    def ceder_primer_plano(self):
        """macOS 14 activa por cooperación: quien está delante deja pasar a otra app. La píldora no se activa nunca,
        así que se intenta las dos cosas: ceder (si se puede) y pedir que Tenca se active."""
        pid = int(getattr(self.args, "pid_app", 0) or 0)
        if pid <= 0:
            return False
        try:
            ak = self.ak
            tenca = ak.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            if tenca is None:
                return False
            if hasattr(self.app, "yieldActivationToApplication_"):
                self.app.yieldActivationToApplication_(tenca)
            return bool(tenca.activateWithOptions_(ak.NSApplicationActivateAllWindows))
        except Exception:
            return False

    # --- lo que se ve
    def pintar_tiempo(self):
        if self.hover:
            self.t.setStringValue_(fmt_tiempo(segundos_de(self.sondeo.st)))

    def tic(self):
        if self.resultado:
            return
        fin = self.sondeo.fin()
        if fin:
            return self.cerrar(fin)
        st = self.sondeo.st
        ocultar, aspecto = ajustes_vivos(st)
        if ocultar is not None and ocultar != self.ocultar:
            self.ocultar = ocultar
            self.panel.setSharingType_(SIN_COMPARTIR if ocultar else COMPARTIR)
        if aspecto is not None and aspecto != self.aspecto:
            self.aspecto = aspecto
            self.repintar_tema()
        self.nivel = suavizar(self.nivel, nivel_de(st))
        self.alturas = barras(self.nivel, time.monotonic())
        silencio = self.nivel < 0.02
        color = _color(self.c["suave" if silencio else "boton"]).CGColor()
        for i, (b, a) in enumerate(zip(self.ids, self.alturas)):
            alto = max(BARRA_MIN, a * BARRA_MAX)
            b.setFrame_(((self.bx + i * (BARRA_W + BARRA_HUECO), (self.h - alto) / 2.0), (BARRA_W, alto)))
            b.layer().setBackgroundColor_(color)
        self.pintar_tiempo()
        self.helper.callLater(PINTAR_MS / 1000.0, self.tic)

    def cerrar(self, resultado):
        if self.resultado:
            return
        self.resultado = resultado
        self.sondeo.vivo = False
        self.panel.orderOut_(None)
        # NSApp.stop_ y un evento vacío para que run() vuelva (AppHelper.stopEventLoop haría terminate_: el proceso
        # saldría sin escribir su resultado)
        ak = self.ak
        self.app.stop_(None)
        ev = ak.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            ak.NSEventTypeApplicationDefined, (0, 0), 0, 0, 0, None, 0, 0, 0)
        self.app.postEvent_atStart_(ev, True)

    def estado(self):
        ak = self.ak
        f = self.panel.frame()
        delante = ak.NSWorkspace.sharedWorkspace().frontmostApplication()
        return {"frame": [f.origin.x, f.origin.y, f.size.width, f.size.height], "visible": self.visible,
                "pedido": [self.x, self.y, self.w, self.h], "area_trabajo": list(self.area),
                "nivel_ventana": int(self.panel.level()), "no_activador": bool(self.panel.styleMask() & NO_ACTIVADOR),
                "compartir": int(self.panel.sharingType()), "en_pantalla": bool(self.panel.isVisible()),
                "clave": bool(self.panel.isKeyWindow()), "puede_ser_clave": bool(self.panel.canBecomeKeyWindow()),
                "propia_activa": bool(ak.NSRunningApplication.currentApplication().isActive()),
                "politica": int(self.app.activationPolicy()), "activa_antes": self.activa_antes,
                "activa_despues": int(delante.processIdentifier()) if delante is not None else None,
                "pid": os.getpid(), "barras": list(self.alturas), "nivel": round(self.nivel, 3),
                "tiempo_visible": self.hover, "tiempo": str(self.t.stringValue()) if self.hover else "",
                "tema": self.tema, "logo": self.logo, "clics": self.clics, "arrastres": self.arrastres,
                "ocultar": self.ocultar, "titulo": str(self.panel.title())}

    def capturar(self, ruta):
        """Pruebas (--captura): la píldora tal como se pinta, a PNG, desde sus propias capas (sin capturar la pantalla:
        no pide el permiso de grabación de pantalla)."""
        try:
            import Quartz
            ak = self.ak
            esc = 2
            w, h = int(self.w * esc), int(self.h * esc)
            cs = Quartz.CGColorSpaceCreateDeviceRGB()
            ctx = Quartz.CGBitmapContextCreate(None, w, h, 8, 0, cs, Quartz.kCGImageAlphaPremultipliedLast)
            Quartz.CGContextTranslateCTM(ctx, 0, h)
            Quartz.CGContextScaleCTM(ctx, esc, -esc)
            self.vista.layer().renderInContext_(ctx)
            rep = ak.NSBitmapImageRep.alloc().initWithCGImage_(Quartz.CGBitmapContextCreateImage(ctx))
            rep.representationUsingType_properties_(ak.NSBitmapImageFileTypePNG, {}).writeToFile_atomically_(ruta, True)
        except Exception:
            pass

    def escribir_estado(self):
        if self.resultado:
            return
        try:
            tmp = self.args.estado + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.estado(), f, ensure_ascii=False)
            os.replace(tmp, self.args.estado)
        except Exception:
            pass
        self.helper.callLater(0.3, self.escribir_estado)

    # --- pruebas: eventos de ratón de AppKit por sendEvent_ del panel (pasan por el hit-test como los del usuario;
    # mandarlos a nivel de sistema pediría el permiso de Accesibilidad). mouseLocation es el del ratón de verdad: para
    # el arrastre se llama a pulsar/mover/soltar con puntos inventados
    def _evento(self, tipo, punto):
        ak = self.ak
        return ak.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(  # noqa: E501
            tipo, punto, 0, time.monotonic(), self.panel.windowNumber(), None, 0, 1, 1.0)

    def _auto_clic(self):
        ak = self.ak
        for tipo in (ak.NSEventTypeLeftMouseDown, ak.NSEventTypeLeftMouseUp):
            self.panel.sendEvent_(self._evento(tipo, (10, self.h / 2.0)))

    def _auto_arrastre(self):
        class P:
            def __init__(self, x, y):
                self.x, self.y = x, y
        f = self.panel.frame()
        x, y = f.origin.x + 10, f.origin.y + 10
        self.pulsar(P(x, y))
        self.mover(P(x - 40, y - 40))
        self.soltar(P(x - 40, y - 40))

    def run(self):
        a = self.args
        self.panel.orderFrontRegardless()  # delante de todo sin activar la app
        self.sondeo.empezar()
        self.helper.callLater(PINTAR_MS / 1000.0, self.tic)
        if a.auto_hover_ms:
            self.helper.callLater(a.auto_hover_ms / 1000.0, self.ver_tiempo, True)
        if a.auto_clic_ms:
            self.helper.callLater(a.auto_clic_ms / 1000.0, self._auto_clic)
        if a.auto_arrastre_ms:
            self.helper.callLater(a.auto_arrastre_ms / 1000.0, self._auto_arrastre)
        if a.estado:
            self.helper.callLater(0.3, self.escribir_estado)
        for i, ruta in enumerate(getattr(a, "captura", None) or []):  # pruebas: antes y después de pasar el ratón
            self.helper.callLater(0.6 + 1.2 * i, self.capturar, ruta)
        self.app.run()
        return {"resultado": self.resultado or "parada", "clics": self.clics, "arrastres": self.arrastres}


def main(argv=None):
    args, _ = argumentos().parse_known_args(argv)
    if sys.platform != "darwin":
        print(json.dumps({"resultado": "error", "error": "solo macOS"}), flush=True)
        return 2
    try:
        p = PildoraMac(args)
    except Exception as e:  # sin pyobjc o sin sesión gráfica: se dice y se sale sin ruido
        print(json.dumps({"resultado": "error", "error": f"{e.__class__.__name__}: {e}"}), flush=True)
        return 2
    print(json.dumps(p.run(), ensure_ascii=True), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
