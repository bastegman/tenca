# -*- coding: utf-8 -*-
"""Aviso flotante «● Grabar / ✕» que la app abre, en un proceso aparte (como el selector de carpetas), al detectar
una llamada. Ventana sin borde, siempre visible, arriba a la derecha del monitor principal (la de llamada; las demás,
abajo en el centro; respetando la barra de tareas, ver posicion), que NO roba el foco (WS_EX_NOACTIVATE: puedes
seguir escribiendo en la llamada). Se cierra sola a los 20 s, al pulsar ✕, al empezar a grabar (también con
Ctrl+Alt+R) o si la app se cierra. En «Ya ha empezado «X»» la ✕ es «Ahora no» (como en la app): no se vuelve a
proponer esa reunión hasta la próxima grabación.

    python aviso.py --puerto 8765 [--titulo "Reunión semanal"] [--nombre "Reunión semanal"] [--vocab ID]
                    [--tema "Alfa · General"] [--segundos 20] [--ocultar-captura]
                    [--siguiente "Reunión semanal" --sub "10:00–11:00 · Pulsa Grabar para tomar notas"]
                    [--estado fichero.json] [--auto-grabar-ms N] [--auto-elegir-ms N]   (estos, para las pruebas)

«Grabar» hace POST http://127.0.0.1:<puerto>/api/rec/toggle (cabeceras X-Audios: 1 y X-Chuleta-Token con el token de
la sesión, que lee de sesion.token en la carpeta de datos; sin proxy) con el nombre y el tema sugeridos; si ya se
estaba grabando no toca nada. «Cambiar», junto al proyecto, hace POST /api/rec/elegir: la app sale delante con la
tarjeta de Grabar abierta, para elegir otro proyecto › lista antes de empezar. Al salir escribe una línea JSON en
stdout:
{"resultado": "grabar" | "elegir" | "cerrar" | "tiempo" | "grabando" | "sin-servidor" | "error", ...}.

--ocultar-captura: como la ventana de la app (window.py, ajuste «Al compartir pantalla»), el aviso no sale en lo que
ven los demás al compartir pantalla: aparece justo al empezar una llamada, con el nombre de la reunión y «Grabar».

--siguiente: el aviso de «Ya ha empezado «X»» al parar una grabación (server._siguiente_aviso). «Grabar» hace POST a
/api/rec/siguiente {"grabar": X, "origen": "aviso"}: el servidor graba esa reunión con su plan solo si sigue siendo la
que propone. --sub cambia la segunda línea.

--fin-llamada: «La llamada ha terminado · Paro la grabación en 30 s» con «No terminar», siempre
visible, encima de las demás ventanas. La cuenta atrás es la del servidor (/api/rec/status →
fin_llamada.quedan_s, leída cada segundo): si se para, dice «Grabación parada» y se cierra; si la llamada sigue (el
servidor quita su aviso), se cierra sin más. «No terminar» hace POST /api/rec/seguir. La ✕ solo quita el aviso: la
grabación se para igual a los 30 s, que es lo que pasa si no se hace nada.

--mensaje: un aviso sin más (recording.notify). --pregunta --boton "Salir": una pregunta Sí/No (apagado.ask_yes_no
por pregunta_de_tenca): el botón da {"resultado": "si"}; la ✕ («cerrar») o el tiempo («tiempo»), que no.
"""
import argparse
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request

from common import APP_NAME, TOKEN_HEADER, local_opener, read_token

WINDOWS = sys.platform == "win32"
# px a 96 ppp; se escala con el monitor. 380 de ancho (antes 340) para que quepan el proyecto y «Cambiar» (16/11/2026)
ANCHO, ALTO = 380, 64
CABECERA_ALTO = 20  # la línea «🐦 Tenca · …» de arriba
ANCHO_FIN = 430  # --fin-llamada: «No terminar» es más ancho que «Grabar» y el título lleva la app
BOTON_FIN = 110  # lo que ocupa «No terminar» (en «Grabar», 92)
BARRA_FIN = 10  # --fin-llamada: la barra de 3 px que se vacía con la cuenta atrás, y su margen de abajo (7)
# la paleta oscura de la marca (hoja 01b): panel grafito y el botón principal en Boldo claro con texto oscuro (9:1); el
# punto rojo dice «grabar», como en la app
C_OSCURO = {"fondo": "#18201c", "texto": "#e8ede9", "suave": "#a2aca5", "boton": "#7cc7a6", "boton_hover": "#a3dcc2",
            "boton_texto": "#0d1a14", "rojo": "#f87171", "ok": "#9fdc5c", "err": "#f87171", "borde": "#2a332e",
            "pista": "#1c3329"}
# con Windows en claro, como la ventana de la app (que se vea que es de Tenca y no una
# ventana de terminal): panel blanco, texto tinta y el botón en Boldo oscuro con texto blanco
C_CLARO = {"fondo": "#ffffff", "texto": "#18211d", "suave": "#56615a", "boton": "#1e5a46", "boton_hover": "#2b7a5f",
           "boton_texto": "#ffffff", "rojo": "#c9281c", "ok": "#2f7d32", "err": "#c9281c", "borde": "#e2ddd0",
           "pista": "#e3eee8"}
