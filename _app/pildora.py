# -*- coding: utf-8 -*-
"""La píldora flotante mientras se graba: una pastilla pequeña, siempre encima, con el pájaro de Tenca, un punto rojo
y unas barras que se mueven con el sonido. Al pasar el ratón enseña el tiempo de grabación; un clic abre Tenca y la
trae delante; arrastrándola se mueve (y se recuerda dónde, en pildora.json de la carpeta de datos). Así se sabe que
se está grabando sin tener la ventana de Tenca a la vista.

  - Un proceso aparte, como los avisos flotantes (aviso.py), que lanza la app al empezar cualquier grabación
    (Lanzador, abajo). Este fichero es la de Windows (Tk); la de macOS es mac_pildora.py (AppKit), con la misma lógica
    de las funciones puras de aquí.
  - No roba el foco: WS_EX_NOACTIVATE + WS_EX_TOOLWINDOW + WS_EX_TOPMOST y, si Tk se lo queda al mostrarla, se
    devuelve a la ventana que lo tenía (aviso.estilo_windows y aviso.devolver_foco). Un clic tampoco la activa.
  - Con --ocultar-captura (el ajuste «Al compartir pantalla», como la ventana y los avisos) no sale en lo que ven los
    demás: WDA_EXCLUDEFROMCAPTURE. Si el ajuste cambia mientras se graba, se aplica al momento (lo dice
    /api/rec/status → pildora.ocultar, y el tema en pildora.aspecto).
  - Sondea /api/rec/status cada SONDEO_S (con el token de la sesión, sin proxy) y se va sola cuando ya no se graba o
    si la app deja de contestar SIN_SERVIDOR_S.

    python pildora.py --puerto 8765 [--datos CARPETA] [--aspecto claro|oscuro|windows] [--ocultar-captura]
                      [--estado fichero.json] [--auto-hover-ms N] [--auto-clic-ms N] [--auto-arrastre-ms N]
                      (los tres últimos y --estado, para las pruebas)

Al salir escribe una línea JSON en stdout: {"resultado": "parada" | "sin-servidor" | "error", "clics": N, ...}.
"""
import argparse
import json
import math
import os
import subprocess
import sys
import threading
import time
import urllib.request

from common import APP_NAME, TOKEN_HEADER, data_dir_default, local_opener, read_token

WINDOWS = sys.platform == "win32"
MAC = sys.platform == "darwin"
# px a 96 ppp (puntos en macOS); se escalan con el monitor. Al pasar el ratón crece lo que ocupa el tiempo
ANCHO, ALTO = 84, 34
ANCHO_TIEMPO = 56  # «1:02:03» con su margen
N_BARRAS = 5
BARRA_W, BARRA_HUECO, BARRA_MAX, BARRA_MIN = 3, 3, 16, 3
MARGEN = 24  # del borde derecho: deja libre la barra de desplazamiento de una ventana maximizada (17 px)
SONDEO_S = 0.25  # /api/rec/status: como la interfaz mientras graba (0,3 s)
PINTAR_MS = 60  # las barras, unas 16 veces por segundo
SIN_SERVIDOR_S = 3.0  # la app no contesta en este tiempo: se ha cerrado (o colgado) y la píldora sobra
UMBRAL_CLIC = 4  # px: moverse menos que esto entre pulsar y soltar es un clic; más, arrastrarla
# la forma de las barras: más altas en el centro, como un ecualizador
PERFIL = (0.55, 0.85, 1.0, 0.8, 0.5)
POSICION = "pildora.json"
TITULO = f"{APP_NAME} está grabando · clic para abrir"


# ---------------------------------------------------------------- lógica pura (también la usa mac_pildora.py)

def nivel_de(st):
    """0-1: lo que suena ahora (el más alto del micro y del audio del ordenador, en dB como los medidores de la app:
    -60 dB o menos es 0 y 0 dB es 1). El micro silenciado en Tenca no cuenta."""
    if not isinstance(st, dict):
        return 0.0
    dbs = []
    for k in ("mic", "sys"):
        if k == "mic" and st.get("mic_muted"):
            continue
        d = st.get(k)
        db = d.get("db") if isinstance(d, dict) else None
        if isinstance(db, (int, float)) and not isinstance(db, bool) and math.isfinite(db):
            dbs.append(float(db))
    if not dbs:
        return 0.0
    return max(0.0, min(1.0, (max(dbs) + 60.0) / 60.0))


