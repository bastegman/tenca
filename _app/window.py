# -*- coding: utf-8 -*-
"""Ventana propia de la app (pywebview sobre WebView2, el motor de Edge que trae Windows 10/11) en vez de abrir
`msedge --app=`: la barra de tareas ve un proceso nuestro, con nuestro icono y nuestro AppUserModelID, y no una
ventana mas de Edge. Si pywebview no esta instalado o no puede crear la ventana, server.py abre Edge como siempre.

  - pywebview exige el hilo principal: server.py mueve el servidor HTTP a un hilo y bloquea aqui en run().
  - Cerrar la ventana la OCULTA: el servidor sigue (Ctrl+Alt+R y las grabaciones en curso siguen funcionando) y el
    acceso directo, si el servidor ya responde, pide POST /api/mostrar para volver a ensenarla.
  - Apagar de verdad: Ajustes > Apagar (POST /api/apagar), que llama a destroy().
  - Si quien cierra es Windows (apagar, reiniciar o cerrar la sesion) se deja cerrar y la app se apaga limpia
    (server.shutdown): ocultar ahi es lo que hacia que Windows dijera que la app impide apagar.
  - Sin el runtime de WebView2, pywebview usaria MSHTML (el motor de Internet Explorer): run() no abre la ventana y
    server.py abre Edge.
  - Con icono en la bandeja (bandeja.py; solo con la ventana propia): cerrar la oculta sin preguntar a la pagina y, la
    primera vez, un globo en el icono dice que sigue ahi; Salir del menu del icono (o Ajustes > Apagar) apaga. Si el
    icono no se puede poner, todo sigue como antes (el aviso de la pagina).
  - Desde que se crea Window hasta que la ventana se ensena (evento shown) esta «en camino» (pending): en un PC lento
    son decenas de segundos y el usuario vuelve a pulsar el acceso directo. Si en ese rato otra copia pide
    /api/mostrar, no se abre Edge (la doble apertura del 02/11/2026): la ventana sale sola y se trae al frente.
  - Arranque con Windows (04/12/2026): el acceso directo de la carpeta Inicio pasa --oculta (inicio_windows.py) y la
    ventana se crea oculta (hidden de pywebview): la app queda en la bandeja hasta que se abre a mano (icono, menu
    Inicio, ABRIR TENCA.bat) o la abre ella misma (avisos del directo, fin de llamada...), que pasan por show() como
    tras cerrar con la X. Sin icono en la bandeja sale minimizada en la barra de tareas: nunca invisible del todo.
  - Tamano (04/12/2026): la primera vez, el 85 % del area de trabajo del monitor (sin la barra de tareas), con tope de
    1500×920 y minimo de 900×600 en px logicos, centrada; si el area es menor que el minimo, el minimo baja y se
    maximiza. Al ocultar o apagar se guarda en DATA_DIR\\ventana.json y la siguiente vez se restaura si sigue cabiendo
    entera en algun monitor con el mismo DPI (si no, otra vez el calculo). Se aplica en before_show, sobre la Form.
  - Ocultarse al compartir pantalla (como otras apps de notas): SetWindowDisplayAffinity con WDA_EXCLUDEFROMCAPTURE en
    la ventana de nivel superior, que tapa tambien lo que pinta WebView2 dentro (comprobado con capturas en
    windows-real).
    Teams, Zoom y las capturas de pantalla ven lo que hay detras; el usuario la sigue viendo. Ajuste
    «ocultar_al_compartir» (por defecto, si), que se aplica al momento. Necesita Windows 10 2004 (build 19041) o
    posterior: en uno anterior Windows la pintaria en negro (WDA_MONITOR), asi que no se aplica y se dice.
"""
import json
import os
import sys
import threading
import time

from common import APP_ID, APP_NAME, WINDOWS, log, log_exc

MAC = sys.platform == "darwin"  # la barra de menus (mac_ventana) hace de bandeja
_ICONS = []  # HICON cargados con LoadImage: vivos mientras dure el proceso (Windows no los copia)


def set_app_id():
    """AppUserModelID del proceso, ANTES de crear ninguna ventana: asi la barra de tareas agrupa y ancla la app como
    algo propio (la misma cadena va en el acceso directo). Devuelve True si Windows lo acepto."""
    if not WINDOWS:
        return False
    try:
        import ctypes
        return ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p(APP_ID)) == 0
    except Exception:
        return False


def import_webview():
    """El modulo pywebview, o None si no esta. En Windows, pythonnet debe cargar .NET Framework (netfx), que es el
    que trae WinForms: si otro programa dejo PYTHONNET_RUNTIME=coreclr la ventana no se podria crear."""
    try:
        if WINDOWS:
            try:
                import pythonnet
                pythonnet.load("netfx")
            except Exception:
                pass
        import webview
        return webview
    except Exception:
        return None


def set_window_icons(hwnd, ico_path):
    """Icono grande (256, Windows lo reduce con calidad para la barra de tareas y Alt+Tab) y pequeno (16, barra de
    titulo) desde el .ico, por WM_SETICON y en la clase de la ventana. Solo Windows."""
    if not WINDOWS or not hwnd or not os.path.isfile(ico_path):
        return False
    try:
        import ctypes
        user32 = ctypes.windll.user32
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_uint]
        user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_void_p]
        set_class_long = getattr(user32, "SetClassLongPtrW", None) or user32.SetClassLongW  # Python de 32 bits
        set_class_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        ok = False
        for which, size, gclp in ((1, 256, -14), (0, 16, -34)):  # ICON_BIG/GCLP_HICON, ICON_SMALL/GCLP_HICONSM
            h = user32.LoadImageW(None, ico_path, 1, size, size, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
            if h:
                _ICONS.append(h)
                user32.SendMessageW(hwnd, 0x80, which, h)  # WM_SETICON
                set_class_long(hwnd, gclp, h)
                ok = True
        return ok
    except Exception:
        log_exc()
        return False


WDA_NONE, WDA_EXCLUDEFROMCAPTURE = 0x0, 0x11
CAPTURE_MIN_BUILD = 19041  # Windows 10 version 2004: antes, WDA_EXCLUDEFROMCAPTURE se comporta como WDA_MONITOR


def windows_build():
    try:
        return int(sys.getwindowsversion().build)
    except Exception:
        return 0


def capture_support(build=None, windows=None):
    """(soportado, motivo): si esta ventana se puede ocultar al compartir pantalla en este Windows."""
    if not (WINDOWS if windows is None else windows):
        return False, "Solo en Windows."
    build = windows_build() if build is None else build
    if build < CAPTURE_MIN_BUILD:
        return False, (f"Este Windows no lo admite (hace falta Windows 10 versión 2004 o posterior; este es el build "
                       f"{build}).")
    return True, None


def _user32():
    import ctypes
    from ctypes import wintypes
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    u.SetWindowDisplayAffinity.restype = wintypes.BOOL
    u.GetWindowDisplayAffinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u.GetWindowDisplayAffinity.restype = wintypes.BOOL
    return u


def set_display_affinity(hwnd, on):
    """Pone (on) o quita la marca de «no capturar» en una ventana de nivel superior de este proceso. Devuelve (ok,
    codigo de error de Windows)."""
    import ctypes
    ok = bool(_user32().SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE if on else WDA_NONE))
    return ok, (0 if ok else ctypes.get_last_error())


