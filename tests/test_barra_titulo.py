# -*- coding: utf-8 -*-
"""La barra de título de la ventana con el tema de Tenca (ronda del 29/11/2026, petición 2: «todos con fondo negro o
blanco dependiendo de las preferencias de configuración»).

pywebview 6.2.1 (WinForms) pone la barra según el modo de las apps de Windows al crear la ventana y cada vez que cambia
una preferencia del sistema (BrowserForm.update_title_bar_theme, DwmSetWindowAttribute 20). Con «Claro» u «Oscuro» en
Ajustes › Aspecto la página cambiaba y la barra no: window.Window la pone con el tema de Tenca al abrirse, al guardar el
tema y después de cada cambio de preferencias de Windows.

- En todas las plataformas: qué se pide para cada tema y desde dónde (dobles de la Form y de DwmSetWindowAttribute).
- En Windows de verdad (workflow windows-real, NOTAS_VENTANA_REAL=1): la ventana propia, lo que dice
  DwmGetWindowAttribute y el brillo de la barra en una captura, con «Oscuro», «Claro» y «Como Windows»."""
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

from support import APP, TempTree, server  # noqa: F401  (pone _app en sys.path)
import window  # noqa: E402

WIN = sys.platform == "win32"
ART = os.environ.get("NOTAS_ARTEFACTOS") or os.path.join(tempfile.gettempdir(), "notas-artefactos")


class _Form:
    InvokeRequired = False

    def __init__(self, hwnd):
        self.Handle = types.SimpleNamespace(ToInt64=lambda: hwnd)


def ventana(tema):
    w = window.Window("http://127.0.0.1:1/", tempfile.mkdtemp(prefix="tenca-titulo-"), "", webview=object(), tema=tema)
    w.w = types.SimpleNamespace(native=_Form(4321))
    return w


class TemaDeLaBarraTests(unittest.TestCase):
    def test_lo_que_lleva_cada_tema(self):
        with mock.patch.object(window, "system_dark", lambda: True):
            self.assertEqual([window.title_dark_for(t) for t in ("oscuro", "claro", "windows")], [True, False, True])
        with mock.patch.object(window, "system_dark", lambda: False):
            self.assertIs(window.title_dark_for("windows"), False)
        with mock.patch.object(window, "system_dark", lambda: None):  # sin saberlo: lo de pywebview
            self.assertIsNone(window.title_dark_for("windows"))
        self.assertEqual(window._dwm_attr(26100), 20)
        self.assertEqual(window._dwm_attr(18363), 19)  # Windows 10 de antes de 20H1

    def test_se_pone_con_el_tema_de_ajustes_y_al_cambiarlo(self):
        st, puestas = {"tema": "oscuro"}, []
        w = ventana(lambda: st["tema"])
        with mock.patch.object(window, "WINDOWS", True), mock.patch.object(window, "system_dark", lambda: False), \
                mock.patch.object(window, "set_dark_title", lambda h, d: (puestas.append((h, d)), (True, 0))[1]):
            self.assertTrue(w.apply_title_theme())
            st["tema"] = "claro"
            self.assertTrue(w.apply_title_theme())
            st["tema"] = "windows"
            w._on_user_pref_changed(None, None)  # Windows cambia una preferencia: después de pywebview, la de Tenca
            st["tema"] = "verde"  # lo que no vale es «Como Windows»
            w.apply_title_theme()
        self.assertEqual(puestas, [(4321, True), (4321, False), (4321, False), (4321, False)])
        self.assertIs(w.title_dark, False)

    def test_antes_de_ensenarla_y_desde_otro_hilo_por_invoke(self):
        """Como la marca de «no capturar»: en before_show (_hook_native), antes del primer fotograma; y desde el hilo
        del servidor (al guardar Ajustes), por Invoke en el de la ventana."""
        from test_ocultar_captura import W as WDoble, Form
        puestas = []
        w = window.Window("http://127.0.0.1:1/", tempfile.mkdtemp(prefix="tenca-titulo-"), "", webview=object(),
                          tema=lambda: "oscuro")
        form = Form(hwnd=777, invoke=True)
        w.w = WDoble(form)
        sistema = types.ModuleType("System")
        sistema.Action = lambda f: f
        poner = lambda h, d: (puestas.append((h, d)), (True, 0))[1]  # noqa: E731
        with mock.patch.dict(sys.modules, {"System": sistema}), mock.patch.object(window, "WINDOWS", True), \
                mock.patch.object(window, "capture_support", lambda: (False, "no")), \
                mock.patch.object(window, "set_dark_title", poner), mock.patch.object(window, "log"), \
                mock.patch.object(window.Window, "_create_tray", lambda s, f: None):
            self.assertTrue(w._hook_native())
            self.assertEqual(puestas, [(777, True)])
            self.assertGreaterEqual(form.invoked, 1)  # por Invoke: la Form dice que se la llama desde otro hilo

    def test_sin_tema_o_fuera_de_windows_no_se_toca(self):
        llamadas = []
        with mock.patch.object(window, "set_dark_title", lambda h, d: (llamadas.append(d), (True, 0))[1]):
            with mock.patch.object(window, "WINDOWS", True):
                self.assertFalse(ventana(None).apply_title_theme())
                w = ventana("oscuro")
                w.quitting = True  # cerrándose
                self.assertFalse(w.apply_title_theme())
            with mock.patch.object(window, "WINDOWS", False):
                self.assertFalse(ventana("oscuro").apply_title_theme())
        self.assertEqual(llamadas, [])

    def test_si_windows_dice_que_no_se_dice_en_el_log(self):
        w = ventana("oscuro")
        with mock.patch.object(window, "WINDOWS", True), mock.patch.object(window, "set_dark_title",
                                                                           lambda h, d: (False, -2147024809)), \
                mock.patch.object(window, "log") as log:
            self.assertFalse(w.apply_title_theme())
        self.assertIsNone(w.title_dark)
        self.assertIn("0x80070057", log.call_args[0][0])