def suavizar(antes, ahora, sube=0.6, baja=0.2):
    """Sube rápido y baja despacio (como un vúmetro): las barras no tiemblan entre un sondeo y el siguiente."""
    k = sube if ahora > antes else baja
    return antes + (ahora - antes) * k


def barras(nivel, t):
    """Alto de cada barra (0-1, con un mínimo para que en silencio se vea una fila de puntos), del nivel y de un
    vaivén suave con el tiempo `t` (s), distinto en cada barra: con sonido parecen vivas, en silencio se quedan
    quietas."""
    nivel = max(0.0, min(1.0, float(nivel or 0.0)))
    minimo = BARRA_MIN / BARRA_MAX
    out = []
    for i, p in enumerate(PERFIL[:N_BARRAS]):
        vaiven = 0.7 + 0.3 * math.sin(t * (5.0 + 1.7 * i) + i * 1.3)
        out.append(round(minimo + (1.0 - minimo) * nivel * p * vaiven, 3))
    return out


def segundos_de(st, ahora=None):
    """Segundos de grabación: desde `started` (la hora del servidor, en este mismo equipo) para que el reloj avance
    entre sondeos; si no viene, `t` (lo escrito)."""
    if not isinstance(st, dict):
        return 0
    ini = st.get("started")
    if isinstance(ini, (int, float)) and not isinstance(ini, bool) and ini > 0:
        return max(0, int((time.time() if ahora is None else ahora) - ini))
    t = st.get("t")
    return max(0, int(t)) if isinstance(t, (int, float)) and not isinstance(t, bool) else 0


def fmt_tiempo(s):
    """0:07, 12:34 o 1:02:03."""
    s = max(0, int(s or 0))
    h, m, seg = s // 3600, s % 3600 // 60, s % 60
    return f"{h}:{m:02d}:{seg:02d}" if h else f"{m}:{seg:02d}"


def posicion_de_serie(area, w, h, margen=MARGEN):
    """(x, y) de serie dentro del área de trabajo (izquierda, arriba, derecha, abajo; y hacia abajo): pegada al borde
    derecho y a un tercio de la altura. Abajo en el centro salen los avisos de llamada y de fin de llamada, arriba a la
    derecha están los botones de cerrar de una ventana maximizada (y en macOS las notificaciones) y abajo a la derecha
    las notificaciones de Windows: ahí no tapa nada de eso."""
    izq, arr, der, aba = area
    x = der - w - margen
    y = arr + (aba - arr) // 3 - h // 2
    return encajar(x, y, w, h, area)


def encajar(x, y, w, h, area):
    """La ventana entera dentro del área de trabajo (otro monitor, una resolución distinta a la de la última vez)."""
    izq, arr, der, aba = area
    x = max(izq, min(int(x), der - w))
    y = max(arr, min(int(y), aba - h))
    return x, y


def es_clic(dx, dy, umbral=UMBRAL_CLIC):
    """Pulsar y soltar casi en el mismo sitio es un clic; si no, se ha arrastrado."""
    return abs(dx) < umbral and abs(dy) < umbral


def x_al_crecer(x, w, w2, area):
    """Al pasar el ratón la píldora pasa de `w` a `w2` de ancho: si está en la mitad derecha crece hacia la izquierda
    (el borde que toca la pantalla se queda donde estaba); si no, hacia la derecha. Siempre dentro del área."""
    izq, _, der, _ = area
    nx = x - (w2 - w) if x + w / 2 > (izq + der) / 2 else x
    return max(izq, min(int(nx), der - w2))


def leer_posicion(carpeta):
    """(x, y) donde se dejó la última vez, o None."""
    try:
        with open(os.path.join(carpeta, POSICION), encoding="utf-8") as f:
            d = json.load(f)
        x, y = d.get("x"), d.get("y")
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (x, y)):
            return int(x), int(y)
    except (OSError, ValueError, AttributeError):
        pass
    return None


def guardar_posicion(carpeta, x, y):
    try:
        tmp = os.path.join(carpeta, POSICION + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"x": int(x), "y": int(y)}, f)
        os.replace(tmp, os.path.join(carpeta, POSICION))
        return True
    except OSError:
        return False