def get_display_affinity(hwnd):
    """La marca que tiene la ventana (0 ninguna, 0x11 no capturar) o None si Windows no contesta."""
    import ctypes
    from ctypes import wintypes
    v = wintypes.DWORD()
    return int(v.value) if _user32().GetWindowDisplayAffinity(hwnd, ctypes.byref(v)) else None


# --- la barra de título y el tema de Tenca (la barra, del mismo color que la
# página). pywebview (WinForms) pone la barra según el modo de las apps de
# Windows al crear la ventana y cada vez que cambia una preferencia del sistema (UserPreferenceChanged); con «Claro» u
# «Oscuro» en Ajustes › Aspecto la página cambiaba y la barra no. DWMWA_USE_IMMERSIVE_DARK_MODE: 20 desde Windows 10
# 20H1 (build 18985); 19 en los de antes
DWMWA_USE_IMMERSIVE_DARK_MODE, DWMWA_DARK_ANTES_20H1, BUILD_20H1 = 20, 19, 18985


def system_dark():
    """True si Windows tiene las apps en oscuro (AppsUseLightTheme = 0), False en claro, None si no se sabe."""
    if not WINDOWS:
        return None
    try:
        import winreg
        clave = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, clave) as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except (OSError, ValueError, IndexError):
        return None


def title_dark_for(tema):
    """Lo que tiene que llevar la barra con ese tema: True oscura, False clara, None si no se sabe (Como Windows y sin
    poder leer el modo de Windows: se deja como la ponga pywebview)."""
    return {"oscuro": True, "claro": False}.get(tema, system_dark() if tema in (None, "", "windows") else None)


def _dwm_attr(build=None):
    return DWMWA_USE_IMMERSIVE_DARK_MODE if (windows_build() if build is None else build) >= BUILD_20H1 \
        else DWMWA_DARK_ANTES_20H1


def set_dark_title(hwnd, dark):
    """La barra de título de la ventana oscura (dark) o clara, y que se repinte ya (si no, hasta que gana o pierde el
    foco). Devuelve (ok, HRESULT)."""
    import ctypes
    from ctypes import wintypes
    dwm = ctypes.WinDLL("dwmapi")
    dwm.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    dwm.DwmSetWindowAttribute.restype = ctypes.c_long
    v = ctypes.c_int(1 if dark else 0)
    hr = int(dwm.DwmSetWindowAttribute(hwnd, _dwm_attr(), ctypes.byref(v), ctypes.sizeof(v)))
    if hr == 0:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, wintypes.UINT]
        u.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x37)  # NOSIZE | NOMOVE | NOZORDER | NOACTIVATE | FRAMECHANGED
    return hr == 0, hr


def get_dark_title(hwnd):
    """True/False según lo que tiene la barra ahora, o None si Windows no contesta."""
    import ctypes
    from ctypes import wintypes
    dwm = ctypes.WinDLL("dwmapi")
    dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    dwm.DwmGetWindowAttribute.restype = ctypes.c_long
    v = ctypes.c_int(0)
    return bool(v.value) if dwm.DwmGetWindowAttribute(hwnd, _dwm_attr(), ctypes.byref(v), ctypes.sizeof(v)) == 0 \
        else None


# --- el tamano de la ventana (04/12/2026: «el tamaño de la pantalla suele estar mal, que sea responsive»). Antes,
# 1500×920 siempre: con el escalado de Windows al 125-150 % en un portatil no cabia. Todo en px del proceso (los que dan
# GetMonitorInfo y la Form; pywebview deja el proceso «system DPI aware») y la escala = DPI de la ventana / 96
TAM_MAX = (1500, 920)  # px logicos (CSS): mas no hace falta
TAM_MIN = (900, 600)   # px logicos: lo minimo en que la interfaz se ve entera (test_ui_tamanos)
FRACCION = 0.85        # del area de trabajo del monitor, la primera vez
HOLGURA = 16           # px logicos: los bordes invisibles de Windows 10/11 (~7 por lado) y una ventana encajada a media
#                        pantalla sobresalen un poco del area de trabajo; no por eso deja de caber
GEOMETRIA_FILE = "ventana.json"
# otra copia, abierta a mano mientras esta (la del arranque con Windows, oculta) aun no contestaba, pide la ventana
# dejando este fichero en DATA_DIR (instancia.show_running); la ventana lo mira al crearse (_mostrar_pedido)
MOSTRAR_PEDIDO = "mostrar.pedido"


def _cabe(r, a, margen):
    """¿El rectangulo r (x, y, ancho, alto) cabe entero en el area a, con `margen` px de holgura por cada lado?"""
    return (r[0] >= a[0] - margen and r[1] >= a[1] - margen and r[0] + r[2] <= a[0] + a[2] + margen
            and r[1] + r[3] <= a[1] + a[3] + margen)


def geometria(areas, dpi, guardada=None, preferida=0):
    """Donde y como de grande se abre la ventana. areas: [(x, y, ancho, alto)] el area de trabajo de cada monitor (sin
    la barra de tareas) en px del proceso; dpi: el de la ventana (96 = 100 %); guardada: lo de ventana.json o None;
    preferida: el monitor de la primera vez (el del raton). Devuelve {x, y, ancho, alto, min: (ancho, alto), max,
    origen: "guardada"|"calculada"} en px del proceso, o None sin monitores (entonces, lo de pywebview)."""
    areas = [tuple(int(v) for v in a) for a in areas or () if len(a) == 4 and a[2] > 0 and a[3] > 0]
    if not areas:
        return None
    esc = (dpi or 96) / 96.0

    def minimo(a):  # el minimo de la interfaz, o el area entera si es mas pequena: nunca se sale de la pantalla
        return min(round(TAM_MIN[0] * esc), a[2]), min(round(TAM_MIN[1] * esc), a[3])

    g = guardada if isinstance(guardada, dict) else {}
    try:
        r = tuple(int(g[k]) for k in ("x", "y", "ancho", "alto"))
        mismo_dpi = int(g.get("dpi") or 0) == int(dpi or 96)
    except (KeyError, TypeError, ValueError, OverflowError):  # OverflowError: Infinity en el json
        r, mismo_dpi = None, False
    if r and mismo_dpi and r[2] > 0 and r[3] > 0:
        for a in areas:
            mn = minimo(a)
            rr = (r[0], r[1], max(r[2], mn[0]), max(r[3], mn[1]))  # mas pequena que el minimo de ahora: crece
            if _cabe(rr, a, round(HOLGURA * esc)):  # y tiene que seguir cabiendo
                return {"x": rr[0], "y": rr[1], "ancho": rr[2], "alto": rr[3], "min": mn,
                        "max": bool(g.get("max")), "origen": "guardada"}
    a = areas[preferida if 0 <= (preferida or 0) < len(areas) else 0]
    mn = minimo(a)
    ancho = max(mn[0], min(round(a[2] * FRACCION), round(TAM_MAX[0] * esc), a[2]))
    alto = max(mn[1], min(round(a[3] * FRACCION), round(TAM_MAX[1] * esc), a[3]))
    pequena = a[2] < round(TAM_MIN[0] * esc) or a[3] < round(TAM_MIN[1] * esc)
    return {"x": a[0] + (a[2] - ancho) // 2, "y": a[1] + (a[3] - alto) // 2, "ancho": ancho, "alto": alto, "min": mn,
            "max": pequena, "origen": "calculada"}