C = dict(C_OSCURO)
CABECERA = {"llamada": "estás en una llamada", "siguiente": "ya ha empezado", "fin": "fin de la llamada",
            "mensaje": "ahora mismo", "pregunta": "antes de salir"}


def tema_windows():
    """"claro" u "oscuro": el de las aplicaciones de Windows (AppsUseLightTheme); fuera de Windows o sin saberlo,
    oscuro (el de siempre)."""
    if not WINDOWS:
        return "oscuro"
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return "claro" if int(winreg.QueryValueEx(k, "AppsUseLightTheme")[0]) == 1 else "oscuro"
    except (OSError, ValueError, TypeError):
        return "oscuro"


def usar_tema(tema):
    C.clear()
    C.update(C_CLARO if tema == "claro" else C_OSCURO)


def limpiar_texto(s, limite=200):
    """Texto apto para una etiqueta de Tk: sin caracteres fuera del BMP (emoji de los títulos de Teams, que Tk
    puede rechazar con TclError), sin saltos de línea ni controles, y acotado."""
    s = "".join(ch for ch in str(s or "") if ord(ch) <= 0xFFFF and (ch.isprintable() or ch == " "))
    return " ".join(s.split())[:limite]


def titulo_llamada(app):
    """El título del aviso de llamada sin nombre de reunión (sin Teams ni cita): la app que tiene el micro."""
    app = limpiar_texto(app, 40)
    if not app:
        return "Llamada en curso"
    return "Llamada en el navegador" if app == "el navegador" else f"Llamada de {app}"


MARGEN = 16  # px a 96 ppp entre el aviso de llamada y la esquina del área de trabajo


def posicion(modo, area, w, h, s=1.0):
    """(x, y) del aviso en el área de trabajo (izquierda, arriba, derecha, abajo). El de llamada («● Grabar» al
    empezar una, y «Ya ha empezado «X»»), arriba a la derecha, como las notificaciones y la tarjeta «Take notes?» de
    Yogurt: no tapa la cara de nadie ni los controles de la llamada, que van abajo (8/12/2026). Los demás (fin de la
    llamada, mensajes y preguntas), abajo en el centro, como siempre."""
    l, t, r, b = area
    if modo in ("llamada", "siguiente"):
        m = int(MARGEN * s)
        return max(l, r - w - m), t + m
    return l + (r - l - w) // 2, b - h - int(24 * s)


def dpi_aware():
    """Antes de crear la ventana: nítida en pantallas con escala (per-monitor v1; si no, system aware)."""
    if not WINDOWS:
        return
    import ctypes
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def area_trabajo(root):
    """(izquierda, arriba, derecha, abajo) del área de trabajo del monitor principal (sin barra de tareas)."""
    if WINDOWS:
        import ctypes
        from ctypes import wintypes
        r = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0):  # SPI_GETWORKAREA
            return r.left, r.top, r.right, r.bottom
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


def ventana_activa():
    if not WINDOWS:
        return 0
    import ctypes
    ctypes.windll.user32.GetForegroundWindow.restype = ctypes.c_void_p
    return int(ctypes.windll.user32.GetForegroundWindow() or 0)


def ocultar_de_capturas(hwnd):
    """WDA_EXCLUDEFROMCAPTURE en el aviso, con lo mismo que la ventana de la app (window.py): solo desde Windows 10
    2004. Devuelve la marca que queda (0x11) o None si no se puede."""
    try:
        import window
        if not window.capture_support()[0]:
            return None
        window.set_display_affinity(hwnd, True)
        return window.get_display_affinity(hwnd)
    except Exception:
        return None


def estilo_windows(root, x, y, ocultar=False):
    """Solo Windows: la ventana no se activa (ni al mostrarse ni al pulsarla), no sale en la barra de tareas,
    queda por encima, con sombra y esquinas redondeadas en Windows 11 y, con ocultar, fuera de las capturas (compartir
    pantalla). Devuelve {hwnd, exstyle, afinidad}."""
    if not WINDOWS:
        return {}
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    u.GetParent.restype, u.GetParent.argtypes = wintypes.HWND, [wintypes.HWND]
    u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    u.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
    u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                               wintypes.UINT]
    hwnd = u.GetParent(root.winfo_id())  # con overrideredirect, el marco WS_POPUP que envuelve a Tk
    if not hwnd:
        return {}
    GWL_EXSTYLE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST, WS_EX_NOACTIVATE = -20, 0x80, 0x8, 0x08000000
    ex = u.GetWindowLongW(hwnd, GWL_EXSTYLE) | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST
    u.SetWindowLongW(hwnd, GWL_EXSTYLE, ctypes.c_long(ex & 0xFFFFFFFF).value)
    try:  # sombra (como los menús) y esquinas redondeadas (DWMWA_WINDOW_CORNER_PREFERENCE, solo Windows 11)
        u.GetClassLongPtrW.restype, u.GetClassLongPtrW.argtypes = ctypes.c_size_t, [wintypes.HWND, ctypes.c_int]
        u.SetClassLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_size_t]
        u.SetClassLongPtrW(hwnd, -26, u.GetClassLongPtrW(hwnd, -26) | 0x20000)  # GCL_STYLE | CS_DROPSHADOW
        pref = ctypes.c_int(2)  # DWMWCP_ROUND
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
    except Exception:
        pass
    # SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW | SWP_FRAMECHANGED, encima de todo (HWND_TOPMOST = -1)
    u.SetWindowPos(hwnd, wintypes.HWND(-1), x, y, 0, 0, 0x1 | 0x10 | 0x40 | 0x20)
    return {"hwnd": int(hwnd), "exstyle": u.GetWindowLongW(hwnd, GWL_EXSTYLE) & 0xFFFFFFFF,
            "afinidad": ocultar_de_capturas(hwnd) if ocultar else None}