class Sondeo:
    """/api/rec/status en un hilo aparte (la ventana no espera a la red): el último estado y cuándo contestó la app.
    El hilo de la ventana solo lee estos atributos."""

    def __init__(self, puerto, datos, cada=SONDEO_S):
        self.url, self.datos, self.cada = f"http://127.0.0.1:{puerto}", datos, cada
        self.st, self.ok_at, self.vivo = None, time.monotonic(), True

    def pedir(self, path, body=None, timeout=3):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json", "X-Audios": "1"} if data else {}
        token = read_token(self.datos)
        if token:
            headers[TOKEN_HEADER] = token
        req = urllib.request.Request(self.url + path, data=data, method="POST" if data else "GET", headers=headers)
        with local_opener().open(req, timeout=timeout) as r:  # sin proxy: Host 127.0.0.1:<puerto>
            return json.load(r)

    def bucle(self):
        while self.vivo:
            try:
                st = self.pedir("/api/rec/status", timeout=2)
                if isinstance(st, dict):
                    self.st, self.ok_at = st, time.monotonic()
            except Exception:
                pass
            time.sleep(self.cada)

    def empezar(self):
        threading.Thread(target=self.bucle, daemon=True, name="pildora-sondeo").start()

    def fin(self):
        """None mientras se graba; si no, por qué se va: "parada" o "sin-servidor"."""
        if self.st is not None and self.st.get("recording") is False:
            return "parada"
        if time.monotonic() - self.ok_at > SIN_SERVIDOR_S:
            return "sin-servidor"
        return None

    def abrir_tenca(self):
        """El clic: la ventana de Tenca, delante (POST /api/mostrar, como el acceso directo con la app abierta)."""
        def go():
            try:
                self.pedir("/api/mostrar", {"origen": "pildora"}, timeout=10)
            except Exception:
                pass
        threading.Thread(target=go, daemon=True, name="pildora-abrir").start()


def ajustes_vivos(st):
    """(ocultar, aspecto) que manda la app con el estado mientras se graba; (None, None) si no los manda."""
    p = st.get("pildora") if isinstance(st, dict) else None
    if not isinstance(p, dict):
        return None, None
    o = p.get("ocultar")
    a = p.get("aspecto")
    return (o if isinstance(o, bool) else None), (a if a in ("claro", "oscuro", "windows") else None)


# ---------------------------------------------------------------- el lanzador (en el proceso de la app)

def disponible():
    """Este Python puede enseñar la píldora: AppKit en macOS, tkinter en los demás. Se mira con find_spec, sin
    cargarlos."""
    import importlib.util
    try:
        return importlib.util.find_spec("AppKit" if MAC else "tkinter") is not None
    except (ImportError, ValueError):
        return False


class Lanzador:
    """Una píldora a la vez: abrir() al empezar a grabar (si ya hay una viva, no se lanza otra), cerrar() al parar y
    al cerrar Tenca. Si nadie la cierra, se va sola al ver que ya no se graba o que la app no contesta."""

    def __init__(self):
        self.proc, self.lock = None, threading.Lock()

    def viva(self):
        p = self.proc
        return p is not None and p.poll() is None

    def comando(self, puerto, app_dir, datos, aspecto="windows", ocultar=True, python=None):
        guion = "mac_pildora.py" if MAC else "pildora.py"
        return ([python or sys.executable, os.path.join(app_dir, guion), "--puerto", str(puerto), f"--datos={datos}",
                 f"--aspecto={aspecto if aspecto in ('claro', 'oscuro') else 'windows'}"]
                + (["--ocultar-captura"] if ocultar else []) + ["--pid-app", str(os.getpid())])

    def abrir(self, puerto, app_dir, datos, aspecto="windows", ocultar=True, python=None, creationflags=0):
        """True si queda una píldora viva (la de antes o una nueva)."""
        with self.lock:
            if self.viva():
                return True
            try:
                self.proc = subprocess.Popen(
                    self.comando(puerto, app_dir, datos, aspecto, ocultar, python), cwd=app_dir,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=creationflags)
                return True
            except (OSError, ValueError):
                self.proc = None
                return False

    def cerrar(self):
        with self.lock:
            p, self.proc = self.proc, None
        if p is not None and p.poll() is None:
            try:
                p.terminate()
            except OSError:
                pass


# ---------------------------------------------------------------- la ventana (Windows y, sin AppKit, Linux)