class GuardarElTemaTests(TempTree):
    def test_guardar_el_tema_lo_pone_en_la_ventana_ya(self):
        import app_ajustes
        a = server.App.__new__(server.App)
        a.settings = server.Store(os.path.join(self.data_dir, "settings.json"), server.DEFAULT_SETTINGS)
        a.hotkey, a.meeting = mock.Mock(ok=True, error=None), None
        ventana_doble = mock.Mock()
        with mock.patch.object(app_ajustes, "WINDOW", ventana_doble):
            for body in ({"tema": "oscuro"}, {"language": "es"}, {"tema": "verde"}):
                try:
                    a.save_settings(body)
                except AttributeError:  # save_settings devuelve /api/config: con esta App a medias puede faltar algo
                    pass
        self.assertEqual(ventana_doble.apply_title_theme.call_count, 1)  # solo al guardar un tema que vale

    def test_server_le_pasa_a_la_ventana_el_ajuste(self):
        with open(os.path.join(APP, "server.py"), encoding="utf-8") as f:
            self.assertIn("tema=lambda: tema_avisos(Handler.app.settings.get())", f.read())


PROBE = r'''
import ctypes, http.server, json, os, sys, tempfile, threading, time
from ctypes import wintypes

app_dir, out, art = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, app_dir)
import window  # la de la app

PAGE = b"<!doctype html><meta charset='utf-8'><title>t</title><body style='margin:0;background:#808080'></body>"


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *a):
        pass


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
u, g = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("gdi32", use_last_error=True)
u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
u.GetDC.argtypes, u.GetDC.restype = [wintypes.HWND], wintypes.HDC
u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                           wintypes.UINT]
u.SetForegroundWindow.argtypes = [wintypes.HWND]
g.GetPixel.argtypes, g.GetPixel.restype = [wintypes.HDC, ctypes.c_int, ctypes.c_int], wintypes.DWORD


def brillo_barra(hwnd):
    """El brillo medio (0-255) de una franja de la barra de título, lejos del icono y de los botones."""
    r = wintypes.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(r))
    dc, vals = u.GetDC(None), []
    for x in range(r.left + 120, r.left + 320, 10):
        for y in (r.top + 10, r.top + 16, r.top + 22):
            c = g.GetPixel(dc, x, y)
            if c != 0xFFFFFFFF:
                vals.append(((c & 0xFF) + ((c >> 8) & 0xFF) + ((c >> 16) & 0xFF)) / 3)
    u.ReleaseDC(None, dc)
    return round(sum(vals) / len(vals), 1) if vals else None


st = {"tema": "windows"}
w = window.Window(f"http://127.0.0.1:{srv.server_address[1]}/", tempfile.mkdtemp(prefix="tenca-titulo-datos-"),
                  os.path.join(app_dir, "static", "tenca.ico"), tema=lambda: st["tema"])
res = {"build": window.windows_build(), "sistema_oscuro": window.system_dark()}


def driver():
    try:
        fin = time.time() + 120
        while time.time() < fin and not (w.shown_once and w.hwnd):
            time.sleep(0.2)
        res["ensenada"] = bool(w.shown_once and w.hwnd)
        hwnd = w.hwnd
        u.SetWindowPos(hwnd, wintypes.HWND(-1), 40, 40, 900, 600, 0x0040)  # HWND_TOPMOST, SWP_SHOWWINDOW
        u.SetForegroundWindow(hwnd)
        time.sleep(2)
        res["windows"] = {"dwm": window.get_dark_title(hwnd), "brillo": brillo_barra(hwnd)}
        for tema in ("oscuro", "claro", "windows"):
            st["tema"] = tema
            res[f"aplicar_{tema}"] = w.apply_title_theme()  # desde este hilo: por Invoke, como al guardar Ajustes
            time.sleep(1.5)
            res[f"tras_{tema}"] = {"dwm": window.get_dark_title(hwnd), "brillo": brillo_barra(hwnd)}
    except Exception:
        import traceback
        res["error"] = traceback.format_exc()
    finally:
        with open(out, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1)
        w.destroy()


threading.Thread(target=driver, daemon=True).start()
res["run"] = w.run()
with open(out, "w", encoding="utf-8") as f:
    json.dump(res, f, ensure_ascii=False, indent=1)
'''