def mostrar_pedido(data_dir):
    """¿Otra copia (el acceso directo pulsado a mano) ha pedido la ventana mientras esta arrancaba y aun no
    contestaba? Deja MOSTRAR_PEDIDO en DATA_DIR (instancia.show_running) y se va. Se consume siempre; una de hace mas
    de PENDING_MAX s no cuenta (de otra sesion)."""
    path = os.path.join(data_dir, MOSTRAR_PEDIDO)
    try:
        hace = time.time() - os.path.getmtime(path)
    except OSError:
        return False
    try:
        os.remove(path)
    except OSError:
        pass
    if -5.0 <= hace < PENDING_MAX:  # en Windows la fecha del fichero puede ir un poco por delante de time.time()
        log(f"   se ha pedido la ventana hace {hace:.0f} s, mientras arrancaba: se enseña")
        return True
    return False


def leer_geometria(data_dir):
    try:
        with open(os.path.join(data_dir, GEOMETRIA_FILE), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def guardar_geometria(data_dir, d):
    """ventana.json, entero o nada (un apagado a medias no deja un fichero roto: se escribe aparte y se cambia)."""
    path = os.path.join(data_dir, GEOMETRIA_FILE)
    try:
        os.makedirs(data_dir, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f)
        os.replace(tmp, path)
        return True
    except OSError:
        log_exc()
        return False


def monitores():
    """([(x, y, ancho, alto)] el area de trabajo de cada monitor en px del proceso, indice del monitor del raton).
    Solo Windows; fuera, ([], 0)."""
    if not WINDOWS:
        return [], 0
    try:
        import ctypes
        from ctypes import wintypes

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                        ("dwFlags", wintypes.DWORD)]

        u = ctypes.WinDLL("user32", use_last_error=True)
        u.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
        u.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        u.MonitorFromPoint.restype = wintypes.HMONITOR
        proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                                  wintypes.LPARAM)
        u.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), proc, wintypes.LPARAM]
        hs, areas = [], []

        def cb(h, _hdc, _r, _l):
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if u.GetMonitorInfoW(h, ctypes.byref(mi)):
                w = mi.rcWork
                hs.append(h)
                areas.append((w.left, w.top, w.right - w.left, w.bottom - w.top))
            return True
        u.EnumDisplayMonitors(None, None, proc(cb), 0)
        pt = wintypes.POINT()
        u.GetCursorPos(ctypes.byref(pt))
        h = u.MonitorFromPoint(pt, 1)  # MONITOR_DEFAULTTOPRIMARY
        return areas, (hs.index(h) if h in hs else 0)
    except Exception:
        log_exc()
        return [], 0


def dpi_de(hwnd):
    """El DPI de la ventana (el que usa pywebview para pasar de px logicos a los del proceso); 96 si no se sabe."""
    if not (WINDOWS and hwnd):
        return 96
    try:
        import ctypes
        d = int(ctypes.windll.user32.GetDpiForWindow(ctypes.c_void_p(hwnd)))
        return d if d > 0 else 96
    except Exception:
        return 96


def restaura_maximizada(hwnd):
    """¿Una ventana minimizada vuelve maximizada al restaurarla? (GetWindowPlacement: WPF_RESTORETOMAXIMIZED). None si
    no se sabe (fuera de Windows o sin la ventana). Solo lee: vale desde cualquier hilo, tambien en el apagado."""
    if not (WINDOWS and hwnd):
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class WINDOWPLACEMENT(ctypes.Structure):
            _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT), ("showCmd", wintypes.UINT),
                        ("ptMinPosition", wintypes.POINT), ("ptMaxPosition", wintypes.POINT),
                        ("rcNormalPosition", wintypes.RECT)]
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.GetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
        wp = WINDOWPLACEMENT()
        wp.length = ctypes.sizeof(WINDOWPLACEMENT)
        if not u.GetWindowPlacement(hwnd, ctypes.byref(wp)):
            return None
        return bool(wp.flags & 0x0002)  # WPF_RESTORETOMAXIMIZED
    except Exception:
        log_exc()
        return None


def monitor_de_ventana(hwnd, areas):
    """El indice en areas (las de monitores()) del monitor de la ventana segun Windows (MonitorFromWindow: si esta
    minimizada, el de antes de minimizarla), o None si no se sabe. Solo lee: vale desde cualquier hilo, tambien en el
    apagado."""
    if not (WINDOWS and hwnd and areas):
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                        ("dwFlags", wintypes.DWORD)]
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        u.MonitorFromWindow.restype = wintypes.HMONITOR
        u.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
        h = u.MonitorFromWindow(hwnd, 0)  # MONITOR_DEFAULTTONULL
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if not h or not u.GetMonitorInfoW(h, ctypes.byref(mi)):
            return None
        w = mi.rcWork
        return monitor_de((w.left, w.top, w.right - w.left, w.bottom - w.top), areas)
    except Exception:
        log_exc()
        return None


def monitor_de(r, areas):
    """El indice del area (x, y, ancho, alto) que contiene el centro del rectangulo r, o None (fuera de todas: una
    ventana minimizada, o un monitor que ya no esta)."""
    cx, cy = r[0] + r[2] // 2, r[1] + r[3] // 2
    for i, a in enumerate(areas or ()):
        if a[0] <= cx < a[0] + a[2] and a[1] <= cy < a[1] + a[3]:
            return i
    return None


def _estado_form(v):
    """WindowState de WinForms tal como llegue de pythonnet (enum, «FormWindowState.X» o numero): Normal, Minimized o
    Maximized."""
    s = str(v if v is not None else "")
    return {"0": "Normal", "1": "Minimized", "2": "Maximized"}.get(s, s.rsplit(".", 1)[-1])