class Pildora:
    def __init__(self, args, activa_antes=0):
        import tkinter as tk
        import tkinter.font as tkfont
        import aviso
        self.args, self.tk, self.av = args, tk, aviso
        self.datos = args.datos or data_dir_default()
        self.sondeo = Sondeo(args.puerto, self.datos)
        self.activa_antes, self.info, self.clics, self.arrastres = activa_antes, {}, 0, 0
        self.nivel, self.hover, self.pulsado, self.movida = 0.0, False, None, False
        self.ocultar, self.aspecto = bool(args.ocultar_captura), args.aspecto
        self.resultado = None
        root = self.root = tk.Tk()
        root.withdraw()
        root.title(TITULO)
        try:
            root.iconbitmap(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "tenca.ico"))
        except Exception:
            pass
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        s = self.s = max(1.0, root.winfo_fpixels("1i") / 96.0)
        self.w0, self.h = int(ANCHO * s), int(ALTO * s)
        self.w1 = self.w0 + int(ANCHO_TIEMPO * s)
        self.w = self.w0
        self.area = aviso.area_trabajo(root)
        guardada = leer_posicion(self.datos)
        self.x, self.y = (encajar(*guardada, self.w0, self.h, self.area) if guardada
                          else posicion_de_serie(self.area, self.w0, self.h, int(MARGEN * s)))
        fams = set(tkfont.families())
        fam = "Segoe UI Semibold" if "Segoe UI Semibold" in fams else (
            "Segoe UI" if "Segoe UI" in fams else tkfont.nametofont("TkDefaultFont").actual("family"))
        self.f_t = tkfont.Font(family=fam, size=10, weight="bold" if fam != "Segoe UI Semibold" else "normal")
        self.colores()
        root.configure(bg=self.c["borde"])
        cv = self.cv = tk.Canvas(root, width=self.w0 - 2, height=self.h - 2, bg=self.c["fondo"], highlightthickness=0,
                                 bd=0, cursor="hand2")
        cv.pack(fill="both", expand=True, padx=1, pady=1)
        self.logo = None
        cx = int(12 * s)
        try:
            img = tk.PhotoImage(file=os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "tenca.png"))
            self.logo = img.subsample(max(1, int(round(img.width() / (18 * s)))))
            cv.create_image(cx, (self.h - 2) // 2, image=self.logo, anchor="w")
            cx += self.logo.width()
        except Exception:
            cx += int(18 * s)
        r = max(2, int(3 * s))  # el punto rojo de «grabando», en la esquina del pájaro
        self.punto = cv.create_oval(cx - r, int(7 * s) - r, cx + r, int(7 * s) + r, fill=self.c["rojo"], width=0)
        self.bx = cx + int(9 * s)
        self.ids = [cv.create_rectangle(0, 0, 0, 0, fill=self.c["boton"], width=0) for _ in range(N_BARRAS)]
        self.alturas = barras(0.0, 0.0)
        self.t_id = cv.create_text(self.bx + int((N_BARRAS * (BARRA_W + BARRA_HUECO) + 6) * s), (self.h - 2) // 2,
                                   text="", anchor="w", fill=self.c["texto"], font=self.f_t, state="hidden")
        # en el marco y en el lienzo (Tk manda Enter y Leave al pasar de uno a otro): cuenta dónde está el puntero
        root.bind("<Enter>", self.puntero)
        root.bind("<Leave>", self.puntero)
        cv.bind("<ButtonPress-1>", self.pulsar)
        cv.bind("<B1-Motion>", self.mover)
        cv.bind("<ButtonRelease-1>", self.soltar)

    def colores(self):
        tema = self.av.tema_windows() if self.aspecto == "windows" else self.aspecto
        self.tema = "claro" if tema == "claro" else "oscuro"
        self.c = dict(self.av.C_CLARO if self.tema == "claro" else self.av.C_OSCURO)

    def repintar_tema(self):
        self.colores()
        self.root.configure(bg=self.c["borde"])
        self.cv.configure(bg=self.c["fondo"])
        self.cv.itemconfigure(self.punto, fill=self.c["rojo"])
        self.cv.itemconfigure(self.t_id, fill=self.c["texto"])

    # --- ratón
    def puntero(self, e=None):
        r = self.root
        px, py = r.winfo_pointerxy()
        x, y = r.winfo_rootx(), r.winfo_rooty()
        self.ver_tiempo(x <= px < x + r.winfo_width() and y <= py < y + r.winfo_height())

    def ver_tiempo(self, si):
        if si == self.hover or self.pulsado is not None:
            return
        self.hover = si
        w2 = self.w1 if si else self.w0
        self.x = x_al_crecer(self.x, self.w, w2, self.area)
        self.w = w2
        self.root.geometry(f"{self.w}x{self.h}+{self.x}+{self.y}")
        self.cv.itemconfigure(self.t_id, state="normal" if si else "hidden")
        self.pintar_tiempo()

    def pulsar(self, e):
        self.pulsado = (e.x_root, e.y_root, self.x, self.y)
        self.movida = False

    def mover(self, e):
        if self.pulsado is None:
            return
        x0, y0, wx, wy = self.pulsado
        dx, dy = e.x_root - x0, e.y_root - y0
        if not self.movida and es_clic(dx, dy, UMBRAL_CLIC * self.s):
            return
        self.movida = True
        self.x, self.y = encajar(wx + dx, wy + dy, self.w, self.h, self.area)
        self.root.geometry(f"+{self.x}+{self.y}")

    def soltar(self, e):
        if self.pulsado is None:
            return
        self.pulsado = None
        if self.movida:
            self.arrastres += 1
            # se guarda donde quedaría sin el tiempo (el ancho de siempre), para la próxima grabación
            guardar_posicion(self.datos, x_al_crecer(self.x, self.w, self.w0, self.area), self.y)
            return
        self.abrir()

    def abrir(self):
        self.clics += 1
        self.av.ceder_primer_plano()  # la app puede ponerse delante (si no, parpadea en la barra de tareas)
        self.sondeo.abrir_tenca()

    # --- lo que se ve
    def pintar_tiempo(self):
        if self.hover:
            self.cv.itemconfigure(self.t_id, text=fmt_tiempo(segundos_de(self.sondeo.st)))

    def tic(self):
        fin = self.sondeo.fin()
        if fin:
            return self.cerrar(fin)
        st = self.sondeo.st
        ocultar, aspecto = ajustes_vivos(st)
        if ocultar is not None and ocultar != self.ocultar:
            self.ocultar = ocultar
            self.aplicar_ocultar()
        if aspecto is not None and aspecto != self.aspecto:
            self.aspecto = aspecto
            self.repintar_tema()
        self.nivel = suavizar(self.nivel, nivel_de(st))
        self.alturas = barras(self.nivel, time.monotonic())
        s, hc = self.s, (self.h - 2) / 2.0
        silencio = self.nivel < 0.02
        for i, (rid, a) in enumerate(zip(self.ids, self.alturas)):
            x = self.bx + int(i * (BARRA_W + BARRA_HUECO) * s)
            alto = max(BARRA_MIN * s, a * BARRA_MAX * s)
            self.cv.coords(rid, x, hc - alto / 2, x + BARRA_W * s, hc + alto / 2)
            self.cv.itemconfigure(rid, fill=self.c["suave" if silencio else "boton"])
        self.pintar_tiempo()
        self.root.after(PINTAR_MS, self.tic)

    def aplicar_ocultar(self):
        hwnd = self.info.get("hwnd")
        if not (WINDOWS and hwnd):
            return
        try:
            import window
            if window.capture_support()[0]:
                window.set_display_affinity(hwnd, self.ocultar)
                self.info["afinidad"] = window.get_display_affinity(hwnd)
        except Exception:
            pass

    def cerrar(self, resultado):
        self.resultado = self.resultado or resultado
        self.sondeo.vivo = False
        try:
            self.root.destroy()
        except Exception:
            pass

    def estado(self):
        r = self.root
        try:
            top = bool(int(r.attributes("-topmost")))
        except Exception:
            top = None
        ex = self.info.get("exstyle") or 0
        return {"geometry": [r.winfo_rootx(), r.winfo_rooty(), r.winfo_width(), r.winfo_height()],
                "pedido": [self.x, self.y, self.w, self.h], "area_trabajo": list(self.area), "escala": self.s,
                "visible": bool(r.winfo_viewable()), "topmost": top,
                "noactivate": bool(ex & 0x08000000), "toolwindow": bool(ex & 0x80), "exstyle_topmost": bool(ex & 0x8),
                "afinidad": self.info.get("afinidad"), "ocultar": self.ocultar, "hwnd": self.info.get("hwnd"),
                "activa_antes": self.activa_antes, "activa_despues": self.av.ventana_activa(),
                "foco_devuelto": self.info.get("foco_devuelto"), "barras": list(self.alturas),
                "nivel": round(self.nivel, 3), "tiempo_visible": self.hover,
                "tiempo": self.cv.itemcget(self.t_id, "text") if self.hover else "", "tema": self.tema,
                "logo": self.logo is not None, "clics": self.clics, "arrastres": self.arrastres,
                "titulo": r.title()}

    def escribir_estado(self):
        if self.resultado:
            return
        try:
            tmp = self.args.estado + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.estado(), f, ensure_ascii=False)
            for i in range(10):  # Windows: la prueba puede tenerlo abierto un instante
                try:
                    os.replace(tmp, self.args.estado)
                    break
                except PermissionError:
                    time.sleep(0.02)
        except Exception:
            pass
        self.root.after(300, self.escribir_estado)

    # --- pruebas: el ratón de verdad, por los eventos de Tk
    def _auto_clic(self):
        x, y = self.cv.winfo_rootx() + 10, self.cv.winfo_rooty() + 10
        self.cv.event_generate("<ButtonPress-1>", x=10, y=10, rootx=x, rooty=y)
        self.cv.event_generate("<ButtonRelease-1>", x=10, y=10, rootx=x, rooty=y)

    def _auto_arrastre(self):
        x, y = self.cv.winfo_rootx() + 10, self.cv.winfo_rooty() + 10
        d = int(40 * self.s)
        self.cv.event_generate("<ButtonPress-1>", x=10, y=10, rootx=x, rooty=y)
        self.cv.event_generate("<B1-Motion>", x=10 - d, y=10 + d, rootx=x - d, rooty=y + d)
        self.cv.event_generate("<ButtonRelease-1>", x=10 - d, y=10 + d, rootx=x - d, rooty=y + d)

    def run(self):
        a, root = self.args, self.root
        root.geometry(f"{self.w}x{self.h}+{self.x}+{self.y}")
        root.update_idletasks()
        # antes de mostrarla: así no se activa al aparecer ni sale un instante al compartir pantalla
        self.info = self.av.estilo_windows(root, self.x, self.y, self.ocultar)
        root.deiconify()
        root.update_idletasks()
        self.info = self.av.estilo_windows(root, self.x, self.y, self.ocultar) or self.info
        if not self.ocultar:  # sin ocultar, estilo_windows no toca la afinidad: se fija y se lee (WDA_NONE), como al
            self.aplicar_ocultar()  # cambiar el ajuste mientras se graba
        self.info["foco_devuelto"] = self.av.devolver_foco(self.activa_antes, self.info.get("hwnd"))
        self.sondeo.empezar()
        root.after(PINTAR_MS, self.tic)
        if a.auto_hover_ms:
            root.after(a.auto_hover_ms, lambda: self.ver_tiempo(True))
        if a.auto_clic_ms:
            root.after(a.auto_clic_ms, self._auto_clic)
        if a.auto_arrastre_ms:
            root.after(a.auto_arrastre_ms, self._auto_arrastre)
        if a.estado:
            root.after(300, self.escribir_estado)
        root.mainloop()
        return {"resultado": self.resultado or "parada", "clics": self.clics, "arrastres": self.arrastres}