@unittest.skipUnless(WIN and os.environ.get("NOTAS_VENTANA_REAL"), "solo Windows con NOTAS_VENTANA_REAL=1")
class BarraDeTituloWindowsTests(unittest.TestCase):
    def test_la_barra_sigue_al_tema_de_tenca(self):
        self.medir()

    @unittest.skipUnless(os.environ.get("GITHUB_ACTIONS"), "cambia el modo de Windows: solo en la CI")
    def test_con_windows_en_oscuro_tambien(self):
        """Lo mismo con Windows en oscuro (AppsUseLightTheme = 0): «Claro» en Tenca la pone clara aunque Windows la
        quiera oscura, y «Como Windows», oscura (la medida de siempre era con Windows en claro). Se deja como estaba."""
        import winreg
        clave = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, clave, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
            try:
                antes = winreg.QueryValueEx(k, "AppsUseLightTheme")
            except OSError:
                antes = None
            winreg.SetValueEx(k, "AppsUseLightTheme", 0, winreg.REG_DWORD, 0)

        def dejar():
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, clave, 0, winreg.KEY_SET_VALUE) as k2:
                if antes is None:
                    winreg.DeleteValue(k2, "AppsUseLightTheme")
                else:
                    winreg.SetValueEx(k2, "AppsUseLightTheme", 0, antes[1], antes[0])
        self.addCleanup(dejar)
        res = self.medir("_oscuro")
        self.assertIs(res["sistema_oscuro"], True, res)
        self.assertIs(res["windows"]["dwm"], True, res)

    def medir(self, sufijo=""):
        try:
            import webview  # noqa: F401
        except ImportError as e:
            self.skipTest(f"sin {e.name}")
        os.makedirs(ART, exist_ok=True)
        out = os.path.join(tempfile.mkdtemp(prefix="tenca-titulo-"), "resultado.json")
        p = subprocess.run([sys.executable, "-c", PROBE, APP, out, ART], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=300)
        self.assertTrue(os.path.isfile(out), f"sin resultado (rc {p.returncode}):\n{p.stdout[-2000:]}\n"
                                             f"{p.stderr[-3000:]}")
        with open(out, encoding="utf-8") as f:
            res = json.load(f)
        with open(os.path.join(ART, f"barra_titulo{sufijo}.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1)
        medidas = {k: v for k, v in res.items() if k.startswith(("windows", "tras_"))}
        print(f"\n   barra de título (build {res.get('build')}, Windows oscuro: {res.get('sistema_oscuro')}): "
              f"{medidas}", file=sys.stderr)
        self.assertNotIn("error", res, res.get("error"))
        self.assertTrue(res.get("ensenada"), res)
        sistema = res["sistema_oscuro"]
        self.assertIsNotNone(sistema, res)
        self.assertEqual(res["windows"]["dwm"], sistema, res)  # al abrir, «Como Windows»: la de Windows
        self.assertTrue(res["aplicar_oscuro"] and res["aplicar_claro"] and res["aplicar_windows"], res)
        self.assertIs(res["tras_oscuro"]["dwm"], True, res)
        self.assertIs(res["tras_claro"]["dwm"], False, res)
        self.assertEqual(res["tras_windows"]["dwm"], sistema, res)
        # y se ve: la barra oscura es oscura y la clara, clara (brillo medio de una franja de la barra)
        self.assertLess(res["tras_oscuro"]["brillo"], 110, res)
        self.assertGreater(res["tras_claro"]["brillo"], 170, res)
        self.assertTrue(res.get("run"), res)
        return res


if __name__ == "__main__":
    unittest.main()