def ceder_primer_plano():
    """Windows solo deja ponerse delante a quien tiene permiso: el aviso, que acaba de recibir el clic, se lo cede a
    la app (ASFW_ANY, como instancia.allow_foreground) para que su ventana salga delante con la tarjeta de grabar y no
    se quede parpadeando en la barra de tareas. Solo Windows."""
    if not WINDOWS:
        return False
    try:
        import ctypes
        u = ctypes.windll.user32
        u.AllowSetForegroundWindow.argtypes = [ctypes.c_ulong]
        return bool(u.AllowSetForegroundWindow(0xFFFFFFFF))
    except Exception:
        return False


def devolver_foco(anterior, propio):
    """Tk activa la ventana al mostrarla aunque lleve WS_EX_NOACTIVATE (ShowWindow(SW_SHOWNORMAL) no respeta ese
    estilo, que solo evita la activación por clic). Si nos hemos quedado con el foco, se devuelve a la ventana que lo
    tenía (la llamada en la que estabas): en ese instante somos el proceso activo y Windows lo permite."""
    if not WINDOWS or not anterior or not propio:
        return None
    import ctypes
    u = ctypes.windll.user32
    u.GetForegroundWindow.restype = ctypes.c_void_p
    u.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    u.IsWindow.argtypes = [ctypes.c_void_p]
    if int(u.GetForegroundWindow() or 0) != int(propio):
        return True  # no la hemos robado
    if not u.IsWindow(ctypes.c_void_p(anterior)):
        return False
    u.SetForegroundWindow(ctypes.c_void_p(anterior))
    return int(u.GetForegroundWindow() or 0) == int(anterior)