def argumentos():
    p = argparse.ArgumentParser(description=f"Píldora flotante de {APP_NAME} mientras se graba")
    p.add_argument("--puerto", type=int, default=8765)
    p.add_argument("--datos", default="")
    p.add_argument("--aspecto", choices=("claro", "oscuro", "windows"), default="windows")
    p.add_argument("--ocultar-captura", dest="ocultar_captura", action="store_true")
    p.add_argument("--pid-app", dest="pid_app", type=int, default=0)  # la app (macOS: a quien ceder el primer plano)
    p.add_argument("--estado", default="")
    p.add_argument("--auto-hover-ms", dest="auto_hover_ms", type=int, default=0)
    p.add_argument("--auto-clic-ms", dest="auto_clic_ms", type=int, default=0)
    p.add_argument("--auto-arrastre-ms", dest="auto_arrastre_ms", type=int, default=0)
    p.add_argument("--captura", action="append")  # macOS, pruebas: la píldora a PNG (se puede repetir)
    return p


def main(argv=None):
    args, _ = argumentos().parse_known_args(argv)
    import aviso
    aviso.dpi_aware()
    activa = aviso.ventana_activa()  # antes de que exista la nuestra
    try:
        p = Pildora(args, activa)
    except Exception as e:  # sin tkinter o sin escritorio: se dice y se sale sin ruido
        print(json.dumps({"resultado": "error", "error": f"{e.__class__.__name__}: {e}"}), flush=True)
        return 2
    print(json.dumps(p.run(), ensure_ascii=True), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
