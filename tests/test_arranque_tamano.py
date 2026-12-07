# -*- coding: utf-8 -*-
"""Arranque con Windows sin abrir la ventana y tamaño de la ventana a la medida de la pantalla (04/12/2026: «cuando se
lanza al inicio de arrancar pc, no quiero que se abra. Que se inicie. Pero no que se abra. Y el tamaño de la pantalla
suele estar mal, que sea responsive»).

  - geometria(): la primera vez el 85 % del área de trabajo del monitor (tope 1500×920 y mínimo 900×600 en px lógicos,
    centrada; en un área más pequeña, el mínimo baja y se maximiza); lo guardado solo si sigue cabiendo entero en algún
    monitor con el mismo DPI. Uno, dos monitores (también a la izquierda del principal) y DPI 96/120/144.
  - La ventana: oculta (hidden de pywebview) con --oculta, el tamaño puesto en before_show y guardado al ocultar o
    apagar; con --oculta, si se pide mientras se abría, se enseña; sin icono en la bandeja, minimizada.
  - El acceso directo de la carpeta Inicio con --oculta (lnk_con_arg sobre el formato de verdad), también el que dejó
    una versión anterior (sin el argumento), y arranque_de_windows() con el argumento o con el .lnk de Inicio.
  - De punta a punta, dos server.py con un pywebview falso: --oculta crea la ventana oculta y no abre nada; el acceso
    directo normal la enseña; otro arranque con --oculta con la app abierta no la enseña; sin ventana propia, sin Edge.
"""
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from support import APP, REPO, server  # noqa: F401 (pone _app en sys.path)
import inicio_windows  # noqa: E402
import instancia  # noqa: E402
import window  # noqa: E402
from test_tenca import lnk_real  # noqa: E402
import test_doble_apertura as doble  # noqa: E402