def _winforms():
    """Size, FormStartPosition y FormWindowState de WinForms (pythonnet, ya cargado por pywebview). Solo Windows; los
    tests lo cambian por dobles."""
    import clr
    clr.AddReference("System.Windows.Forms")
    clr.AddReference("System.Drawing")
    from System.Drawing import Size
    from System.Windows.Forms import FormStartPosition, FormWindowState
    return type("WinForms", (), {"Size": Size, "FormStartPosition": FormStartPosition,
                                 "FormWindowState": FormWindowState})


def renderer(wv):
    """El motor con que pywebview pintara la ventana: «edgechromium» (WebView2) o, si falta el runtime de WebView2,
    «mshtml» (el de Internet Explorer: la interfaz sale en blanco). None si no se sabe (entonces decide start(), que
    fallaria igual). Prepara la parte grafica igual que start(), que luego la reutiliza."""
    init = getattr(wv, "initialize", None)
    if not callable(init):
        return None
    try:
        return getattr(init(), "renderer", None)
    except Exception:
        log_exc()
        return None


# CloseReason de WinForms con el que se deja cerrar de verdad: Windows apaga, reinicia o cierra la sesion
# (WM_QUERYENDSESSION y WM_ENDSESSION; tambien un instalador con Restart Manager) o un WM_CLOSE de fuera
# (Administrador de tareas, taskkill sin /F). El resto (la X, Alt+F4, la barra de tareas) es «cerrar = ocultar».
_REASONS = {0: "None", 1: "WindowsShutDown", 3: "UserClosing", 4: "TaskManagerClosing", 6: "ApplicationExitCall"}
QUIT_REASONS = ("WindowsShutDown", "TaskManagerClosing")
LET_CLOSE = QUIT_REASONS + ("ApplicationExitCall",)  # Application.Exit: la app ya se esta cerrando
END_SESSION_WAIT = 5.0  # s que el hilo de la ventana espera al apagado limpio mientras Windows espera la respuesta
_END_SESSION = []  # [fn]: el apagado limpio de server.py, shutdown(motivo) (Window.set_end_session)
# s que la ventana puede estar «en camino» sin ensenarse: pasado ese tiempo se da por perdida y /api/mostrar abre Edge
# (en un PC lento tardo 31 s el 02/11/2026; un arranque normal, 2-10 s)
PENDING_MAX = 120.0


def close_reason(v):
    """Nombre del CloseReason tal como llegue de pythonnet (enum, «CloseReason.X» o su numero)."""
    s = str(v if v is not None else "")
    return _REASONS.get(int(s), s) if s.isdigit() else s.rsplit(".", 1)[-1]