class Aviso:
    def __init__(self, args, activa_antes=0):
        import tkinter as tk
        import tkinter.font as tkfont
        self.args, self.tk = args, tk
        self.resultado, self.enviando, self.fallos, self.info = None, False, 0, {}
        self.activa_antes = activa_antes  # la ventana activa ANTES de crear la nuestra (para medir que no la robamos)
        self.url = f"http://127.0.0.1:{args.puerto}"
        root = self.root = tk.Tk()
        root.withdraw()
        root.title("Aviso de llamada")
        try:  # el icono de la app (no se ve sin barra de título, pero sí en herramientas que listan ventanas)
            root.iconbitmap(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "tenca.ico"))
        except Exception:
            pass
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg=C["borde"])  # el borde de 1 px: el marco, con el panel dentro
        s = self.s = max(1.0, root.winfo_fpixels("1i") / 96.0)
        fams = set(tkfont.families())
        fam = "Segoe UI" if "Segoe UI" in fams else tkfont.nametofont("TkDefaultFont").actual("family")
        semi = "Segoe UI Semibold" if "Segoe UI Semibold" in fams else fam
        f_tit = tkfont.Font(family=semi, size=10, weight="normal" if semi != fam else "bold")
        f_sub, f_x = tkfont.Font(family=fam, size=8), tkfont.Font(family=fam, size=11)
        self.f_sub = f_sub  # para recortar los mensajes de estado (cget('font') solo da el nombre)
        f_btn, f_dot = tkfont.Font(family=semi, size=10), tkfont.Font(family=fam, size=12)
        self.fin = bool(getattr(args, "fin_llamada", False))
        self.mensaje = bool(getattr(args, "mensaje", False)) and not self.fin  # un aviso sin más: título, texto y ✕
        # --pregunta: título, texto, un botón que dice sí (--boton) y la ✕, que es no (apagado.ask_yes_no; el Sí/No de
        # Windows no parecía de Tenca)
        self.pregunta = bool(getattr(args, "pregunta", False)) and not self.fin and not self.mensaje
        self.quedan, self.visto_fin = None, False  # --fin-llamada: segundos que dijo el servidor y si ya lo dijo
        px = int(14 * s)
        panel = tk.Frame(root, bg=C["fondo"])
        panel.pack(fill="both", expand=True, padx=1, pady=1)
        # la cabecera de marca: el pájaro y «Tenca · qué pasa», para que se sepa de quién es
        cab = tk.Frame(panel, bg=C["fondo"], padx=px)
        cab.pack(fill="x", pady=(int(6 * s), 0))
        self.pajaro = None
        try:
            img = tk.PhotoImage(file=os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "tenca.png"))
            self.pajaro = img.subsample(max(1, int(round(img.width() / (16 * s)))))
            tk.Label(cab, image=self.pajaro, bg=C["fondo"]).pack(side="left", padx=(0, int(5 * s)))
        except Exception:
            pass
        modo = "fin" if self.fin else ("mensaje" if self.mensaje else ("pregunta" if self.pregunta else (
            "siguiente" if getattr(args, "siguiente", "") else "llamada")))
        f_cab = tkfont.Font(family=semi, size=8, weight="normal" if semi != fam else "bold")
        self.l_cab = tk.Label(cab, text=f"{APP_NAME} · {CABECERA[modo]}", fg=C["suave"], bg=C["fondo"], font=f_cab,
                              anchor="w")
        self.l_cab.pack(side="left")
        # --fin-llamada: debajo, una barra de 3 px que se vacía con la cuenta atrás. Se
        # empaqueta antes que el contenido para que este no le quite el sitio
        self.barra, self.total = None, 1
        if self.fin:
            pista = tk.Frame(panel, bg=C["pista"], height=max(2, int(round(3 * s))))
            pista.pack(side="bottom", fill="x", padx=px, pady=(0, int(7 * s)))
            pista.pack_propagate(False)
            self.barra = tk.Frame(pista, bg=C["boton"])
            self.barra.place(x=0, y=0, relheight=1, relwidth=1.0)
            self.total = max(1, int(round(getattr(args, "quedan", 30) or 30)))
        cont = tk.Frame(panel, bg=C["fondo"], padx=px, pady=int(7 * s))
        cont.pack(fill="both", expand=True)
        if self.fin:  # la cuenta atrás, grande, a la izquierda (lo de serie es parar: el número dice cuándo)
            self.l_num = tk.Label(cont, text="30", fg=C["boton"], bg=C["fondo"],
                                  font=tkfont.Font(family=semi, size=18, weight="normal" if semi != fam else "bold"),
                                  width=2, anchor="e")
            self.l_num.pack(side="left", padx=(0, int(9 * s)))
        else:
            self.l_num = None
            if not (self.mensaje or self.pregunta):
                punto = tk.Label(cont, text="●", fg=C["rojo"], bg=C["fondo"], font=f_dot)
                punto.pack(side="left", padx=(0, int(9 * s)))
        # botones a la derecha (antes que los textos, para que el título se recorte y no los empuje)
        self.cerrar_btn = tk.Label(cont, text="✕", fg=C["suave"], bg=C["fondo"], font=f_x, padx=int(6 * s),
                                   cursor="hand2")
        self.cerrar_btn.pack(side="right")
        self.grabar_btn = tk.Frame(cont, bg=C["boton"], padx=int(12 * s), pady=int(5 * s), cursor="hand2")
        self.grabar_btn.pack(side="right", padx=(int(8 * s), int(4 * s)))
        if self.fin or self.pregunta:  # el botón principal es «No terminar» (o el de la pregunta); sin el punto
            texto_btn = "No terminar" if self.fin else (limpiar_texto(getattr(args, "boton", ""), 20) or "Sí")
            partes = [tk.Label(self.grabar_btn, text=texto_btn, fg=C["boton_texto"], bg=C["boton"], font=f_btn,
                               cursor="hand2")]
            partes[0].pack(side="left")
        else:
            partes = [tk.Label(self.grabar_btn, text="●", fg=C["boton_texto"], bg=C["boton"], font=f_sub,
                               cursor="hand2"),
                      tk.Label(self.grabar_btn, text="Grabar", fg=C["boton_texto"], bg=C["boton"], font=f_btn,
                               cursor="hand2")]
            partes[0].pack(side="left", padx=(0, int(5 * s)))
            partes[1].pack(side="left")
        textos = tk.Frame(cont, bg=C["fondo"])
        textos.pack(side="left", fill="both", expand=True)
        self.l_tit = tk.Label(textos, fg=C["texto"], bg=C["fondo"], font=f_tit, anchor="w")
        self.l_tit.pack(fill="x")
        fila = tk.Frame(textos, bg=C["fondo"])
        fila.pack(fill="x")
        self.l_sub = tk.Label(fila, fg=C["suave"], bg=C["fondo"], font=f_sub, anchor="w")
        self.l_sub.pack(side="left")
        ancho = ANCHO_FIN if self.fin else ANCHO
        ancho_txt = int((ancho - 14 * 2 - 12 - 9 - (BOTON_FIN if self.fin else 92) - 8 - 4 - 28) * s)  # para el texto
        # «Cambiar» junto al proyecto (16/11/2026): «Grabar» graba al momento con el de la línea de abajo;
        # para elegir otro al empezar, la tarjeta de Grabar de la app (POST /api/rec/elegir). En «Ya ha empezado
        # «X»» no: esa reunión se graba con su plan
        self.cambiar_btn, ancho_sub = None, ancho_txt
        titulo, tema = limpiar_texto(args.titulo), limpiar_texto(args.tema)
        if self.mensaje:  # sin botón: el texto ocupa su sitio
            self.grabar_btn.pack_forget()
            ancho_txt += int(92 * s)
        if not getattr(args, "siguiente", "") and not self.fin and not self.mensaje and not self.pregunta:
            f_link = tkfont.Font(family=fam, size=8, underline=True)
            enlace = "Cambiar" if tema else "Elegir"  # sin proyecto: «Sin proyecto · Elegir» (cabe entero)
            self.cambiar_btn = tk.Label(fila, text=enlace, fg=C["boton"], bg=C["fondo"], font=f_link,
                                        cursor="hand2")
            self.cambiar_btn.pack(side="left", padx=(int(6 * s), 0))
            self.cambiar_btn.bind("<Button-1>", lambda e: self.elegir())
            self.cambiar_btn.bind("<Enter>", lambda e: self.cambiar_btn.configure(fg=C["boton_hover"]))
            self.cambiar_btn.bind("<Leave>", lambda e: self.cambiar_btn.configure(fg=C["boton"]))
            ancho_sub = max(int(60 * s), ancho_txt - f_link.measure(enlace) - int(6 * s))
        defecto = "La llamada ha terminado" if self.fin else titulo_llamada(getattr(args, "app", ""))
        self.l_tit.configure(text=self._encajar(f_tit, titulo or defecto, ancho_txt))
        # con «Cambiar» al lado, el proyecto › lista sin «Tema:» delante: así cabe entero más a menudo
        if self.fin:
            sub = self.texto_cuenta(int(round(getattr(args, "quedan", 30) or 30)))
        elif self.mensaje or self.pregunta:
            sub = limpiar_texto(getattr(args, "sub", ""), 300)
        elif self.cambiar_btn is not None:
            sub = limpiar_texto(getattr(args, "sub", "")) or tema or "Sin proyecto"
        else:
            sub = limpiar_texto(getattr(args, "sub", "")) or (
                ("Tema: " + tema) if tema else "Pulsa Grabar para tomar notas")
        self.sub(self._encajar(f_sub, sub, ancho_sub))
        for w in [self.grabar_btn] + partes:
            w.bind("<Button-1>", lambda e: self.no_terminar() if self.fin else (
                self.si() if self.pregunta else self.grabar()))
            w.bind("<Enter>", lambda e: self._hover(True))
            w.bind("<Leave>", lambda e: self._hover(False))
        self.cerrar_btn.bind("<Button-1>", lambda e: self.cerrar_x())
        self.cerrar_btn.bind("<Enter>", lambda e: self.cerrar_btn.configure(fg=C["texto"]))
        self.cerrar_btn.bind("<Leave>", lambda e: self.cerrar_btn.configure(fg=C["suave"]))
        self.w, self.h = int(ancho * s), int((ALTO + CABECERA_ALTO + (BARRA_FIN if self.fin else 0)) * s)
        l, t, r, b = area_trabajo(root)
        self.x, self.y = posicion(modo, (l, t, r, b), self.w, self.h, s)
        self.area = [l, t, r, b]
        root.geometry(f"{self.w}x{self.h}+{self.x}+{self.y}")

    @staticmethod
    def texto_cuenta(quedan):
        return f"Paro la grabación en {max(0, int(quedan))} s"

    # --- --fin-llamada
    def no_terminar(self):
        if self.enviando or self.resultado:
            return
        self.enviando = True
        self.sub("Seguimos grabando…")
        threading.Thread(target=self._seguir, daemon=True).start()

    def _seguir(self):
        try:
            r = self._pedir("/api/rec/seguir", {"origen": "aviso"})
        except Exception as e:
            msg = f"No se pudo hablar con la app ({e.__class__.__name__})"
            return self.root.after(0, lambda m=msg: self._error(m))
        if r.get("grabando"):
            self.resultado, self.datos = "seguir", {"seguia": bool(r.get("seguia"))}
            self.root.after(0, lambda: self.sub("Sigue grabando", C["ok"]))
            return self.root.after(1200, lambda: self.cerrar("seguir"))
        # el clic llegó tarde: ya se estaba parando
        self.resultado, self.datos = "parada", {"tarde": True}
        self.root.after(0, lambda: self.sub("Ya se ha parado · la transcripción termina sola", C["suave"]))
        self.root.after(2500, lambda: self.cerrar("parada"))

    def tic_fin(self):
        """Cada segundo: la cuenta atrás con lo último que dijo el servidor (se lee en otro hilo). El siguiente tic se
        programa antes de nada: un fallo en este (p. ej. escribir el estado) no para la cuenta atrás para siempre."""
        if self.resultado:
            return
        self.root.after(1000, self.tic_fin)
        if self.quedan is not None and not self.enviando:
            self.sub(self.texto_cuenta(self.quedan))
            if self.l_num is not None:
                self.l_num.configure(text=str(max(0, int(self.quedan))))
            self.barra_a(self.quedan)
            self.quedan = max(0, self.quedan - 1)
            if self.args.estado:  # para las pruebas: cómo va la barra
                self.escribir_estado()

    def barra_a(self, quedan):
        """La barra de la cuenta atrás, llena en proporción a lo que queda (si el servidor dice más que al abrir, esa
        es la cuenta entera)."""
        if self.barra is None:
            return
        self.total = max(self.total, int(quedan))
        self.frac = max(0.0, min(1.0, float(quedan) / self.total))
        self.barra.place_configure(relwidth=self.frac)

    def sondear_fin(self):
        """En un hilo, cada segundo, el estado de la grabación: la cuenta atrás del servidor, o que ya se ha parado
        (se dice y se cierra) o que la llamada sigue (el servidor quitó su aviso: se cierra). Un hilo para todo el
        aviso, no uno por lectura (con uno por segundo, la memoria del proceso crecía ~0,6 MB/s)."""
        import time
        while not self.resultado:
            if self._lectura_fin():
                return
            time.sleep(1.0)

    def _lectura_fin(self):
        """Una lectura de /api/rec/status. True si ya no hay que leer más."""
        try:
            st = self._pedir("/api/rec/status", timeout=2)
            self.fallos = 0
        except Exception:
            self.fallos += 1
            if self.fallos >= 3:
                self.root.after(0, lambda: self.cerrar("sin-servidor"))
                return True
            return False
        fin = st.get("fin_llamada") if isinstance(st.get("fin_llamada"), dict) else None
        if not st.get("recording"):
            if not self.enviando:
                self.resultado = "parada"
                self.root.after(0, lambda: self.sub("Grabación parada · la transcripción termina sola", C["ok"]))
                self.root.after(2500, lambda: self.cerrar("parada"))
            return True
        if fin and fin.get("quedan_s") is not None:
            self.visto_fin = True
            try:
                self.quedan = int(round(float(fin["quedan_s"])))
            except (TypeError, ValueError):
                pass
        elif self.visto_fin and not self.enviando:  # la llamada sigue (o «No terminar» desde la app)
            self.root.after(0, lambda: self.cerrar("cancelada"))
            return True
        return False

    def _encajar(self, font, text, max_px):
        text = " ".join(str(text or "").split())
        if font.measure(text) <= max_px:
            return text
        while len(text) > 1 and font.measure(text + "…") > max_px:
            text = text[:-1].rstrip()
        return text + "…"

    def _hover(self, on):
        bg = C["boton_hover"] if on else C["boton"]
        self.grabar_btn.configure(bg=bg)
        for w in self.grabar_btn.winfo_children():
            w.configure(bg=bg)

    def sub(self, text, color=None):
        self.l_sub.configure(text=text, fg=color or C["suave"])

    # --- acciones
    def _pedir(self, path, body=None, timeout=15):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json", "X-Audios": "1"} if data else {}
        token = read_token()  # el de la sesion que corre (CHULETA_DATOS o %LOCALAPPDATA%\AudiosApp\sesion.token)
        if token:
            headers[TOKEN_HEADER] = token
        req = urllib.request.Request(self.url + path, data=data, method="POST" if data else "GET", headers=headers)
        with local_opener().open(req, timeout=timeout) as r:  # sin proxy; Host: 127.0.0.1:<puerto>, como exige
            return json.load(r)

    def _sin_cambiar(self):
        """Fuera «Cambiar»: lo que dice la línea de abajo ya no es el proyecto (empezando, grabando, un error)."""
        if getattr(self, "cambiar_btn", None) is not None:
            try:
                self.cambiar_btn.pack_forget()
            except Exception:
                pass

    def si(self):
        """--pregunta: el botón dice que sí (la ✕ o el tiempo, que no)."""
        if not self.resultado:
            self.cerrar("si")

    def grabar(self):
        if self.enviando or self.resultado:
            return
        self.enviando = True
        self._sin_cambiar()
        self.sub("Empezando a grabar…")
        threading.Thread(target=self._post, daemon=True).start()

    def elegir(self):
        """«Cambiar»: abre la tarjeta de Grabar de la app con la reunión de ahora, para elegir el proyecto › lista (y lo
        demás) antes de empezar; el aviso se cierra (16/11/2026)."""
        if self.enviando or self.resultado:
            return
        self.enviando = True
        self._sin_cambiar()
        self.sub("Abriendo la tarjeta de grabar…")
        threading.Thread(target=self._elegir, daemon=True).start()

    def _elegir(self):
        ceder_primer_plano()  # antes de pedirla: la ventana de la app sale delante
        try:
            r = self._pedir("/api/rec/elegir", {"origen": "aviso"})
            if r.get("recording"):  # alguien se adelantó (Ctrl+Alt+R): ya no hay nada que elegir
                return self.root.after(0, lambda: self.cerrar("grabando"))
            self.datos = {"tarjeta": r.get("tarjeta")}
            if r.get("abierta") and not r.get("delante"):  # sin ventana propia (Edge) y sin poder traerla: se dice
                self.root.after(0, lambda: self.sub(f"La tarjeta está abierta en {APP_NAME}", C["ok"]))
                return self.root.after(2500, lambda: self.cerrar("elegir"))
            self.root.after(0, lambda: self.cerrar("elegir"))
        except urllib.error.HTTPError as e:
            msg = f"HTTP {e.code}"
            self.root.after(0, lambda m=msg: self._error(m))
        except Exception as e:
            msg = f"No se pudo hablar con la app ({e.__class__.__name__})"
            self.root.after(0, lambda m=msg: self._error(m))

    def _post(self):
        try:
            if self._pedir("/api/rec/status").get("recording"):  # alguien se adelantó (Ctrl+Alt+R): no se toca
                return self.root.after(0, lambda: self.cerrar("grabando"))
            if getattr(self.args, "siguiente", ""):  # «Ya ha empezado «X»»: esa reunión, si sigue siendo la propuesta
                r = self._pedir("/api/rec/siguiente", {"grabar": self.args.siguiente, "origen": "aviso"})
            else:
                r = self._pedir("/api/rec/toggle", {"source": "aviso", "start_only": True,
                                                    "name": self.args.nombre or "", "vocab": self.args.vocab or ""})
            self.root.after(0, lambda: self._ok(r))
        except urllib.error.HTTPError as e:
            try:
                msg = json.load(e).get("error") or f"HTTP {e.code}"
            except Exception:
                msg = f"HTTP {e.code}"
            self.root.after(0, lambda m=msg: self._error(m))
        except Exception as e:
            msg = f"No se pudo hablar con la app ({e.__class__.__name__})"
            self.root.after(0, lambda m=msg: self._error(m))

    def cerrar_x(self):
        """✕. En «Ya ha empezado «X»» es «Ahora no», como en la app: POST /api/rec/siguiente {descartar: true}, y la
        franja de la app tampoco la vuelve a proponer hasta la próxima grabación.
        Antes solo cerraba esta ventana. La ventana se va al momento; la petición, en segundo plano (el servidor, al
        recibirla, cierra también este proceso: el descarte ya está hecho)."""
        if self.resultado or self.enviando or not getattr(self.args, "siguiente", ""):
            return self.cerrar("cerrar")
        self.enviando = self.descartando = True
        try:
            self.root.withdraw()
        except Exception:
            pass
        threading.Thread(target=self._descartar, daemon=True).start()

    def _descartar(self):
        try:
            # origen: quien descarta es este mismo aviso; al descartar, el servidor cierra el aviso de esa propuesta, y
            # así puede saber que no hace falta cerrar al que le está preguntando
            self._pedir("/api/rec/siguiente", {"descartar": True, "origen": "aviso"}, timeout=5)
            self.datos = {"descartada": True}
        except Exception as e:
            self.datos = {"descartada": False, "error": f"No se pudo hablar con la app ({e.__class__.__name__})"}
        self.root.after(0, lambda: self.cerrar("cerrar"))

    def _ok(self, r):
        self._sin_cambiar()
        self.resultado = "grabar"
        self.datos = {"path": r.get("path"), "workstream": r.get("workstream")}
        self.sub("Grabando · Ctrl+Alt+R para parar", C["ok"])
        self.root.after(1200, lambda: self.cerrar("grabar"))

    def _error(self, msg):
        self._sin_cambiar()
        self.resultado, self.datos = "error", {"error": msg}
        self.sub(self._encajar(self.f_sub, limpiar_texto(msg), int(220 * self.s)), C["err"])
        self.root.after(5000, lambda: self.cerrar("error"))

    def sondear(self):
        """Cada 2 s: si ya se graba (Ctrl+Alt+R) o la app se ha cerrado, el aviso sobra."""
        if self.resultado or self.enviando or self.fin:
            return

        def go():
            try:
                rec = self._pedir("/api/rec/status", timeout=2).get("recording")
                self.fallos = 0
                if rec:
                    self.root.after(0, lambda: self.cerrar("grabando"))
            except Exception:
                self.fallos += 1
                if self.fallos >= 2:
                    self.root.after(0, lambda: self.cerrar("sin-servidor"))
        threading.Thread(target=go, daemon=True).start()
        self.root.after(2000, self.sondear)

    def tiempo(self):
        """Pasados los segundos del aviso, se cierra. Pero no con un clic justo antes (Grabar, Cambiar, No terminar o el
        «Ahora no» de la ✕, ya en camino): si se cerrara ahora, el proceso terminaria con la peticion a medias y el
        clic se perderia. La cierra su respuesta (o su error, como mucho a los 15 s de espera + 5)."""
        if self.enviando:
            return
        self.cerrar("tiempo")

    def cerrar(self, resultado):
        if getattr(self, "descartando", False) and resultado != "cerrar":
            return  # el «Ahora no» de la ✕ en camino: ni los 20 s ni el sondeo lo cortan a medias
        if self.resultado is None or resultado == self.resultado:
            self.resultado = resultado
        try:
            self.root.destroy()
        except Exception:
            pass

    def escribir_estado(self):
        """Para las pruebas: dónde está la ventana y sus botones (coordenadas de pantalla)."""
        r = self.root

        def centro(w):
            return [w.winfo_rootx() + w.winfo_width() // 2, w.winfo_rooty() + w.winfo_height() // 2]
        est = {"geometry": [r.winfo_rootx(), r.winfo_rooty(), r.winfo_width(), r.winfo_height()],
               "pedido": [self.x, self.y, self.w, self.h], "area_trabajo": self.area, "escala": self.s,
               "botones": dict({"grabar": centro(self.grabar_btn), "cerrar": centro(self.cerrar_btn)},
                               **({"cambiar": centro(self.cambiar_btn)} if self.cambiar_btn is not None else {}),
                               **({"no_terminar": centro(self.grabar_btn)} if self.fin else {}),
                               **({"si": centro(self.grabar_btn)} if self.pregunta else {})),
               "titulo": self.l_tit.cget("text"), "cabecera": self.l_cab.cget("text"),
               "tema": "claro" if C.get("fondo") == C_CLARO["fondo"] else "oscuro", "pajaro": self.pajaro is not None,
               "activa_antes": self.activa_antes, "activa_despues": ventana_activa(),
               "sub": self.l_sub.cget("text"), **self.info}
        if self.barra is not None:  # --fin-llamada: lo lleno de la barra (0-1) y su alto en px
            est.update(barra=round(getattr(self, "frac", 1.0), 3), barra_alto=self.barra.master.winfo_height())
        tmp = self.args.estado + ".tmp"  # entero o nada: con --fin-llamada se reescribe cada segundo
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(est, f)
        # En Windows, reemplazar un fichero que otro proceso tiene abierto (la prueba leyéndolo) da PermissionError: se
        # reintenta un momento y, si sigue, esta escritura se pierde (la siguiente llega al cabo de 1 s)
        for i in range(10):
            try:
                os.replace(tmp, self.args.estado)
                return
            except PermissionError:
                if i == 9:
                    return
                time.sleep(0.02)

    def run(self):
        a, root = self.args, self.root
        self.datos = {}
        root.update_idletasks()
        ocultar = bool(getattr(a, "ocultar_captura", False))
        # antes de mostrarla: así no se activa al aparecer (ni sale un instante al compartir pantalla)
        self.info = estilo_windows(root, self.x, self.y, ocultar)
        root.deiconify()
        root.update_idletasks()
        self.info = estilo_windows(root, self.x, self.y, ocultar) or self.info  # por si Tk rehízo el marco al mostrarla
        self.info["foco_devuelto"] = devolver_foco(self.activa_antes, self.info.get("hwnd"))
        root.after(max(1, int(a.segundos * 1000)), self.tiempo)
        if self.fin:
            self.quedan = int(round(getattr(a, "quedan", 30) or 30))
            root.after(1000, self.tic_fin)
            threading.Thread(target=self.sondear_fin, daemon=True).start()
        elif not (self.mensaje or self.pregunta):  # un mensaje no depende de la app: sus segundos o la ✕
            root.after(2000, self.sondear)
        if a.auto_grabar_ms:
            root.after(a.auto_grabar_ms, self.no_terminar if self.fin else (self.si if self.pregunta else self.grabar))
        if getattr(a, "auto_elegir_ms", 0):
            root.after(a.auto_elegir_ms, self.elegir)
        if a.estado:
            root.after(400, self.escribir_estado)
        root.mainloop()
        return dict({"resultado": self.resultado or "tiempo"}, **self.datos)


def main(argv=None):
    p = argparse.ArgumentParser(description="Aviso flotante de la app al detectar una llamada")
    p.add_argument("--puerto", type=int, default=8765)
    p.add_argument("--titulo", default="")
    p.add_argument("--app", default="")  # la app de la llamada («Zoom», «el navegador»): el título si no hay reunión
    p.add_argument("--nombre", default="")
    p.add_argument("--vocab", default="")
    p.add_argument("--tema", default="")
    p.add_argument("--segundos", type=float, default=20)
    p.add_argument("--estado", default="")
    p.add_argument("--auto-grabar-ms", dest="auto_grabar_ms", type=int, default=0)
    p.add_argument("--auto-elegir-ms", dest="auto_elegir_ms", type=int, default=0)
    p.add_argument("--ocultar-captura", dest="ocultar_captura", action="store_true")
    p.add_argument("--siguiente", default="")
    p.add_argument("--sub", default="")
    p.add_argument("--fin-llamada", dest="fin_llamada", action="store_true")
    p.add_argument("--mensaje", action="store_true")  # recording.notify: un aviso de Tenca en vez del de Windows
    p.add_argument("--pregunta", action="store_true")  # apagado.ask_yes_no: Sí (--boton) o No (la ✕ o el tiempo)
    p.add_argument("--boton", default="")
    p.add_argument("--quedan", type=float, default=30)
    p.add_argument("--aspecto", choices=("claro", "oscuro", "windows"), default="windows")  # claro u oscuro
    args = p.parse_args(argv)
    usar_tema(tema_windows() if args.aspecto == "windows" else args.aspecto)
    dpi_aware()
    activa = ventana_activa()  # antes de que exista nuestra ventana
    try:
        aviso = Aviso(args, activa)
    except Exception as e:  # sin tkinter o sin escritorio: se dice y se sale sin ruido
        print(json.dumps({"resultado": "error", "error": f"{e.__class__.__name__}: {e}"}), flush=True)
        return 2
    print(json.dumps(aviso.run(), ensure_ascii=True), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