# ----------------------------------------------------------------------------- geometria() (lógica pura)
class GeometriaTests(unittest.TestCase):
    def cabe(self, g, area):
        x, y, w, h = area
        self.assertGreaterEqual(g["x"], x, g)
        self.assertGreaterEqual(g["y"], y, g)
        self.assertLessEqual(g["x"] + g["ancho"], x + w, g)
        self.assertLessEqual(g["y"] + g["alto"], y + h, g)

    def test_pantalla_grande_tope_1500x920_centrada(self):
        a = (0, 0, 2560, 1400)
        g = window.geometria([a], 96)
        self.assertEqual((g["ancho"], g["alto"]), (1500, 920))
        self.assertEqual((g["x"], g["y"]), ((2560 - 1500) // 2, (1400 - 920) // 2))
        self.assertEqual(g["min"], (900, 600))
        self.assertFalse(g["max"])
        self.assertEqual(g["origen"], "calculada")

    def test_1080p_al_100(self):
        a = (0, 0, 1920, 1040)  # barra de tareas de 40 px
        g = window.geometria([a], 96)
        self.assertEqual((g["ancho"], g["alto"]), (1500, round(1040 * 0.85)))
        self.cabe(g, a)

    def test_portatil_1080p_al_125_y_al_150(self):
        # el proceso es «system DPI aware» (pywebview): GetMonitorInfo da px físicos y la escala es la del sistema
        for dpi in (120, 144):
            a = (0, 0, 1920, 1032)
            g = window.geometria([a], dpi)
            esc = dpi / 96
            self.cabe(g, a)
            self.assertFalse(g["max"], g)
            # en px lógicos (CSS): al menos el mínimo de la interfaz, y nunca más que el área
            self.assertGreaterEqual(round(g["ancho"] / esc), 900)
            self.assertGreaterEqual(round(g["alto"] / esc), 600)
            self.assertEqual(g["min"], (round(900 * esc), round(600 * esc)))
        # antes: 1500×920 lógicos = 2250×1380 físicos al 150 %: no cabía en 1920×1032
        self.assertGreater(1500 * 1.5, 1920)

    def test_1366x768(self):
        a = (0, 0, 1366, 728)
        g = window.geometria([a], 96)
        self.assertEqual((g["ancho"], g["alto"]), (round(1366 * 0.85), 619))
        self.cabe(g, a)

    def test_area_menor_que_el_minimo_baja_el_minimo_y_maximiza(self):
        for area, dpi in (((0, 0, 1280, 672), 144), ((0, 0, 1024, 560), 96), ((0, 0, 800, 560), 96)):
            g = window.geometria([area], dpi)
            self.assertTrue(g["max"], (area, dpi, g))
            self.assertLessEqual(g["min"][0], area[2])
            self.assertLessEqual(g["min"][1], area[3])
            self.cabe(g, area)

    def test_el_monitor_del_raton(self):
        principal, izquierda = (0, 0, 1920, 1040), (-1280, 100, 1280, 984)
        g = window.geometria([principal, izquierda], 96, preferida=1)
        self.cabe(g, izquierda)
        self.assertLess(g["x"], 0)
        g = window.geometria([principal, izquierda], 96, preferida=7)  # índice raro: el primero
        self.cabe(g, principal)

    def test_restaura_lo_guardado_si_cabe(self):
        areas = [(0, 0, 1920, 1040), (1920, 0, 2560, 1400)]
        guardada = {"x": 2100, "y": 50, "ancho": 1700, "alto": 1100, "dpi": 96, "max": False}
        g = window.geometria(areas, 96, guardada)
        self.assertEqual(g["origen"], "guardada")
        self.assertEqual((g["x"], g["y"], g["ancho"], g["alto"]), (2100, 50, 1700, 1100))
        # maximizada: se vuelve a abrir maximizada (con su tamaño normal debajo)
        self.assertTrue(window.geometria(areas, 96, dict(guardada, max=True))["max"])

    def test_bordes_invisibles_y_media_pantalla_caben(self):
        a = (0, 0, 1920, 1040)
        guardada = {"x": -7, "y": 0, "ancho": 974, "alto": 1047, "dpi": 96}  # encajada a la izquierda (Win+←)
        self.assertEqual(window.geometria([a], 96, guardada)["origen"], "guardada")

    def test_monitor_que_ya_no_esta_o_resolucion_menor_recalcula(self):
        solo_portatil = [(0, 0, 1366, 728)]
        en_el_externo = {"x": 2100, "y": 50, "ancho": 1700, "alto": 1100, "dpi": 96}
        g = window.geometria(solo_portatil, 96, en_el_externo)
        self.assertEqual(g["origen"], "calculada")
        self.cabe(g, solo_portatil[0])
        grande_en_pequena = {"x": 0, "y": 0, "ancho": 1500, "alto": 920, "dpi": 96}
        self.assertEqual(window.geometria(solo_portatil, 96, grande_en_pequena)["origen"], "calculada")

    def test_guardada_mas_pequena_que_el_minimo_junto_al_borde_recalcula(self):
        a = (0, 0, 1366, 728)
        guardada = {"x": 976, "y": 100, "ancho": 380, "alto": 400, "dpi": 96}  # crecería a 900 y se saldría
        g = window.geometria([a], 96, guardada)
        self.assertEqual(g["origen"], "calculada")
        self.cabe(g, a)
        lejos = dict(guardada, x=100)  # crece a 900×600 y sigue cabiendo: guardada, con el mínimo
        g = window.geometria([a], 96, lejos)
        self.assertEqual((g["origen"], g["ancho"], g["alto"]), ("guardada", 900, 600))

    def test_infinito_en_el_json(self):
        a = (0, 0, 1920, 1040)
        for raro in (float("inf"), float("nan"), 1e999):
            g = window.geometria([a], 96, {"x": 0, "y": 0, "ancho": raro, "alto": 700, "dpi": 96})
            self.assertEqual(g["origen"], "calculada", raro)

    def test_otro_dpi_recalcula(self):
        a = (0, 0, 1920, 1032)
        guardada = {"x": 100, "y": 50, "ancho": 1500, "alto": 900, "dpi": 96}
        self.assertEqual(window.geometria([a], 144, guardada)["origen"], "calculada")
        self.assertEqual(window.geometria([a], 96, guardada)["origen"], "guardada")

    def test_monitores_con_escalado_distinto(self):
        """Un monitor al 100 % y otro al 150 %. pywebview hace la app «system DPI aware» (SetProcessDPIAware): Windows
        le da el DPI del sistema para todas sus ventanas (GetDpiForWindow) y le cuenta el monitor de otro escalado en
        px virtuales (lo estira como mapa de bits). Así, todo en las mismas unidades: lo guardado en el segundo se
        restaura ahí y lo calculado cabe en él; solo cambiar el escalado del principal (otro DPI del sistema)
        recalcula. Lo comprueba en Windows real que la ventana sea «system aware»
        (test_auditoria_windows.test_maximizada_y_minimizada_vuelve_maximizada); con dos monitores, sin medir."""
        dos = [(0, 0, 1920, 1040), (1920, 0, 1707, 933)]  # 2560×1400 al 150 %, en px virtuales de 96
        g = window.geometria(dos, 96, None, 1)
        self.cabe(g, dos[1])
        self.assertEqual((g["ancho"], g["alto"]), (1451, 793))  # el 85 %, sin pasar de 1500×920
        guardada = {"x": g["x"], "y": g["y"], "ancho": g["ancho"], "alto": g["alto"], "dpi": 96}
        self.assertEqual(window.geometria(dos, 96, guardada, 0)["origen"], "guardada")
        self.assertEqual(window.geometria(dos, 120, guardada, 0)["origen"], "calculada")  # otro DPI del sistema
        mitad = {"x": 1500, "y": 100, "ancho": 1000, "alto": 700, "dpi": 96}  # a caballo entre los dos: no cabe
        self.assertEqual(window.geometria(dos, 96, mitad, 0)["origen"], "calculada")

    def test_guardada_rota_o_sin_monitores(self):
        a = (0, 0, 1920, 1040)
        for rota in ({"x": "a"}, {"ancho": 10}, [], "x", {"x": 0, "y": 0, "ancho": 0, "alto": 0, "dpi": 96}, None):
            self.assertEqual(window.geometria([a], 96, rota)["origen"], "calculada", rota)
        self.assertIsNone(window.geometria([], 96))
        self.assertIsNone(window.geometria([(0, 0, 0, 0)], 96))

    def test_leer_y_guardar(self):
        d = tempfile.mkdtemp(prefix="tenca-geo-")
        self.addCleanup(shutil.rmtree, d, True)
        self.assertIsNone(window.leer_geometria(d))
        self.assertTrue(window.guardar_geometria(d, {"x": 1, "y": 2, "ancho": 3, "alto": 4, "dpi": 96, "max": True}))
        self.assertEqual(window.leer_geometria(d)["ancho"], 3)
        with open(os.path.join(d, window.GEOMETRIA_FILE), "w", encoding="utf-8") as f:
            f.write("{roto")
        self.assertIsNone(window.leer_geometria(d))
        self.assertEqual(os.listdir(d), [window.GEOMETRIA_FILE])  # sin .tmp que se quede


# ----------------------------------------------------------------------------- la ventana con dobles de pywebview
class _Ev:
    def __init__(self):
        self.fns, self.flag = [], False

    def __iadd__(self, fn):
        self.fns.append(fn)
        return self

    def set(self):
        for fn in list(self.fns):
            fn()
        self.flag = True

    def is_set(self):
        return self.flag


class _Rect:
    def __init__(self, x, y, w, h):
        self.X, self.Y, self.Width, self.Height = x, y, w, h


class _Handle:
    def ToInt64(self):
        return 4242


class _Form:
    InvokeRequired = False

    def __init__(self):
        self.FormClosing, self.FormClosed = _Ev(), _Ev()
        self.Handle = _Handle()
        self.MinimumSize = self.StartPosition = None
        self.WindowState = "Normal"
        self.Bounds = self.RestoreBounds = _Rect(10, 20, 1200, 800)
        self.puesto = None

    def SetBounds(self, x, y, w, h):
        self.puesto = (x, y, w, h)
        self.Bounds = _Rect(x, y, w, h)


class _W:
    def __init__(self, kw):
        self.kw, self.native, self.hechos = kw, _Form(), []
        self.events = type("E", (), {})()
        self.events.closing, self.events.shown, self.events.before_show = _Ev(), _Ev(), _Ev()

    def show(self):
        self.hechos.append("show")

    def hide(self):
        self.hechos.append("hide")

    def destroy(self):
        self.hechos.append("destroy")


class _WV:
    def __init__(self, pedir_mientras_abre=False):
        self.w, self.pedir = None, pedir_mientras_abre
        self.ventana = None  # la Window de la app (para pedirla mientras se abre)

    def create_window(self, title, url, **kw):
        self.w = _W(kw)
        return self.w

    def start(self, **kw):
        self.w.events.before_show.set()
        if self.pedir:
            self.ventana.request_show()  # el acceso directo otra vez mientras se abría
        self.w.events.shown.set()


class _WF:
    """Lo que _winforms() da en Windows (dobles)."""
    Size = staticmethod(lambda w, h: ("Size", w, h))
    FormStartPosition = type("FSP", (), {"Manual": "Manual"})
    FormWindowState = type("FWS", (), {"Maximized": "Maximized"})


class VentanaTests(unittest.TestCase):
    def setUp(self):
        self.datos = tempfile.mkdtemp(prefix="tenca-ventana-")
        self.addCleanup(shutil.rmtree, self.datos, True)
        # _minimizada, de serie con un doble: en Windows (CI) haría ShowWindow sobre el hwnd de mentira de _Handle
        for p in (mock.patch.object(window, "log"), mock.patch.object(window, "_winforms", return_value=_WF),
                  mock.patch.object(window, "dpi_de", return_value=96),
                  mock.patch.object(window.Window, "_minimizada", return_value=False)):
            p.start()
            self.addCleanup(p.stop)

    def ventana(self, oculta=False, monitores=([(0, 0, 1366, 728)], 0), tray=None, **kw_wv):
        wv = _WV(**kw_wv)
        v = window.Window("http://x/", self.datos, "x.ico", webview=wv, tray=tray, oculta=oculta)
        wv.ventana = v
        with mock.patch.object(window, "monitores", return_value=monitores):
            self.assertTrue(v.run())
        v.alive = True  # run() ha vuelto (el doble no bloquea): la ventana sigue abierta, como en la app
        return v, wv.w

    def test_oculta_se_crea_oculta_y_no_se_ensena(self):
        v, w = self.ventana(oculta=True)
        self.assertIs(w.kw.get("hidden"), True)
        self.assertEqual(w.hechos, [])  # ni show() ni nada
        self.assertTrue(v.shown_once)
        self.assertFalse(v.pending)  # ya no está «en camino»: el icono y el acceso directo la enseñan con show()
        self.assertEqual(v.request_show(), "shown")
        self.assertEqual(w.hechos, ["show"])

    def test_oculta_la_primera_vez_que_se_ensena_vuelve_a_poner_la_marca_de_captura(self):
        v, w = self.ventana(oculta=True)
        with mock.patch.object(v, "set_capture") as marca:
            v.request_show()
            v.request_show()
        marca.assert_called_once_with(False, quiet_off=True)  # el ajuste (aquí apagado), una vez
        self.assertEqual(w.hechos, ["show", "show"])

    def test_oculta_la_marca_va_antes_del_primer_fotograma(self):
        v, w = self.ventana(oculta=True)
        orden = []
        w.show = lambda: orden.append("show")
        with mock.patch.object(v, "set_capture", side_effect=lambda *a, **k: orden.append("marca")):
            v.request_show()
        self.assertEqual(orden, ["marca", "show"])

    def test_oculta_si_cambiaron_los_monitores_se_encaja_al_ensenarla(self):
        v, w = self.ventana(oculta=True, monitores=([(0, 0, 2560, 1400)], 0))  # al entrar, en el dock
        self.assertEqual(w.native.puesto[2:], (1500, 920))
        with mock.patch.object(window, "monitores", return_value=([(0, 0, 1366, 728)], 0)):  # ya sin el dock
            self.assertEqual(v.request_show(), "shown")
        g = window.geometria([(0, 0, 1366, 728)], 96)
        self.assertEqual(w.native.puesto, (g["x"], g["y"], g["ancho"], g["alto"]))
        self.assertIn("show", w.hechos)
        with mock.patch.object(window, "monitores", return_value=([(0, 0, 2560, 1400)], 0)):
            v2, w2 = self.ventana(oculta=True, monitores=([(0, 0, 2560, 1400)], 0))
            antes = w2.native.puesto
            v2.request_show()  # mismos monitores: no se toca
        self.assertEqual(w2.native.puesto, antes)

    def test_pedida_por_otra_copia_mientras_arrancaba_se_ensena(self):
        import instancia
        with mock.patch.object(instancia, "log"):
            self.assertTrue(instancia.pedir_ventana(self.datos))
        _, w = self.ventana(oculta=True)
        self.assertIn("show", w.hechos)
        self.assertFalse(os.path.exists(os.path.join(self.datos, window.MOSTRAR_PEDIDO)))  # consumida
        _, w = self.ventana(oculta=True)  # la siguiente vez, ya no
        self.assertEqual(w.hechos, [])

    def test_peticion_vieja_no_cuenta(self):
        path = os.path.join(self.datos, window.MOSTRAR_PEDIDO)
        with open(path, "w", encoding="utf-8") as f:
            f.write("1")
        viejo = time.time() - window.PENDING_MAX - 5
        os.utime(path, (viejo, viejo))
        _, w = self.ventana(oculta=True)
        self.assertEqual(w.hechos, [])
        self.assertFalse(os.path.exists(path))

    def test_sin_oculta_como_siempre(self):
        _, w = self.ventana(oculta=False)
        self.assertNotIn("hidden", w.kw)
        self.assertEqual((w.kw["width"], w.kw["height"], w.kw["min_size"]), (1500, 920, (900, 600)))

    def test_oculta_pedida_mientras_se_abria_se_ensena(self):
        _, w = self.ventana(oculta=True, pedir_mientras_abre=True)
        self.assertIn("show", w.hechos)

    def test_oculta_sin_icono_queda_minimizada(self):
        with mock.patch.object(window.Window, "_minimizada") as mini:
            self.ventana(oculta=True)
        mini.assert_called_once()
        bandeja = mock.Mock(alive=True, create=mock.Mock(return_value=True))
        with mock.patch.object(window.Window, "_minimizada") as mini:
            v, _ = self.ventana(oculta=True, tray=bandeja)
        self.assertTrue(v.has_tray)
        mini.assert_not_called()

    def test_tamano_aplicado_antes_de_ensenarla(self):
        v, w = self.ventana(monitores=([(0, 0, 1366, 728)], 0))
        f = w.native
        g = window.geometria([(0, 0, 1366, 728)], 96)
        self.assertEqual(f.puesto, (g["x"], g["y"], g["ancho"], g["alto"]))
        self.assertEqual(f.MinimumSize, ("Size", 900, 600))
        self.assertEqual(f.StartPosition, "Manual")
        self.assertEqual(f.WindowState, "Normal")
        self.assertEqual(v.geometria["origen"], "calculada")

    def test_si_winforms_la_reescala_al_ensenarla_se_vuelve_a_poner(self):
        class _WVReescala(_WV):
            def start(self, **kw):
                self.w.events.before_show.set()
                f = self.w.native
                f.Bounds = _Rect(f.puesto[0], f.puesto[1], f.puesto[2] * 3 // 2, f.puesto[3] * 3 // 2)  # 150 %
                self.w.events.shown.set()
        wv = _WVReescala()
        v = window.Window("http://x/", self.datos, "x.ico", webview=wv)
        wv.ventana = v
        with mock.patch.object(window, "monitores", return_value=([(0, 0, 1920, 1032)], 0)):
            v.run()
        g = window.geometria([(0, 0, 1920, 1032)], 96)
        self.assertEqual(wv.w.native.puesto, (g["x"], g["y"], g["ancho"], g["alto"]))
        self.assertEqual(wv.w.native.Bounds.Width, g["ancho"])
        self.assertTrue(any("se vuelve a poner" in str(c) for c in window.log.call_args_list))

    def test_pantalla_pequena_maximizada(self):
        with mock.patch.object(window.Window, "_maximizar") as maxi:
            v, w = self.ventana(monitores=([(0, 0, 1024, 560)], 0))
        self.assertTrue(v.geometria["max"])
        maxi.assert_called_once()  # al ensenarse; en WindowState antes no se queda (windows-real)
        self.assertEqual(w.native.WindowState, "Normal")
        self.assertEqual(w.native.MinimumSize, ("Size", 900, 560))

    def test_oculta_se_maximiza_al_ensenarla_y_no_antes(self):
        window.guardar_geometria(self.datos, {"x": 10, "y": 10, "ancho": 1000, "alto": 700, "dpi": 96, "max": True})
        with mock.patch.object(window.Window, "_maximizar") as maxi:
            v, w = self.ventana(oculta=True, monitores=([(0, 0, 1920, 1040)], 0))
            maxi.assert_not_called()  # oculta: maximizarla la ensenaria
            orden = []
            w.show = lambda: orden.append("show")
            maxi.side_effect = lambda: orden.append("max")
            with mock.patch.object(window, "monitores", return_value=([(0, 0, 1920, 1040)], 0)):
                v.request_show()
                v.request_show()
        self.assertEqual(orden, ["show", "max", "show"])

    def test_fuera_de_windows_no_toca_nada(self):
        _, w = self.ventana(monitores=([], 0))
        self.assertIsNone(w.native.puesto)

    def test_guarda_al_ocultar_y_restaura(self):
        v, w = self.ventana(monitores=([(0, 0, 1920, 1040)], 0))
        w.native.Bounds = _Rect(300, 100, 1100, 700)  # el usuario la mueve y la achica
        self.assertTrue(v.hide())
        self.assertEqual(w.hechos, ["hide"])
        d = window.leer_geometria(self.datos)
        self.assertEqual(d, {"x": 300, "y": 100, "ancho": 1100, "alto": 700, "dpi": 96, "max": False})
        v2, w2 = self.ventana(monitores=([(0, 0, 1920, 1040)], 0))
        self.assertEqual(w2.native.puesto, (300, 100, 1100, 700))
        self.assertEqual(v2.geometria["origen"], "guardada")

    def test_maximizada_guarda_el_tamano_normal(self):
        v, w = self.ventana(monitores=([(0, 0, 1920, 1040)], 0))
        w.native.WindowState = "FormWindowState.Maximized"
        w.native.Bounds, w.native.RestoreBounds = _Rect(-8, -8, 1936, 1056), _Rect(200, 100, 1300, 800)
        v.destroy()  # apagar
        self.assertEqual(w.hechos, ["destroy"])
        self.assertEqual(window.leer_geometria(self.datos),
                         {"x": 200, "y": 100, "ancho": 1300, "alto": 800, "dpi": 96, "max": True})
        with mock.patch.object(window.Window, "_maximizar") as maxi:
            v2, w2 = self.ventana(monitores=([(0, 0, 1920, 1040)], 0))
        self.assertTrue(v2.geometria["max"])
        maxi.assert_called_once()
        self.assertEqual(w2.native.puesto, (200, 100, 1300, 800))

    def test_minimizada_sin_sitio_normal_no_guarda(self):
        v, w = self.ventana(monitores=([(0, 0, 1920, 1040)], 0))
        w.native.WindowState = 1  # Minimized
        w.native.RestoreBounds = _Rect(-32000, -32000, 160, 28)
        v.hide()
        self.assertIsNone(window.leer_geometria(self.datos))

    def test_maximizada_y_luego_minimizada_se_guarda_maximizada(self):
        """Maximizada y minimizada a la barra de tareas, y oculta o apagada así: la próxima vez sale maximizada (lo que
        dice Windows, GetWindowPlacement), con el tamaño normal de debajo."""
        v, w = self.ventana(monitores=([(0, 0, 1920, 1040)], 0))
        w.native.WindowState = "FormWindowState.Minimized"
        w.native.Bounds, w.native.RestoreBounds = _Rect(-32000, -32000, 160, 28), _Rect(200, 100, 1300, 800)
        with mock.patch.object(window, "restaura_maximizada", return_value=True) as rm:
            v.destroy()
        rm.assert_called_once_with(4242)
        self.assertEqual(window.leer_geometria(self.datos),
                         {"x": 200, "y": 100, "ancho": 1300, "alto": 800, "dpi": 96, "max": True})
        with mock.patch.object(window.Window, "_maximizar") as maxi:
            v2, w2 = self.ventana(monitores=([(0, 0, 1920, 1040)], 0))
        maxi.assert_called_once()
        self.assertEqual(w2.native.puesto, (200, 100, 1300, 800))
        # minimizada desde el tamaño normal (o sin saberlo): normal
        for dice in (False, None):
            w2.native.WindowState = 1
            w2.native.Bounds = _Rect(-32000, -32000, 160, 28)
            with mock.patch.object(window, "restaura_maximizada", return_value=dice):
                v2.hide()
            self.assertIs(window.leer_geometria(self.datos)["max"], False)

    def test_maximizada_y_llevada_a_otro_monitor_se_abre_en_ese(self):
        """Maximizada y llevada al otro monitor con Win+Mayús+flecha: el tamaño normal de WinForms es el del monitor
        de antes; se guarda el de la primera vez en el monitor donde está, así que se abre ahí, maximizada."""
        dos = [(0, 0, 1920, 1040), (1920, 0, 2560, 1400)]
        v, w = self.ventana(monitores=(dos, 0))
        w.native.WindowState = "FormWindowState.Maximized"
        w.native.Bounds, w.native.RestoreBounds = _Rect(1912, -8, 2576, 1416), _Rect(200, 100, 1300, 800)
        with mock.patch.object(window, "monitores", return_value=(dos, 0)):
            v.hide()
        g = window.geometria(dos, 96, None, 1)
        self.assertEqual(window.leer_geometria(self.datos),
                         {"x": g["x"], "y": g["y"], "ancho": g["ancho"], "alto": g["alto"], "dpi": 96, "max": True})
        self.assertEqual(window.monitor_de((g["x"], g["y"], g["ancho"], g["alto"]), dos), 1)
        with mock.patch.object(window.Window, "_maximizar") as maxi:
            v2, w2 = self.ventana(monitores=(dos, 0))
        maxi.assert_called_once()
        self.assertEqual(w2.native.puesto, (g["x"], g["y"], g["ancho"], g["alto"]))
        # maximizada en el mismo monitor que su tamaño normal: el tamaño normal, como siempre
        w2.native.WindowState = "FormWindowState.Maximized"
        w2.native.Bounds, w2.native.RestoreBounds = _Rect(-8, -8, 1936, 1056), _Rect(200, 100, 1300, 800)
        with mock.patch.object(window, "monitores", return_value=(dos, 0)):
            v2.hide()
        self.assertEqual(window.leer_geometria(self.datos),
                         {"x": 200, "y": 100, "ancho": 1300, "alto": 800, "dpi": 96, "max": True})

    def test_maximizada_en_otro_monitor_y_luego_minimizada_se_abre_en_ese(self):
        """Maximizada, llevada al otro monitor con Win+Mayús+flecha y minimizada: Bounds es el icono (-32000) y el
        tamaño normal de WinForms sigue en el monitor de antes. El monitor lo dice Windows (MonitorFromWindow, que con
        la ventana minimizada mira la de antes de minimizarla): se guarda el de la primera vez en ese monitor."""
        dos = [(0, 0, 1920, 1040), (1920, 0, 2560, 1400)]
        v, w = self.ventana(monitores=(dos, 0))
        w.native.WindowState = "FormWindowState.Minimized"
        w.native.Bounds, w.native.RestoreBounds = _Rect(-32000, -32000, 160, 28), _Rect(200, 100, 1300, 800)
        with mock.patch.object(window, "monitores", return_value=(dos, 0)), \
                mock.patch.object(window, "restaura_maximizada", return_value=True), \
                mock.patch.object(window, "monitor_de_ventana", return_value=1) as mv:
            v.hide()
        mv.assert_called_once_with(4242, dos)
        g = window.geometria(dos, 96, None, 1)
        self.assertEqual(window.leer_geometria(self.datos),
                         {"x": g["x"], "y": g["y"], "ancho": g["ancho"], "alto": g["alto"], "dpi": 96, "max": True})
        with mock.patch.object(window.Window, "_maximizar") as maxi:
            v2, w2 = self.ventana(monitores=(dos, 0))
        maxi.assert_called_once()
        self.assertEqual(window.monitor_de(w2.native.puesto, dos), 1)
        # en el mismo monitor que su tamaño normal, o sin saber cuál: el tamaño normal, como siempre
        for dice in (0, None):
            w2.native.WindowState = "FormWindowState.Minimized"
            w2.native.Bounds, w2.native.RestoreBounds = _Rect(-32000, -32000, 160, 28), _Rect(200, 100, 1300, 800)
            with mock.patch.object(window, "monitores", return_value=(dos, 0)), \
                    mock.patch.object(window, "restaura_maximizada", return_value=True), \
                    mock.patch.object(window, "monitor_de_ventana", return_value=dice):
                v2.hide()
            self.assertEqual(window.leer_geometria(self.datos),
                             {"x": 200, "y": 100, "ancho": 1300, "alto": 800, "dpi": 96, "max": True})
        # minimizada desde el tamaño normal: no se pregunta por el monitor
        w2.native.WindowState = "FormWindowState.Minimized"
        with mock.patch.object(window, "restaura_maximizada", return_value=False), \
                mock.patch.object(window, "monitor_de_ventana") as mv:
            v2.hide()
        mv.assert_not_called()
        if not window.WINDOWS:
            self.assertIsNone(window.monitor_de_ventana(4242, dos))

    def test_monitor_de(self):
        dos = [(0, 0, 1920, 1040), (-1280, 0, 1280, 984)]
        self.assertEqual(window.monitor_de((-8, -8, 1936, 1056), dos), 0)
        self.assertEqual(window.monitor_de((-1288, -8, 1296, 1000), dos), 1)
        self.assertIsNone(window.monitor_de((-32000, -32000, 160, 28), dos))
        self.assertIsNone(window.monitor_de((0, 0, 10, 10), []))
        self.assertIsNone(window.restaura_maximizada(0))

    def test_en_otro_monitor_que_ya_no_esta_recalcula(self):
        window.guardar_geometria(self.datos, {"x": 2100, "y": 50, "ancho": 1700, "alto": 1100, "dpi": 96})
        v, w = self.ventana(monitores=([(0, 0, 1366, 728)], 0))
        self.assertEqual(v.geometria["origen"], "calculada")
        x, y, ancho, alto = w.native.puesto
        self.assertTrue(0 <= x and x + ancho <= 1366 and 0 <= y and y + alto <= 728)

    def test_fin_de_sesion_guarda(self):
        v, w = self.ventana(monitores=([(0, 0, 1920, 1040)], 0))
        w.native.Bounds = _Rect(5, 6, 1000, 700)
        v.on_end_session = lambda motivo: None
        v._end_session("WindowsShutDown")
        self.assertEqual(window.leer_geometria(self.datos)["x"], 5)


# ----------------------------------------------------------------------------- el acceso directo de Inicio
class LnkOcultaTests(unittest.TestCase):
    APP_DIR = "C:\\Users\\u\\Tenca\\_app"
    ARGS = '"C:\\Users\\u\\Tenca\\_app\\server.py"'
    EXTRA = b"\x10\x00\x00\x00PROPSTORE-AUMID!" + bytes(4)  # un bloque de ExtraData (el AppUserModelID va ahí)

    def con_extra(self, data):
        return data[:-4] + self.EXTRA  # lnk_real acaba con el TerminalBlock (4 ceros)

    def test_anade_el_argumento_y_deja_lo_demas(self):
        for kw in ({}, {"idlist": b"\x02" * 30, "linkinfo": b"\x01" * 40}):
            data = self.con_extra(lnk_real(self.APP_DIR, self.ARGS, "ico,0", **kw))
            nuevo = inicio_windows.lnk_con_arg(data)
            c = inicio_windows._lnk_cadenas(nuevo)
            self.assertEqual(c["args"], self.ARGS + " --oculta")
            self.assertEqual((c["workdir"], c["icon"]), (self.APP_DIR, "ico,0"))
            self.assertTrue(nuevo.endswith(self.EXTRA), kw)  # ExtraData intacto
            self.assertEqual(nuevo[:20], data[:20])
            self.assertEqual(nuevo[24:76], data[24:76])
            self.assertEqual(inicio_windows.lnk_con_arg(nuevo), nuevo)  # ya lo lleva: igual

    def test_sin_argumentos_los_pone(self):
        data = self.con_extra(lnk_real(self.APP_DIR, "", "ico,0"))  # a Tenca.bat (sin pythonw)
        self.assertNotIn("args", inicio_windows._lnk_cadenas(data))
        nuevo = inicio_windows.lnk_con_arg(data)
        c = inicio_windows._lnk_cadenas(nuevo)
        self.assertEqual(c, {"workdir": self.APP_DIR, "args": "--oculta", "icon": "ico,0"})
        self.assertTrue(struct.unpack_from("<I", nuevo, 20)[0] & 0x20)
        self.assertTrue(nuevo.endswith(self.EXTRA))

    def test_no_unicode(self):
        data = lnk_real(self.APP_DIR, self.ARGS, "ico", unicode=False)
        self.assertEqual(inicio_windows._lnk_cadenas(inicio_windows.lnk_con_arg(data))["args"], self.ARGS + " --oculta")

    def test_lo_que_no_es_un_lnk(self):
        for malo in (b"", b"lnk-1", b"no es un lnk" * 10, lnk_real(self.APP_DIR, self.ARGS)[:-30]):
            self.assertIsNone(inicio_windows.lnk_con_arg(malo), malo[:20])

    def test_el_argumento_lo_entiende_server(self):
        self.assertTrue(inicio_windows.arranque_de_windows(["server.py", "--oculta"]))
        with mock.patch.object(inicio_windows, "lanzado_desde_lnk", return_value=None):
            self.assertFalse(inicio_windows.arranque_de_windows(["server.py"]))

    def test_respaldo_el_lnk_de_la_carpeta_inicio(self):
        startup = "C:\\Users\\u\\AppData\\Roaming\\Microsoft\\Windows\\Start Menu\\Programs\\Startup"
        progs = "C:\\Users\\u\\AppData\\Roaming\\Microsoft\\Windows\\Start Menu\\Programs"
        self.assertTrue(inicio_windows.es_de_inicio(os.path.join(startup, "Tenca.lnk"), [startup]))
        self.assertFalse(inicio_windows.es_de_inicio(os.path.join(progs, "Tenca.lnk"), [startup, None]))
        self.assertFalse(inicio_windows.es_de_inicio(os.path.join(startup, "Tenca.exe"), [startup]))
        self.assertFalse(inicio_windows.es_de_inicio(None, [startup]))
        with mock.patch.object(inicio_windows, "lanzado_desde_lnk", return_value=os.path.join(startup, "Tenca.lnk")), \
                mock.patch.object(inicio_windows, "shell_folder", side_effect=lambda c: startup if c == 7 else None):
            self.assertTrue(inicio_windows.arranque_de_windows(["server.py"]))
        with mock.patch.object(inicio_windows, "lanzado_desde_lnk", return_value=os.path.join(progs, "Tenca.lnk")), \
                mock.patch.object(inicio_windows, "shell_folder", side_effect=lambda c: startup if c == 7 else None):
            self.assertFalse(inicio_windows.arranque_de_windows(["server.py"]))

    def test_fuera_de_windows_no_hay_lnk(self):
        with mock.patch.object(inicio_windows, "WINDOWS", False):
            self.assertIsNone(inicio_windows.lanzado_desde_lnk())


class CarpetaInicioTests(unittest.TestCase):
    """inicio_windows_poner/al_dia con .lnk del formato de verdad: la copia de la carpeta Inicio lleva --oculta, también
    la que dejó una versión anterior (sin el argumento) o la que acaba de copiar INSTALAR.bat tal cual."""

    def setUp(self):
        self.appdata = tempfile.mkdtemp(prefix="tenca-appdata-")
        self.addCleanup(shutil.rmtree, self.appdata, True)
        self.progs = os.path.join(self.appdata, "Microsoft", "Windows", "Start Menu", "Programs")
        os.makedirs(os.path.join(self.progs, "Startup"))
        for p in (mock.patch.dict(os.environ, {"APPDATA": self.appdata}),
                  mock.patch.object(inicio_windows, "WINDOWS", True), mock.patch.object(inicio_windows, "log"),
                  mock.patch.object(inicio_windows, "shell_folder", return_value=None)):
            p.start()
            self.addCleanup(p.stop)
        self.origen = os.path.join(self.progs, f"{server.APP_NAME}.lnk")
        self.destino = os.path.join(self.progs, "Startup", f"{server.APP_NAME}.lnk")
        self.data = lnk_real(APP, '"' + os.path.join(APP, "server.py") + '"', "ico,0")
        with open(self.origen, "wb") as f:
            f.write(self.data)

    def args_destino(self):
        with open(self.destino, "rb") as f:
            return inicio_windows._lnk_cadenas(f.read())["args"]

    def test_activar_pone_oculta(self):
        self.assertIs(inicio_windows.inicio_windows_poner(True), True)
        self.assertTrue(self.args_destino().endswith(" --oculta"))
        with open(self.origen, "rb") as f:
            self.assertEqual(f.read(), self.data)  # el del menú Inicio, sin tocar: abre la ventana
        self.assertTrue(inicio_windows._lnk_apunta_a(self.destino, APP))  # sigue siendo de esta copia
        self.assertFalse(any(n.endswith(".tmp") for n in os.listdir(os.path.dirname(self.destino))))

    def test_el_de_una_version_anterior_se_pone_al_dia(self):
        shutil.copy2(self.origen, self.destino)  # lo que dejaba la versión anterior (y lo que copia INSTALAR.bat)
        inicio_windows.inicio_windows_al_dia()
        self.assertTrue(self.args_destino().endswith(" --oculta"))
        inicio_windows.log.assert_called()
        inicio_windows.log.reset_mock()
        antes = os.stat(self.destino).st_mtime_ns
        inicio_windows.inicio_windows_al_dia()  # ya está: no se vuelve a escribir
        inicio_windows.log.assert_not_called()
        self.assertEqual(os.stat(self.destino).st_mtime_ns, antes)

    def test_desactivado_sigue_sin_ponerse(self):
        inicio_windows.inicio_windows_al_dia()
        self.assertFalse(os.path.exists(self.destino))

    def test_cambia_el_del_menu_inicio(self):
        inicio_windows.inicio_windows_poner(True)
        otro = lnk_real(APP, '"' + os.path.join(APP, "server.py") + '" ', "otro,0")
        with open(self.origen, "wb") as f:
            f.write(otro)
        inicio_windows.inicio_windows_al_dia()
        with open(self.destino, "rb") as f:
            c = inicio_windows._lnk_cadenas(f.read())
        self.assertEqual((c["icon"], c["args"].split()[-1]), ("otro,0", "--oculta"))


@unittest.skipUnless(sys.platform == "win32" and shutil.which("powershell.exe"), "solo en Windows (PowerShell 5.1)")
class LnkDeVerdadWindowsTests(unittest.TestCase):
    """Con accesos directos de verdad (WScript.Shell y el Set-AccesoDirecto del instalador, con su AppUserModelID): el
    parche de --oculta lo leen igual Windows y la shell, y al abrir un .lnk la shell dice cuál en STARTUPINFO (el
    respaldo de arranque_de_windows)."""

    FUNCS = ["Same-Path", "Test-Instalacion", "Get-LnkInfo", "Get-LnkAntiguos", "Remove-LnkAntiguos",
             "Set-ShortcutAppId", "Set-AccesoDirecto"]

    def setUp(self):
        from test_tenca import INSTALAR, SAY, q, write
        from test_desinstalar import run_ps_functions
        self.INSTALAR, self.SAY, self.q, self.run_ps = INSTALAR, SAY, q, run_ps_functions
        self.base = os.path.realpath(tempfile.mkdtemp(prefix="tenca-lnk-win-"))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.app = os.path.join(self.base, "Tenca", "_app")
        write(os.path.join(self.app, "server.py"))
        self.pyw = os.path.join(self.base, "Python", "pythonw.exe")
        write(self.pyw)

    def leer(self, path):
        out = self.run_ps(self.INSTALAR, [], "$s = (New-Object -ComObject WScript.Shell).CreateShortcut("
                          + self.q(path) + "); Write-Output ('TP=' + $s.TargetPath); Write-Output ('AR=' + "
                          "$s.Arguments); Write-Output ('WD=' + $s.WorkingDirectory); Write-Output ('IC=' + "
                          "$s.IconLocation)")
        return dict(re.findall(r"^(TP|AR|WD|IC)=(.*)$", out, re.M))

    def test_el_de_inicio_lleva_oculta_y_lo_demas_igual(self):
        progs = os.path.join(self.base, "Programas")
        os.makedirs(progs)  # el menú Inicio existe siempre; WScript.Shell no crea la carpeta
        out = self.run_ps(self.INSTALAR, self.FUNCS,
                          self.SAY + "$AppName = 'Tenca'; $LegacyNames = @(); $LegacyArranque = @(); "
                          "$AppId = 'Bernardo.Chuleta'; $Launcher = 'ABRIR TENCA.bat'; $script:antes = ''; "
                          "Set-AccesoDirecto " + self.q(progs) + " " + self.q(self.app) + " " + self.q(self.pyw)
                          + " $true")
        origen = os.path.join(progs, "Tenca.lnk")
        self.assertTrue(os.path.isfile(origen), out)
        destino = os.path.join(self.base, "Inicio", "Tenca.lnk")
        inicio_windows._escribir_copia(origen, destino)
        a, b = self.leer(origen), self.leer(destino)
        self.assertEqual(b["AR"], a["AR"] + " --oculta", (a, b))
        self.assertEqual((b["TP"], b["WD"], b["IC"]), (a["TP"], a["WD"], a["IC"]))
        with open(origen, "rb") as f1, open(destino, "rb") as f2:
            d1, d2 = f1.read(), f2.read()
        aumid = "Bernardo.Chuleta".encode("utf-16-le")
        if aumid in d1:  # el AppUserModelID (bloque de ExtraData) sigue: la barra de tareas la agrupa igual
            self.assertIn(aumid, d2)
        self.assertEqual(d2[-len(d1) // 3:], d1[-len(d1) // 3:])  # la cola del fichero (ExtraData), intacta
        self.assertTrue(inicio_windows._lnk_apunta_a(destino, self.app))

    def test_la_shell_dice_con_que_lnk_se_abre(self):
        salida = os.path.join(self.base, "salida.txt")
        sonda = os.path.join(self.base, "sonda.py")
        with open(sonda, "w", encoding="utf-8") as f:
            f.write(f"import sys\nsys.path.insert(0, {APP!r})\nimport inicio_windows\n"
                    f"open({salida!r}, 'w', encoding='utf-8').write(repr(inicio_windows.lanzado_desde_lnk()))\n")
        lnk = os.path.join(self.base, "Inicio", "Sonda.lnk")
        os.makedirs(os.path.dirname(lnk))
        out = self.run_ps(self.INSTALAR, [], "$s = (New-Object -ComObject WScript.Shell).CreateShortcut("
                          + self.q(lnk) + "); $s.TargetPath = " + self.q(sys.executable) + "; $s.Arguments = "
                          + self.q('"' + sonda + '"') + "; $s.WorkingDirectory = " + self.q(self.base)
                          + "; $s.WindowStyle = 7; $s.Save(); Start-Process -FilePath " + self.q(lnk))
        fin = time.time() + 60
        while time.time() < fin and not os.path.isfile(salida):
            time.sleep(0.3)
        time.sleep(0.5)
        self.assertTrue(os.path.isfile(salida), out)
        with open(salida, encoding="utf-8") as f:
            visto = f.read()
        print(f"\n  STARTUPINFO.lpTitle al abrir un .lnk: {visto}")
        import ast
        visto = ast.literal_eval(visto)
        self.assertEqual(os.path.normcase(visto or ""), os.path.normcase(lnk))
        self.assertTrue(inicio_windows.es_de_inicio(visto, [os.path.dirname(lnk)]))


# ----------------------------------------------------------------------------- de punta a punta (server.py)
# CHULETA_FALSO_ANTES: s que tarda el intérprete antes de `import server` (un runner cargado, los .pyc en frío)
LAUNCHER = 'import os, time\ntime.sleep(float(os.environ.get("CHULETA_FALSO_ANTES") or 0))\n' + doble.LAUNCHER.replace(
    '"--data", os.environ["CHULETA_FALSO_DATOS"]]',
    '"--data", os.environ["CHULETA_FALSO_DATOS"]] + os.environ.get("CHULETA_FALSO_ARGS", "").split()').replace(
    "def open_ui(token=None):", "def open_ui(token=None, inicio=False):")  # también el Edge del arranque
# CHULETA_FALSO_IMPORTAR_HASTA: importar pywebview no acaba hasta que existe ese fichero (la prueba abre la puerta
# cuando le toca, en vez de apostar por un plazo)
_IMPORTAR = 'time.sleep(_d("CHULETA_FALSO_IMPORTAR"))'
FAKE = doble.FAKE_WEBVIEW.replace(
    "    w = Window(title, url)\n",
    "    w = Window(title, url)\n    _rec(\"oculta\" if kw.get(\"hidden\") else \"visible\")\n").replace(
    _IMPORTAR, "_hasta, _fin = os.environ.get(\"CHULETA_FALSO_IMPORTAR_HASTA\"), time.time() + 180\n"
    "while _hasta and not os.path.exists(_hasta) and time.time() < _fin:\n    time.sleep(0.05)\n" + _IMPORTAR)


# si cambian los de test_doble_apertura, que se vea aquí
assert "inicio=False" in LAUNCHER and "CHULETA_FALSO_ARGS" in LAUNCHER and FAKE != doble.FAKE_WEBVIEW
assert "CHULETA_FALSO_IMPORTAR_HASTA" in FAKE and "server.main()" in LAUNCHER


class _Arranques(doble.Arranques):
    def lanzar(self, **extra):
        out = open(os.path.join(self.dir, f"consola{len(self.procs)}.txt"), "wb")
        env = dict(self.env, **{k.upper(): str(v) for k, v in extra.items()})
        p = subprocess.Popen([sys.executable, "-c", LAUNCHER], cwd=self.env["CHULETA_FALSO_APP"], stdout=out,
                             stderr=subprocess.STDOUT, env=env)
        p.t0, p.out = time.time(), out
        self.procs.append(p)
        return p

    def mostrar(self):
        """POST /api/mostrar, como el icono de la bandeja o la propia app (avisos, fin de llamada)."""
        import urllib.request
        with open(os.path.join(self.datos, "sesion.token"), encoding="utf-8") as f:
            token = f.read().strip()
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/mostrar", data=b"{}", method="POST",
                                     headers={"X-Chuleta-Token": token, "X-Audios": "1",
                                              "Content-Type": "application/json"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10) as r:
            return json.load(r)


class ArranqueOcultoE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="tenca-oculta-")
        cls.app_dir = os.path.join(cls.tmp, "Tenca", "_app")
        shutil.copytree(os.path.join(REPO, "_app"), cls.app_dir, ignore=shutil.ignore_patterns("__pycache__"))
        cls.fake_dir = os.path.join(cls.tmp, "falso")
        os.makedirs(os.path.join(cls.fake_dir, "webview"))
        with open(os.path.join(cls.fake_dir, "webview", "__init__.py"), "w", encoding="utf-8") as f:
            f.write(FAKE)
        cls.sin_webview = os.path.join(cls.tmp, "sin-webview")  # sin pywebview: la app va a Edge
        os.makedirs(os.path.join(cls.sin_webview, "webview"))  # (en windows-real el de verdad está instalado)
        with open(os.path.join(cls.sin_webview, "webview", "__init__.py"), "w", encoding="utf-8") as f:
            f.write("raise ImportError('pywebview no está (prueba)')\n")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def arranques(self, fake=None):
        a = _Arranques(self.tmp, self.app_dir, fake or self.fake_dir)
        self.addCleanup(a.cerrar)
        return a

    def test_oculta_no_abre_y_el_acceso_directo_la_ensena(self):
        a = self.arranques()
        p1 = a.lanzar(chuleta_falso_args="--oculta")
        self.assertTrue(a.esperar(lambda: a.eventos_de("ventana"), 90), a.log()[-3000:])
        time.sleep(1.5)
        self.assertEqual(len(a.eventos_de("oculta")), 1, a.log()[-3000:])
        self.assertEqual(a.eventos_de("visible") + a.eventos_de("show") + a.eventos_de("edge"), [])
        self.assertIn("queda en la bandeja", a.log())
        # otro arranque con Windows (p. ej. dos accesos directos en Inicio) con la app abierta: nada
        p2 = a.lanzar(chuleta_falso_args="--oculta")
        self.assertTrue(a.esperar(lambda: p2.poll() is not None, 60))
        self.assertEqual(p2.returncode, 0)
        time.sleep(1.0)
        self.assertEqual(a.eventos_de("show"), [], a.log()[-3000:])
        self.assertIn("ya estaba abierta; no se enseña", a.log())
        # el acceso directo de siempre (menú Inicio, ABRIR TENCA.bat): se enseña
        p3 = a.lanzar()
        self.assertTrue(a.esperar(lambda: p3.poll() is not None, 60))
        self.assertTrue(a.esperar(lambda: a.eventos_de("show"), 20), a.log()[-3000:])
        self.assertEqual(a.eventos_de("edge"), [])
        # lo que la app abre por su cuenta (aviso de fin de llamada, «Cambiar» del aviso flotante): /api/mostrar
        n = len(a.eventos_de("show"))
        self.assertTrue(a.mostrar().get("ok"))
        self.assertTrue(a.esperar(lambda: len(a.eventos_de("show")) > n, 20))
        self.assertIsNone(p1.poll())

    def test_a_mano_mientras_la_oculta_aun_no_contesta(self):
        """Al entrar en Windows la copia oculta tarda más de lo que espera el acceso directo (8 s) en
        contestar; el clic a mano no se pierde: la ventana sale al crearse.

        Sin plazos: la copia a mano se lanza cuando la oculta YA tiene la marca de instancia, y la oculta no contesta
        hasta que la a mano ha terminado (la puerta). Antes se lanzaba 1 s después y, en un runner lento (los .pyc en
        frío los compila la primera copia), la a mano cogía la marca primero: la oculta salía con «ya estaba abierta»
        y la a mano se quedaba como la app, sin terminar (runs 47801020003 y 47837531463). CHULETA_FALSO_ANTES lo
        reproduce en cada pasada: con la espera de 1 s, esta prueba cae siempre."""
        a = self.arranques()
        puerta = os.path.join(a.dir, "importar.sigue")
        p1 = a.lanzar(chuleta_falso_args="--oculta", chuleta_falso_antes=2, chuleta_falso_importar_hasta=puerta)
        self.assertTrue(a.esperar(lambda: instancia.instance_holder(a.datos, a.port)[0] == p1.pid, 90),
                        a.log()[-3000:])
        p2 = a.lanzar()  # el menú Inicio, a mano
        self.assertTrue(a.esperar(lambda: p2.poll() is not None, 60), a.log()[-3000:])
        self.assertEqual(p2.returncode, 0, a.log()[-3000:])
        self.assertIn("otra copia tiene la marca y no contesta", a.log())
        self.assertEqual(a.eventos_de("ventana"), [])  # la oculta aún no ha creado su ventana
        with open(puerta, "w", encoding="utf-8"):
            pass
        self.assertTrue(a.esperar(lambda: a.eventos_de("ventana"), 90), a.log()[-3000:])
        self.assertTrue(a.esperar(lambda: a.eventos_de("show"), 20), a.log()[-3000:])
        self.assertEqual(len(a.eventos_de("oculta")), 1)
        self.assertEqual(a.eventos_de("edge"), [])
        self.assertIn("mientras arrancaba: se enseña", a.log())
        self.assertIsNone(p1.poll())

    def test_sin_ventana_propia_oculta_no_abre_edge(self):
        a = self.arranques(self.sin_webview)
        a.lanzar(chuleta_falso_args="--oculta")
        self.assertTrue(a.esperar(lambda: "sin ventana propia, no se abre Edge" in a.log(), 90), a.log()[-3000:])
        time.sleep(1.5)
        self.assertEqual(a.eventos_de("edge"), [])
        # pero no invisible: un aviso de Tenca, una vez, dice que está en marcha (fuera de Windows notify va al log)
        self.assertEqual(a.log().count("aviso de que está en marcha"), 1, a.log()[-3000:])
        if sys.platform != "win32":
            self.assertIn("aviso: Tenca está en marcha", a.log())
        b = self.arranques(self.sin_webview)  # control: sin --oculta, Edge como siempre
        b.lanzar()
        self.assertTrue(b.esperar(lambda: b.eventos_de("edge"), 90), b.log()[-3000:])
        self.assertNotIn("aviso de que está en marcha", b.log())


if __name__ == "__main__":
    unittest.main()