class Window:
    """La ventana de la app. run() en el hilo principal; show() y destroy() valen desde cualquier hilo."""

    def __init__(self, url, data_dir, ico_path, webview=None, tray=None, hide_from_capture=None, tema=None,
                 oculta=False):
        self.url, self.data_dir, self.ico_path = url, data_dir, ico_path
        # arranque con Windows (--oculta): se crea sin ensenarse y queda en la bandeja hasta que se abre
        self.oculta = bool(oculta)
        self._vista = False  # con oculta: ya se ha ensenado alguna vez
        self.geometria = None  # la aplicada al abrir (geometria()), para el log y los tests
        # ocultarse al compartir pantalla: un bool o una funcion que lo lee del ajuste (server.py); None, no se toca
        self.hide_from_capture = hide_from_capture
        self.capture_applied, self.capture_error = None, None  # lo que hay puesto ahora (None: aun nada)
        # el tema de Ajustes › Aspecto para la barra de título: «windows», «claro» u «oscuro», o una funcion que lo lee
        # del ajuste (server.py); title_dark: lo que lleva ahora la barra por nosotros (None: lo de pywebview)
        self.tema, self.title_dark = tema, None
        self.tray = tray  # bandeja.Bandeja (aun sin crear) o None; se crea en el hilo de la ventana (_hook_native)
        self.tray_ok = False
        self._notice_lock = threading.Lock()  # dos X seguidas: un solo globo
        self.webview = webview if webview is not None else import_webview()
        self.w, self.hwnd, self.quitting, self.alive = None, None, False, False
        self.native = False  # True con los manejadores propios de FormClosing/FormClosed enganchados (WinForms)
        self.ended = False   # ya se ha lanzado el apagado por fin de sesion
        self.on_end_session = None  # si no, el registrado con set_end_session (los tests ponen aqui un doble)
        self._lock = threading.Lock()
        # «en camino» desde aqui hasta shown (o hasta que run() vuelva): ver pending
        self._pending_since = time.monotonic() if self.webview is not None else None
        self.want_front = False  # otra copia la ha pedido mientras se abria: al ensenarse, al frente
        self.shown_once = False  # _on_shown ha corrido (pywebview lanza su hilo ANTES de marcar events.shown)

    @property
    def pending(self):
        """La ventana propia se esta abriendo (aun no se ha ensenado) y no hace PENDING_MAX s que empezo."""
        t = self._pending_since
        return t is not None and time.monotonic() - t < PENDING_MAX

    @staticmethod
    def set_end_session(fn):
        """server.py registra aqui su apagado limpio, fn(motivo): lo llama la ventana cuando Windows apaga, reinicia o
        cierra la sesion, o pide cerrar la app."""
        _END_SESSION[:] = [fn]

    @property
    def available(self):
        return self.webview is not None

    def run(self):
        """Bloquea hasta que destroy() cierre la ventana (o hasta que no se pueda crear). True si llego a abrirse.
        False sin abrirla si pywebview no fuera a usar WebView2: server.py abre entonces Edge."""
        wv = self.webview
        try:
            motor = renderer(wv) if WINDOWS else None  # None: no se sabe (start() decide, como siempre)
            if motor is not None and motor != "edgechromium":
                log(f"la ventana propia necesita WebView2 y pywebview usaría «{motor}» (¿falta el runtime de "
                    "WebView2?): se abre en Edge")
                return False
            # el tamano de verdad lo pone _aplicar_geometria en before_show (con la Form ya creada y su DPI); esto es
            # lo de antes, por si no hubiera before_show
            kw_tam = {"width": TAM_MAX[0], "height": TAM_MAX[1], "min_size": TAM_MIN}
            if self.oculta:
                kw_tam["hidden"] = True
            self.w = wv.create_window(APP_NAME, self.url, text_select=True, zoomable=True, **kw_tam)
            self.w.events.closing += self._on_closing
            self.w.events.shown += self._on_shown
            before_show = getattr(self.w.events, "before_show", None)  # en el hilo de la ventana, antes de ensenarla
            if before_show is not None:
                before_show += self._hook_native
            self.alive = True
            # cookies y localStorage de la interfaz (modo de la transcripcion, carpetas abiertas...) persisten en
            # DATA_DIR (fuera de OneDrive); private_mode los borraria en cada arranque
            kw = {"private_mode": False, "storage_path": os.path.join(self.data_dir, "webview")}
            try:
                wv.start(icon=self.ico_path, **kw)  # icon: el backend WinForms lo pone en Form.Icon
            except TypeError:  # pywebview antiguo sin `icon`
                wv.start(**kw)
            return True
        except Exception:
            log_exc()
            return False
        finally:
            self.alive = False
            with self._lock:
                self._pending_since = None  # se ha cerrado o no se ha podido abrir: ya no esta en camino
            self._close_tray()  # sin el bucle de mensajes de la ventana el icono ya no contestaria: fuera

    # --- eventos (hilo de la ventana)
    def _on_shown(self):
        try:
            self.hwnd = self._find_hwnd()
            if self.hwnd:
                set_window_icons(self.hwnd, self.ico_path)
            if not self.native:  # pywebview sin before_show
                self._hook_native()
            if self.capture_applied is None:  # sin before_show (o sin la Form de WinForms): ahora, con el hwnd
                self.set_capture(self._capture_pref(), quiet_off=True)
            if self.title_dark is None:  # igual con la barra de título
                self.apply_title_theme()
            self._comprobar_geometria()
            if not self.oculta:  # (oculta: al ensenarla por primera vez, en show())
                self._maximizar()
            if self.oculta:
                log(f"arranque con Windows: {APP_NAME} queda en la bandeja, sin abrir la ventana (hwnd {self.hwnd})")
            else:
                log(f"ventana abierta ({'WebView2' if WINDOWS else 'pywebview'}; hwnd {self.hwnd})")
        except Exception:
            log_exc()
        finally:
            pedido = self._mostrar_pedido()  # otra copia se canso de esperar a que esta contestara (arranque lento)
            with self._lock:
                self.shown_once, self._pending_since = True, None
                front, self.want_front = self.want_front or pedido, False
            if front:  # el acceso directo se pulso otra vez mientras se abria
                log("   se ha vuelto a abrir mientras arrancaba: la ventana se trae al frente")
                try:
                    if self.oculta:  # creada oculta: hay que ensenarla (show() la pide al hilo de la ventana)
                        self.show()
                    else:
                        self._to_front()
                except Exception:
                    log_exc()
            elif self.oculta and not self.has_tray:  # sin icono, oculta del todo no la encontraria nadie
                self._minimizada()

    def _minimizada(self):
        """Arranque oculto sin icono en la bandeja: la ventana minimizada en la barra de tareas, sin quitar el foco a
        nadie (SW_SHOWMINNOACTIVE). En el hilo de la ventana (Invoke): asi va despues del Hide() con que pywebview
        termina de crear una ventana oculta."""
        form = getattr(self.w, "native", None) if self.w is not None else None
        if not (WINDOWS and self.hwnd) or self.quitting:
            return False
        log("   sin icono en la bandeja: la ventana queda minimizada en la barra de tareas")
        # restaurarla desde la barra de tareas no pasa por show(): la marca, aqui (show() la vuelve a poner igual, y
        # encaja y maximiza, si se abre por el acceso directo)
        self.set_capture(self._capture_pref(), quiet_off=True)

        def aqui():
            import ctypes
            ctypes.windll.user32.ShowWindow(ctypes.c_void_p(self.hwnd), 7)
        try:
            if form is not None and getattr(form, "InvokeRequired", False):
                import System
                form.Invoke(System.Action(aqui))
            else:
                aqui()
            return True
        except Exception:
            log_exc()
            return False

    # --- el tamano y el sitio de la ventana
    def _form_hwnd(self, form):
        try:
            return int(form.Handle.ToInt64())
        except Exception:
            return self.hwnd

    def _aplicar_geometria(self, form):
        """En before_show (hilo de la ventana, la Form creada y aun sin ensenar): el tamano y el sitio de geometria(),
        con lo guardado en ventana.json si sigue cabiendo. El minimo baja si el area de trabajo es mas pequena. Devuelve
        la geometria aplicada o None (fuera de Windows o sin poder leer los monitores: lo de pywebview)."""
        try:
            areas, raton = monitores()
            dpi = dpi_de(self._form_hwnd(form))
            g = geometria(areas, dpi, leer_geometria(self.data_dir), raton)
            if g is None:
                return None
            wf = _winforms()
            form.MinimumSize = wf.Size(*g["min"])
            form.StartPosition = wf.FormStartPosition.Manual
            form.SetBounds(g["x"], g["y"], g["ancho"], g["alto"])
            # maximizada: al ensenarla (_maximizar). Puesta aqui en WindowState no se queda (medido en windows-real:
            # la ventana salia normal)
            self.geometria = dict(g, dpi=dpi)
            log(f"ventana: {g['ancho']}×{g['alto']} en ({g['x']}, {g['y']}){' maximizada' if g['max'] else ''} "
                f"({g['origen']}; DPI {dpi}; {len(areas)} monitor{'es' if len(areas) != 1 else ''})")
            return g
        except Exception:
            log_exc()
            return None

    def _mostrar_pedido(self):
        return mostrar_pedido(self.data_dir)

    def _encajar(self):
        """Antes de ensenar una ventana creada oculta: si ya no cabe entera en ningun monitor (se creo con otros
        monitores: el portatil en el dock al entrar en Windows), el tamano y el sitio de la primera vez en el monitor
        del raton. True si cabia o se ha puesto."""
        form = getattr(self.w, "native", None) if self.w is not None else None
        if form is None:
            return True
        try:
            areas, raton = monitores()
            if not areas:
                return True
            dpi = dpi_de(self._form_hwnd(form))
            estado = _estado_form(getattr(form, "WindowState", None))
            b = form.Bounds if estado == "Normal" else form.RestoreBounds
            r = (int(b.X), int(b.Y), int(b.Width), int(b.Height))
            if any(_cabe(r, a, round(HOLGURA * dpi / 96)) for a in areas):
                return True
            g = geometria(areas, dpi, None, raton)
            log(f"ventana: ya no cabe ({r[2]}×{r[3]} en ({r[0]}, {r[1]})); pasa a {g['ancho']}×{g['alto']} en "
                f"({g['x']}, {g['y']}){' maximizada' if g['max'] else ''}")
            wf = _winforms()

            def aqui():
                if _estado_form(getattr(form, "WindowState", None)) != "Normal":
                    form.WindowState = wf.FormWindowState.Normal
                form.MinimumSize = wf.Size(*g["min"])
                form.SetBounds(g["x"], g["y"], g["ancho"], g["alto"])  # maximizada: _maximizar, al ensenarla
            if getattr(form, "InvokeRequired", False):
                import System
                form.Invoke(System.Action(aqui))
            else:
                aqui()
            self.geometria = dict(g, dpi=dpi)
            return True
        except Exception:
            log_exc()
            return False

    def _maximizar(self):
        """Si la geometria de esta apertura es «maximizada» (guardada asi, o una pantalla menor que el minimo), ya
        ensenada: ShowWindow(SW_MAXIMIZE) en el hilo de la ventana (WinForms pone su WindowState con el WM_SIZE).
        Nunca sobre una ventana oculta: la ensenaria."""
        g, form = self.geometria, getattr(self.w, "native", None) if self.w is not None else None
        if not (WINDOWS and g and g.get("max") and self.hwnd) or self.quitting:
            return False

        def aqui():
            import ctypes
            ctypes.windll.user32.ShowWindow(ctypes.c_void_p(self.hwnd), 3)  # SW_MAXIMIZE
        try:
            if form is not None and getattr(form, "InvokeRequired", False):
                import System
                form.Invoke(System.Action(aqui))
            else:
                aqui()
            log("   ventana maximizada, como se dejó")
            return True
        except Exception:
            log_exc()
            return False

    def _comprobar_geometria(self):
        """Ya creada: si WinForms la ha dejado de otro tamaño o en otro sitio que el puesto en before_show (al ensenarla
        por primera vez reescala segun el DPI las Form con AutoScaleMode), se vuelve a poner, una vez y en el hilo de la
        ventana; queda en el log con lo que habia. True si estaba bien o se ha corregido."""
        g, form = self.geometria, getattr(self.w, "native", None) if self.w is not None else None
        if not g or g.get("max") or form is None:
            return True
        try:
            b = form.Bounds
            hay = (int(b.X), int(b.Y), int(b.Width), int(b.Height))
            quiero = (g["x"], g["y"], g["ancho"], g["alto"])
            if hay == quiero:
                return True
            log(f"ventana: ha quedado {hay[2]}×{hay[3]} en ({hay[0]}, {hay[1]}); se vuelve a poner {quiero[2]}×"
                f"{quiero[3]} en ({quiero[0]}, {quiero[1]})")
            wf = _winforms()

            def aqui():
                form.MinimumSize = wf.Size(*g["min"])
                form.SetBounds(*quiero)
            if getattr(form, "InvokeRequired", False):
                import System
                form.Invoke(System.Action(aqui))
            else:
                aqui()
            return True
        except Exception:
            log_exc()
            return False

    def _guardar_geometria(self):
        """Al ocultar o apagar: el tamano y el sitio normales (los de antes de maximizar o minimizar) y si estaba
        maximizada, en ventana.json. Lee propiedades de la Form que WinForms guarda (sin tocar el hilo de la ventana:
        se llama tambien desde el apagado, con ese hilo esperando)."""
        form = getattr(self.w, "native", None) if self.w is not None else None
        if form is None or not self.shown_once:
            return False
        try:
            estado = _estado_form(getattr(form, "WindowState", None))
            b = form.Bounds if estado == "Normal" else form.RestoreBounds
            r = [int(b.X), int(b.Y), int(b.Width), int(b.Height)]
            if r[2] <= 0 or r[3] <= 0 or r[0] <= -30000 or r[1] <= -30000:  # minimizada sin sitio normal: nada
                return False
            dpi = dpi_de(self._form_hwnd(form))
            maxi = estado == "Maximized"
            if estado == "Minimized":  # maximizada y luego minimizada: vuelve maximizada (lo sabe Windows)
                maxi = bool(restaura_maximizada(self._form_hwnd(form)))
            if maxi:
                # maximizada y llevada a otro monitor (Win+Mayus+flecha): el tamano normal que guarda WinForms es el
                # del monitor de antes. Se guarda el de la primera vez en el monitor donde esta, para abrirla ahi.
                # Minimizada, Bounds es el icono (-32000): el monitor lo dice Windows
                areas, _ = monitores()
                if estado == "Minimized":
                    i = monitor_de_ventana(self._form_hwnd(form), areas)
                else:
                    i = monitor_de((int(form.Bounds.X), int(form.Bounds.Y), int(form.Bounds.Width),
                                    int(form.Bounds.Height)), areas)
                if i is not None and monitor_de(r, areas) != i:
                    g = geometria(areas, dpi, None, i)
                    log(f"ventana: maximizada en otro monitor que su tamaño normal ({r[2]}×{r[3]} en ({r[0]}, "
                        f"{r[1]})); se guarda {g['ancho']}×{g['alto']} en ({g['x']}, {g['y']}), en el de ahora")
                    r = [g["x"], g["y"], g["ancho"], g["alto"]]
            d = {"x": r[0], "y": r[1], "ancho": r[2], "alto": r[3], "dpi": dpi, "max": maxi}
            if d == leer_geometria(self.data_dir):
                return True
            return guardar_geometria(self.data_dir, d)
        except Exception:
            log_exc()
            return False

    def _hook_native(self):
        """Manejadores propios de FormClosing y FormClosed en la Form de WinForms, despues de los de pywebview: son los
        que saben POR QUE se cierra (CloseReason), que pywebview no pasa a events.closing. Asi Windows puede apagar,
        reiniciar o cerrar la sesion sin que la app lo impida. Ademas la app pide que Windows le avise antes que a
        los demas procesos (SetProcessShutdownParameters), para parar la grabadora antes de que la cierren a ella."""
        form = getattr(self.w, "native", None)
        if MAC and not hasattr(form, "FormClosing"):  # NSWindow: la barra de menus (mac_ventana), en el principal
            self._create_tray(form)
            return False
        if self.native or form is None or not hasattr(form, "FormClosing"):
            return False
        try:
            form.FormClosing += self._on_form_closing
            form.FormClosed += self._on_form_closed
            self.native = True
        except Exception:
            log_exc()
            return False
        if not self.shown_once:  # antes de ensenarla (o de crearla oculta): su tamano y su sitio (solo Windows)
            self._aplicar_geometria(form)
        self._create_tray(form)
        # antes de ensenarla: que ni el primer fotograma salga en una reunion en la que ya se esta compartiendo
        self.set_capture(self._capture_pref(), quiet_off=True)
        # la barra de título con el tema de Tenca, y otra vez cada vez que Windows cambia una preferencia: pywebview la
        # vuelve a poner como la de Windows en su manejador, que se engancho antes que este (al crear la Form)
        self.apply_title_theme()
        if WINDOWS and self.tema is not None:
            try:
                from Microsoft.Win32 import SystemEvents  # pythonnet, que ya ha cargado pywebview
                SystemEvents.UserPreferenceChanged += self._on_user_pref_changed
            except ImportError:  # sin pythonnet (los dobles de los tests): no hay preferencias que seguir
                pass
            except Exception:
                log_exc()
        if WINDOWS:
            try:
                import ctypes
                ctypes.windll.kernel32.SetProcessShutdownParameters(0x3FF, 0)  # primero de las apps al apagar
            except Exception:
                log_exc()
        return True

    # --- la barra de título con el tema de Tenca
    def _tema_pref(self):
        f = self.tema
        try:
            v = f() if callable(f) else f
        except Exception:
            log_exc()
            v = None
        return v if v in ("windows", "claro", "oscuro") else "windows"

    def _on_user_pref_changed(self, sender=None, args=None):
        self.apply_title_theme()

    def apply_title_theme(self):
        """La barra de título como el tema de Ajustes › Aspecto (Como Windows / Claro / Oscuro), desde cualquier hilo:
        en WinForms, en el de la ventana (Invoke). Devuelve True si queda puesta."""
        if not WINDOWS or self.tema is None:
            return False
        form = getattr(self.w, "native", None) if self.w is not None else None
        try:
            if form is not None and getattr(form, "InvokeRequired", False):
                import System
                out = []
                form.Invoke(System.Action(lambda: out.append(self._apply_title_here(form))))
                return bool(out and out[0])
        except Exception:  # la ventana se esta cerrando
            log_exc()
            return False
        return self._apply_title_here(form)

    def _apply_title_here(self, form):
        try:
            if self.quitting:
                return False
            hwnd = None
            if form is not None:
                try:
                    hwnd = int(form.Handle.ToInt64())
                except Exception:
                    hwnd = None
            hwnd = hwnd or self.hwnd
            dark = title_dark_for(self._tema_pref())
            if not hwnd or dark is None:
                return False
            ok, hr = set_dark_title(hwnd, dark)
            if not ok:
                log(f"la barra de título no ha cambiado de tema (HRESULT {hr & 0xFFFFFFFF:#010x})")
            self.title_dark = dark if ok else None
            return ok
        except Exception:
            log_exc()
            return False

    # --- ocultarse al compartir pantalla
    def _capture_pref(self):
        f = self.hide_from_capture
        try:
            return bool(f() if callable(f) else f)
        except Exception:
            log_exc()
            return False

    def capture_state(self):
        """{soportado, motivo, aplicado, error} para Ajustes."""
        ok, motivo = capture_support()
        return {"soportado": ok, "motivo": motivo, "aplicado": self.capture_applied, "error": self.capture_error}

    def set_capture(self, on, quiet_off=False):
        """Pone o quita la marca de «no capturar» en la ventana, desde cualquier hilo: en WinForms se hace en el hilo de
        la ventana (Invoke). quiet_off: al abrir, con el ajuste apagado, no hay nada que quitar. Devuelve True si queda
        como se pide."""
        form = getattr(self.w, "native", None) if self.w is not None else None
        try:
            if form is not None and getattr(form, "InvokeRequired", False):
                import System
                out = []
                form.Invoke(System.Action(lambda: out.append(self._set_capture_here(form, on, quiet_off))))
                return bool(out and out[0])
        except Exception:  # la ventana se esta cerrando: nada que marcar
            log_exc()
            return False
        return self._set_capture_here(form, on, quiet_off)

    def _set_capture_here(self, form, on, quiet_off):
        try:
            if self.quitting:
                return False
            if not on and quiet_off and not self.capture_applied:
                self.capture_applied = False
                return True
            ok_sup, motivo = capture_support()
            if not ok_sup:
                if on and self.capture_error != motivo:
                    log(f"ocultar {APP_NAME} al compartir pantalla: no se puede ({motivo})")
                self.capture_applied, self.capture_error = False, (motivo if on else None)
                return not on
            hwnd = None
            if form is not None:
                try:
                    hwnd = int(form.Handle.ToInt64())
                except Exception:
                    hwnd = None
            hwnd = hwnd or self.hwnd
            if not hwnd:
                return False
            ok, err = set_display_affinity(hwnd, on)
            if ok:
                self.capture_applied, self.capture_error = bool(on), None
                # (sin «ventana oculta»: es el texto de cerrar a segundo plano, que miran las pruebas de apagado)
                log(f"al compartir pantalla, la ventana {'no sale' if on else 'vuelve a salir'} (hwnd {hwnd})")
            else:
                self.capture_applied = False
                self.capture_error = f"Windows no lo ha aceptado (error {err})."
                log(f"ocultar {APP_NAME} al compartir pantalla: SetWindowDisplayAffinity falló (error {err})")
            return ok
        except Exception:
            log_exc()
            return False

    def _create_tray(self, form):
        """El icono de la bandeja, en el hilo de la ventana (su bucle de mensajes es el que lo atiende). Desde
        before_show ya se esta en el; desde shown (pywebview sin before_show), por Invoke."""
        if self.tray is None or self.tray_ok or self.quitting:  # apagando (p. ej. Apagar durante el arranque): no
            return
        try:
            if getattr(form, "InvokeRequired", False):
                import System
                form.Invoke(System.Action(lambda: self._create_tray(form)))
                return
            self.tray_ok = bool(self.tray.create(form))
        except Exception:
            log_exc()
            self.tray_ok = False

    @property
    def has_tray(self):
        return bool(self.tray_ok and self.tray is not None and self.tray.alive)

    def _on_closing(self):
        """Cerrar = ocultar: devolver False cancela el cierre. Solo destroy() (apagar) deja cerrar. Antes de ocultar se
        le pregunta a la pagina (onWindowClosing): la primera vez avisa de que la app sigue en segundo plano y es ella
        quien pide POST /api/ocultar al cerrar el aviso. Con los manejadores propios (WinForms) es _on_form_closing
        quien decide si se oculta o, si es Windows quien cierra, se deja cerrar."""
        if self.quitting:
            return True
        if MAC:  # quien cierra es macOS (cerrar la sesion, reiniciar): apagado limpio y se deja cerrar
            import mac_ventana
            if mac_ventana.salir_pedido(self._close_tray):
                return True
        if not self.native:
            self._start_hide()
        return False

    def _on_form_closing(self, sender, args):
        """FormClosing, despues del de pywebview (que lo acaba de cancelar: cerrar = ocultar). Si quien cierra es
        Windows (WM_QUERYENDSESSION) o un WM_CLOSE de fuera, se deja cerrar: cancelar aqui es lo que hace que Windows
        diga «esta aplicación impide apagar». Sin ocultar ni avisar de que sigue en segundo plano."""
        try:
            motivo = close_reason(getattr(args, "CloseReason", None))
            if self.quitting or motivo in LET_CLOSE:
                args.Cancel = False
                if not self.quitting and motivo in QUIT_REASONS:
                    log(f"Windows pide cerrar la ventana ({motivo}): se deja cerrar")
            elif args.Cancel:
                self._start_hide()
        except Exception:
            log_exc()

    def _on_form_closed(self, sender, args):
        """FormClosed (con WM_ENDSESSION, cuando la sesion se cierra de verdad, o tras un WM_CLOSE de fuera): el mismo
        apagado limpio que Ajustes > Apagar, mientras Windows espera la respuesta. Si se cancela el apagado
        (WM_ENDSESSION con FALSE), no llega aqui y la app sigue como estaba."""
        try:
            motivo = close_reason(getattr(args, "CloseReason", None))
            if motivo in QUIT_REASONS and not self.quitting:
                self._end_session(motivo)
        except Exception:
            log_exc()

    def _end_session(self, motivo):
        """Apaga la app (on_end_session = server.shutdown) y espera como mucho END_SESSION_WAIT s: si no termina en
        ese tiempo, run() vuelve igual (quitting) y el proceso acaba."""
        if self.ended:
            return
        self.ended = self.quitting = True
        self._guardar_geometria()
        self._close_tray()  # aqui, en el hilo de la ventana: el apagado (otro hilo) esperaria a este, que espera
        texto = "Windows cierra la sesión o se apaga" if motivo == "WindowsShutDown" else "Windows ha pedido cerrar"
        log(f"{texto}: apagado limpio")
        fn = self.on_end_session or (_END_SESSION[0] if _END_SESSION else None)
        if not callable(fn):
            return
        t = threading.Thread(target=fn, args=(texto,), daemon=True, name="fin-de-sesion")
        t.start()
        t.join(END_SESSION_WAIT)

    def _start_hide(self):
        threading.Thread(target=self._ask_page_then_hide, daemon=True).start()  # fuera del propio evento de cierre

    def _ask_page_then_hide(self):
        time.sleep(0.05)
        if self.quitting:
            return
        if self.has_tray:  # con icono no hace falta el aviso de la pagina: se oculta y, la primera vez, un globo
            if self._hide():
                self._tray_notice()
            return
        js = 'typeof onWindowClosing === "function" ? onWindowClosing() : "no"'
        try:
            r = self.w.evaluate_js(js)
        except Exception:
            try:  # evaluate_js envuelve el script en un eval() que la CSP de la pagina puede bloquear; run_js no
                r = self.w.run_js(js)
            except Exception:
                r = None
        if r != "handled":
            self._hide()

    def hide(self):
        """Oculta la ventana (POST /api/ocultar, desde la pagina). False si no hay ventana."""
        if not (self.alive and self.w):
            return False
        return self._hide()

    def _hide(self):
        self._guardar_geometria()  # antes de ocultarla: la proxima vez se abre igual
        try:
            self.w.hide()
            log("ventana oculta: la app sigue en segundo plano (el acceso directo la vuelve a abrir)")
            return True
        except Exception:
            log_exc()
            return False

    def _tray_notice(self):
        """La primera vez que se cierra con la X (marca en DATA_DIR\bandeja.json): el globo del icono."""
        path = os.path.join(self.data_dir, "bandeja.json")
        with self._notice_lock:
            try:
                if os.path.isfile(path):
                    return False
                if not self.tray.balloon(f"{APP_NAME} sigue aquí",
                                         "Cerrar la ventana no la apaga: sigue en la bandeja, junto al reloj (si no "
                                         "ves el icono, en ^). Para salir: clic derecho en el icono > Salir."):
                    return False  # sin globo no se marca: la proxima vez se vuelve a intentar
                os.makedirs(self.data_dir, exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    json.dump({"aviso_cerrar": time.strftime("%Y-%m-%d %H:%M:%S")}, f)
                log("   primer cierre con la X: aviso en el icono de la bandeja")
                return True
            except OSError:
                log_exc()
                return False

    def _close_tray(self):
        if self.tray is not None:
            try:
                self.tray.close()
            except Exception:
                log_exc()

    def _find_hwnd(self):
        try:
            native = getattr(self.w, "native", None)  # backend WinForms: la Form
            if native is not None:
                return int(native.Handle.ToInt64())
        except Exception:
            pass
        if not WINDOWS:
            return None
        import ctypes
        import ctypes.wintypes as wt
        user32, found, pid = ctypes.windll.user32, [], os.getpid()
        enum_proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        def cb(hwnd, _):
            owner = wt.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value == pid and user32.IsWindowVisible(hwnd):
                buf = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(hwnd, buf, 256)
                if buf.value == APP_NAME:
                    found.append(hwnd)
                    return False
            return True
        user32.EnumWindows(enum_proc(cb), 0)
        return found[0] if found else None

    # --- desde otros hilos
    def request_show(self):
        """POST /api/mostrar (el acceso directo, desde otra copia): "shown" si se ha ensenado; "pending" si aun se esta
        abriendo (sale sola y, al salir, se trae al frente: no hay que abrir nada mas); None si no hay ventana propia
        (entonces, Edge)."""
        with self._lock:
            if self.pending:
                self.want_front = True
                return "pending"
        return "shown" if self.show() else None

    def show(self):
        """Vuelve a ensenar la ventana. False si ya no hay ventana (entonces, el navegador) o si nunca llego a
        ensenarse: pywebview esperaria a «shown» hasta 20 s (_shown_call) y quien la pide se cansa a los 5."""
        if not (self.alive and self.w):
            return False
        shown = getattr(getattr(self.w, "events", None), "shown", None)
        if not self.shown_once and callable(getattr(shown, "is_set", None)) and not shown.is_set():
            log(f"la ventana propia no se ha enseñado en {PENDING_MAX:.0f} s: se abre en Edge")
            return False
        try:
            if self.oculta and not self._vista:  # la primera vez tras crearse oculta (puede ser horas despues)
                self._vista = True
                # pywebview la hizo «layered» (Opacity 0 y 1) al crearla: la marca de no capturar otra vez, antes de
                # que se vea el primer fotograma; y los monitores pueden haber cambiado (dock, tapa): que quepa
                self.set_capture(self._capture_pref(), quiet_off=True)
                self._encajar()
                self.w.show()  # Show() + Activate()
                self._maximizar()
            else:
                self.w.show()
            self._to_front()
            return True
        except Exception:
            log_exc()
            return False

    def _to_front(self):
        """Restaura si esta minimizada y la pone delante. Windows solo lo deja si este proceso tiene permiso: el acceso
        directo se lo cede (server.allow_foreground); si no, parpadea en la barra de tareas."""
        if MAC and not hasattr(getattr(self.w, "native", None), "FormClosing"):  # NSWindow, app sin Dock: delante
            import mac_ventana
            mac_ventana.al_frente(self.w)
        if WINDOWS and self.hwnd:
            import ctypes
            user32 = ctypes.windll.user32
            if user32.IsIconic(self.hwnd):
                user32.ShowWindow(self.hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(self.hwnd)

    def destroy(self):
        """Cierra de verdad (apagar): run() vuelve en el hilo principal. Antes, el icono de la bandeja."""
        if not (self.quitting or self.ended) and self.alive:
            self._guardar_geometria()  # apagar: el tamano y el sitio de ahora, para la proxima vez
        self.quitting = True
        self._close_tray()
        if self.alive and self.w:
            try:
                self.w.destroy()
            except Exception:
                log_exc()
