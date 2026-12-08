# -*- coding: utf-8 -*-
"""La píldora flotante mientras se graba (pildora.py en Windows, mac_pildora.py en macOS).

1. Lo puro: el nivel desde los dB del micro y del audio del ordenador (el micro silenciado no cuenta), las barras, el
   tiempo, la posición de serie (a la derecha, a un tercio de la altura, dentro del área de trabajo), crecer hacia
   dentro al enseñar el tiempo, clic frente a arrastre y la posición recordada.
2. El lanzador: una sola a la vez, la de Tk fuera de macOS y la de AppKit en macOS, con «Al compartir pantalla».
3. El servidor: cualquier grabación la abre (también la continuación de una cortada), parar la quita, sin ventana
   propia no sale, y /api/rec/status manda el ajuste y el tema mientras se graba.
4. La ventana de verdad contra un servidor falso: aparece encima sin quitar el foco ni salir al compartir pantalla,
   las barras se mueven con el sonido, el tiempo al pasar el ratón, el clic abre Tenca, se arrastra y se recuerda, y
   se va al parar o si la app se cierra. Tk en Windows (y en Linux con pantalla); AppKit en macOS con pyobjc. Donde no
   se puede abrir una ventana se salta, salvo en Windows y con TENCA_PRUEBAS_PILDORA_MAC=1 (la CI de macOS), que fallan.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from support import APP, REPO, TempTree, server

import app_grabar  # noqa: E402
import pildora  # noqa: E402
import recording  # noqa: E402

FAKE_REC = os.path.join(REPO, "tests", "fake_recorder", "recorder.py")


def esperar(cond, tope=15.0, paso=0.05):
    fin = time.time() + tope
    while time.time() < fin:
        r = cond()
        if r:
            return r
        time.sleep(paso)
    return None


# ----------------------------------------------------------------------------- 1. lo puro

class LogicaTests(unittest.TestCase):
    def test_nivel_el_mas_alto_y_sin_el_micro_silenciado(self):
        self.assertEqual(pildora.nivel_de({"mic": {"db": -60}, "sys": {"db": -100}}), 0.0)
        self.assertAlmostEqual(pildora.nivel_de({"mic": {"db": -30}, "sys": {"db": -50}}), 0.5)
        self.assertAlmostEqual(pildora.nivel_de({"mic": {"db": -50}, "sys": {"db": -15}}), 0.75)
        self.assertEqual(pildora.nivel_de({"mic": {"db": 3}}), 1.0)
        # el micro silenciado en Tenca: solo cuenta lo que suena en el ordenador
        self.assertAlmostEqual(pildora.nivel_de({"mic": {"db": -6}, "sys": {"db": -45}, "mic_muted": True}), 0.25)
        for raro in (None, {}, {"mic": None}, {"mic": {"db": "x"}}, {"mic": {"db": float("nan")}},
                     {"mic": {"db": True}}, "texto"):
            self.assertEqual(pildora.nivel_de(raro), 0.0, raro)

    def test_suavizar_sube_rapido_y_baja_despacio(self):
        sube = pildora.suavizar(0.0, 1.0)
        baja = pildora.suavizar(1.0, 0.0)
        self.assertGreater(sube, 1.0 - baja)
        self.assertTrue(0 < sube < 1 and 0 < baja < 1)

    def test_barras(self):
        quieto = [pildora.barras(0.0, t) for t in (0, 0.3, 1.7)]
        self.assertEqual(len(quieto[0]), pildora.N_BARRAS)
        self.assertTrue(all(q == quieto[0] for q in quieto), "en silencio no se mueven")
        minimo = pildora.BARRA_MIN / pildora.BARRA_MAX
        self.assertTrue(all(abs(a - minimo) < 1e-3 for a in quieto[0]))
        alto = pildora.barras(1.0, 0.5)
        self.assertTrue(all(minimo <= a <= 1.0 for a in alto))
        self.assertGreater(sum(alto), sum(pildora.barras(0.3, 0.5)))
        self.assertNotEqual(pildora.barras(0.8, 0.1), pildora.barras(0.8, 0.4), "con sonido se mueven")
        # la del centro, la más alta (de media)
        medias = [sum(pildora.barras(1.0, t / 10)[i] for t in range(100)) for i in range(pildora.N_BARRAS)]
        self.assertEqual(medias.index(max(medias)), pildora.N_BARRAS // 2)

    def test_tiempo(self):
        self.assertEqual(pildora.fmt_tiempo(0), "0:00")
        self.assertEqual(pildora.fmt_tiempo(7), "0:07")
        self.assertEqual(pildora.fmt_tiempo(754), "12:34")
        self.assertEqual(pildora.fmt_tiempo(3723), "1:02:03")
        self.assertEqual(pildora.fmt_tiempo(-5), "0:00")
        self.assertEqual(pildora.segundos_de({"started": 1000.0, "t": 3}, ahora=1075.4), 75)
        self.assertEqual(pildora.segundos_de({"t": 12.9}), 12)
        self.assertEqual(pildora.segundos_de({"started": True, "t": 4}), 4)
        self.assertEqual(pildora.segundos_de(None), 0)

    def test_posicion_de_serie(self):
        area = (0, 0, 1920, 1040)  # 1080 con la barra de tareas abajo
        x, y = pildora.posicion_de_serie(area, 84, 34)
        self.assertEqual(x + 84, 1920 - pildora.MARGEN)  # a la derecha, libre la barra de desplazamiento (17 px)
        self.assertEqual(y, 1040 // 3 - 17)  # a un tercio: ni los botones de cerrar ni los avisos de abajo
        # el aviso de llamada y el de fin de llamada van abajo en el centro: la píldora no los toca
        self.assertLess(y + 34, 1040 - 200)
        self.assertGreater(x, 1920 // 2 + 430 // 2)
        # un área que no empieza en 0 (barra de tareas arriba, otro monitor) y una diminuta: siempre dentro
        x, y = pildora.posicion_de_serie((100, 48, 1380, 800), 84, 34)
        self.assertTrue(100 <= x and x + 84 <= 1380 and 48 <= y and y + 34 <= 800)
        self.assertEqual(pildora.posicion_de_serie((0, 0, 60, 20), 84, 34), (0, 0))

    def test_encajar(self):
        area = (0, 0, 1000, 700)
        self.assertEqual(pildora.encajar(5000, -30, 84, 34, area), (916, 0))
        self.assertEqual(pildora.encajar(-10, 900, 84, 34, area), (0, 666))
        self.assertEqual(pildora.encajar(300, 200, 84, 34, area), (300, 200))

    def test_clic_o_arrastre(self):
        self.assertTrue(pildora.es_clic(0, 0))
        self.assertTrue(pildora.es_clic(3, -3))
        self.assertFalse(pildora.es_clic(4, 0))
        self.assertFalse(pildora.es_clic(0, -12))
        self.assertTrue(pildora.es_clic(7, 7, umbral=8))  # con la escala del monitor

    def test_crece_hacia_dentro(self):
        area = (0, 0, 1000, 700)
        # a la derecha: crece hacia la izquierda (el borde de la derecha no se mueve) y al encoger vuelve
        self.assertEqual(pildora.x_al_crecer(892, 84, 140, area), 836)
        self.assertEqual(pildora.x_al_crecer(836, 140, 84, area), 892)
        # a la izquierda: hacia la derecha
        self.assertEqual(pildora.x_al_crecer(20, 84, 140, area), 20)
        self.assertEqual(pildora.x_al_crecer(20, 140, 84, area), 20)
        # nunca fuera
        self.assertEqual(pildora.x_al_crecer(940, 60, 140, area), 860)

    def test_posicion_recordada(self):
        d = tempfile.mkdtemp(prefix="tenca-pildora-")
        self.addCleanup(shutil.rmtree, d, True)
        self.assertIsNone(pildora.leer_posicion(d))
        self.assertTrue(pildora.guardar_posicion(d, 120.7, 300))
        self.assertEqual(pildora.leer_posicion(d), (120, 300))
        for malo in ("{", '{"x": "a", "y": 1}', '{"x": true, "y": 1}', "[1, 2]"):
            with open(os.path.join(d, pildora.POSICION), "w", encoding="utf-8") as f:
                f.write(malo)
            self.assertIsNone(pildora.leer_posicion(d), malo)
        self.assertFalse(pildora.guardar_posicion(os.path.join(d, "no", "existe"), 1, 2))

    def test_ajustes_vivos(self):
        self.assertEqual(pildora.ajustes_vivos({"pildora": {"ocultar": False, "aspecto": "claro"}}), (False, "claro"))
        self.assertEqual(pildora.ajustes_vivos({"pildora": {"ocultar": "no", "aspecto": "rosa"}}), (None, None))
        self.assertEqual(pildora.ajustes_vivos({"recording": True}), (None, None))
        self.assertEqual(pildora.ajustes_vivos(None), (None, None))

    def test_textos(self):
        self.assertEqual(pildora.TITULO, "Tenca está grabando · clic para abrir")


# ----------------------------------------------------------------------------- 2. el lanzador

class _Proc:
    def __init__(self, *a, **k):
        self.args, self.kw, self.vivo, self.terminado = a, k, True, False

    def poll(self):
        return None if self.vivo else 0

    def terminate(self):
        self.terminado, self.vivo = True, False


class LanzadorTests(unittest.TestCase):
    def test_una_sola_y_cerrar(self):
        lz, hechos = pildora.Lanzador(), []

        def popen(cmd, **kw):
            p = _Proc(cmd, **kw)
            hechos.append(p)
            return p
        with mock.patch.object(pildora.subprocess, "Popen", popen):
            self.assertTrue(lz.abrir(8765, APP, "/datos", "claro", True))
            self.assertTrue(lz.abrir(8765, APP, "/datos", "claro", True))
            self.assertEqual(len(hechos), 1, "con una viva no se lanza otra")
            lz.cerrar()
            self.assertTrue(hechos[0].terminado)
            self.assertFalse(lz.viva())
            self.assertTrue(lz.abrir(8765, APP, "/datos"))
            self.assertEqual(len(hechos), 2)
            hechos[1].vivo = False  # se fue sola (dejó de grabarse): la siguiente grabación abre otra
            self.assertTrue(lz.abrir(8765, APP, "/datos"))
            self.assertEqual(len(hechos), 3)
            lz.cerrar()
            lz.cerrar()  # dos veces no pasa nada

    def test_sin_poder_lanzarla(self):
        lz = pildora.Lanzador()
        with mock.patch.object(pildora.subprocess, "Popen", side_effect=OSError("no")):
            self.assertFalse(lz.abrir(8765, APP, "/datos"))
        self.assertFalse(lz.viva())

    def test_comando(self):
        lz = pildora.Lanzador()
        c = lz.comando(9000, APP, "/d", "oscuro", True, python="py")
        self.assertEqual(c[0], "py")
        self.assertEqual(os.path.basename(c[1]), "mac_pildora.py" if sys.platform == "darwin" else "pildora.py")
        self.assertTrue(os.path.isfile(c[1]))
        self.assertIn("--ocultar-captura", c)
        self.assertIn("--aspecto=oscuro", c)
        self.assertIn("--datos=/d", c)
        self.assertEqual(c[c.index("--puerto") + 1], "9000")
        sin = lz.comando(9000, APP, "/d", "rosa", False)
        self.assertNotIn("--ocultar-captura", sin)
        self.assertIn("--aspecto=windows", sin)
        # lo que se le pasa lo entiende (las dos comparten argumentos)
        args, resto = pildora.argumentos().parse_known_args(c[2:])
        self.assertEqual((args.puerto, args.datos, args.aspecto, args.ocultar_captura, resto),
                         (9000, "/d", "oscuro", True, []))

    def test_disponible(self):
        import importlib.util
        esperado = importlib.util.find_spec("AppKit" if sys.platform == "darwin" else "tkinter") is not None
        self.assertEqual(pildora.disponible(), esperado)


# ----------------------------------------------------------------------------- 3. el servidor

class _LanzadorFalso:
    def __init__(self):
        self.abiertas, self.cierres, self.vivo = [], 0, False

    def abrir(self, puerto, app_dir, datos, aspecto="windows", ocultar=True, python=None, creationflags=0):
        self.abiertas.append({"puerto": puerto, "app_dir": app_dir, "datos": datos, "aspecto": aspecto,
                              "ocultar": ocultar})
        self.vivo = True
        return True

    def cerrar(self):
        self.cierres += 1
        self.vivo = False


class ServidorTests(TempTree):
    """rec_start/rec_stop de verdad con la grabadora de mentira (como test_grabadora.CorteServidorTests)."""

    def setUp(self):
        super().setUp()
        shutil.copy(FAKE_REC, os.path.join(self.app_dir, "recorder.py"))
        os.makedirs(os.path.join(self.root, "Alfa"), exist_ok=True)
        self.ctl = os.path.join(self.tmp, "ctl.json")
        self.lz = _LanzadorFalso()
        for p in (mock.patch.dict(os.environ, FAKE_REC_CTL=self.ctl, CHULETA_PRUEBAS_PILDORA="1"),
                  mock.patch.object(app_grabar, "PILDORA", self.lz),
                  mock.patch.object(pildora, "disponible", lambda: True),
                  mock.patch.object(server, "notify", lambda t, b: None),
                  mock.patch.object(recording, "notify", lambda t, b: None),
                  mock.patch.object(server, "cue", lambda *a: None),
                  mock.patch.object(server, "log"), mock.patch.object(recording, "log"),
                  mock.patch.object(recording.Cortes, "REINTENTO_S", 0.3)):
            p.start()
            self.addCleanup(p.stop)
        self.ctl_(modos=["vive"])
        from test_carpetas import make_app
        import directo_avisos
        a = self.a = make_app(self)
        a.toggle_lock, a.meeting, a.parada_auto = threading.Lock(), None, None
        a.fin_llamada, a.siguiente, a._siguiente_cache = directo_avisos.FinDeLlamada(), None, (0.0, None)
        import calendario
        a.vigia = calendario.Vigia()  # sin reunión en curso
        self.addCleanup(self.parar)

    def ctl_(self, **kw):
        with open(self.ctl, "w", encoding="utf-8") as f:
            json.dump(dict({"runs": os.path.join(self.tmp, "arranques.txt"), "muere_s": 0.8}, **kw), f)

    def parar(self):
        r = self.a.rec
        if r and r.alive():
            r.stop(timeout=5)

    def start(self):
        return self.a.rec_start({"mic": "default", "sys": "all", "folder": "Alfa", "live": False,
                                 "preset": "medium", "name": "Comité", "vocab": ""})

    def test_grabar_la_abre_y_parar_la_quita(self):
        self.start()
        self.assertEqual(len(self.lz.abiertas), 1)
        x = self.lz.abiertas[0]
        self.assertEqual((x["puerto"], x["datos"], x["ocultar"]), (server.PORT, self.data_dir, True))
        st = self.a.rec_status({})
        self.assertTrue(st["recording"])
        self.assertEqual(st["pildora"], {"ocultar": True, "aspecto": "windows"})
        # el ajuste cambia mientras se graba: la píldora lo lee en el estado
        self.a.settings.update(lambda d: d.update(ocultar_al_compartir=False, tema="claro"))
        self.assertEqual(self.a.rec_status({})["pildora"], {"ocultar": False, "aspecto": "claro"})
        self.a.rec_stop({})
        self.assertEqual(self.lz.cierres, 1)
        self.assertNotIn("pildora", self.a.rec_status({}))

    def test_la_continuacion_de_una_cortada_tambien(self):
        self.ctl_(modos=["muere", "vive"])
        self.start()
        # la continuación abre la suya en cuanto graba (la de antes se fue al ver que ya no se grababa)
        self.assertTrue(esperar(lambda: len(self.lz.abiertas) == 2), self.lz.abiertas)
        self.assertTrue(self.a.rec.path.endswith("(continuación).wav"))

    def test_sin_ventana_propia_no_sale(self):
        with mock.patch.dict(os.environ, CHULETA_PRUEBAS_PILDORA=""), mock.patch.object(app_grabar, "WINDOW", None):
            self.start()
        self.assertEqual(self.lz.abiertas, [])

    def test_con_la_ventana_propia_sale(self):
        with mock.patch.dict(os.environ, CHULETA_PRUEBAS_PILDORA=""), \
                mock.patch.object(app_grabar, "WINDOW", object()):
            self.start()
        self.assertEqual(len(self.lz.abiertas), 1)

    def test_si_falla_no_toca_la_grabacion(self):
        def mal(*a, **k):
            raise RuntimeError("roto")
        self.lz.abrir = mal
        with mock.patch.object(app_grabar, "log_exc"):
            r = self.start()
        self.assertTrue(r["path"])
        self.assertTrue(self.a.rec.alive())

    def test_al_cerrar_tenca(self):
        self.start()
        with mock.patch.object(self.a.jobs, "flush_outputs", lambda: None, create=True), \
                mock.patch.object(self.a.jobs, "shutdown", lambda: None, create=True):
            self.a.shutdown_prepare()
        self.assertGreaterEqual(self.lz.cierres, 1)


# ----------------------------------------------------------------------------- 4. la ventana de verdad

class _Estado(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, d):
        b = json.dumps(d).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        s = self.server
        s.gets += 1
        db = -8.0 if int(time.time() * 3) % 2 else -48.0  # sube y baja: las barras se mueven
        self._json({"recording": s.grabando, "started": s.t0, "t": time.time() - s.t0, "mic": {"db": db},
                    "sys": {"db": -80.0}, "pildora": {"ocultar": s.ocultar, "aspecto": "oscuro"}})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.server.posts.append((self.path, self.rfile.read(n).decode("utf-8", "replace")))
        self._json({"ok": True})


class _VentanaBase:
    GUION = ""
    OBLIGATORIA = False

    def setUp(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), _Estado)
        self.srv.grabando, self.srv.ocultar, self.srv.t0 = True, True, time.time() - 75
        self.srv.posts, self.srv.gets = [], 0
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        # antes que server_close (van al revés): cerrar el socket con serve_forever vivo da WinError 10038 en Windows
        self.addCleanup(self.parar_servidor)
        self.tmp = tempfile.mkdtemp(prefix="tenca-pildora-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.est = os.path.join(self.tmp, "estado.json")
        self.parado = False

    def parar_servidor(self):
        if not self.parado:
            self.parado = True
            self.srv.shutdown()

    def lanzar(self, *extra):
        cmd = [self.python(), os.path.join(APP, self.GUION), "--puerto", str(self.srv.server_address[1]),
               f"--datos={self.tmp}", "--estado", self.est, "--aspecto", "oscuro", *extra]
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
        self.addCleanup(lambda: p.poll() is None and p.kill())
        return p

    def python(self):
        return sys.executable

    def leer(self, cond, tope=20):
        def go():
            try:
                with open(self.est, encoding="utf-8") as f:
                    e = json.load(f)
                return e if cond(e) else None
            except (OSError, ValueError):
                return None
        return esperar(go, tope, 0.1)

    def abierta(self, p):
        e = self.leer(lambda e: e.get("visible") or e.get("en_pantalla"))
        if e is None:
            p.kill()
            out, err = p.communicate(timeout=10)
            if '"error"' in out and not self.OBLIGATORIA:
                self.skipTest(f"aquí no se puede abrir la ventana: {out.strip()[:200]}")
            self.fail(f"la píldora no se ha abierto: {out[-500:]} {err[-800:]}")
        return e

    def fin(self, p, tope=10):
        out, err = p.communicate(timeout=tope)
        lineas = [x for x in out.splitlines() if x.strip().startswith("{")]
        self.assertTrue(lineas, (out, err[-800:]))
        return json.loads(lineas[-1])

    def comprobar_recorrido(self, e0):
        """Lo común: barras que se mueven, el tiempo al pasar el ratón, el clic, el arrastre y la salida al parar."""
        self.assertTrue(e0["logo"])
        self.assertEqual(e0["tema"], "oscuro")
        self.assertIn("grabando", e0["titulo"])
        distintas = self.leer(lambda e: e["barras"] != e0["barras"] and e["nivel"] > 0.2, 10)
        self.assertIsNotNone(distintas, f"las barras no se mueven con el sonido: {e0['barras']}")
        self.assertFalse(e0["tiempo_visible"])
        con = self.leer(lambda e: e["tiempo_visible"], 10)
        self.assertIsNotNone(con, "el tiempo no aparece al pasar el ratón")
        self.assertRegex(con["tiempo"], r"^1:1\d$")  # empezó hace 75 s
        self.assertGreater(con["pedido"][2], e0["pedido"][2], "crece para enseñar el tiempo")
        # crece hacia dentro: el borde derecho se queda donde estaba
        self.assertEqual(con["pedido"][0] + con["pedido"][2], e0["pedido"][0] + e0["pedido"][2])
        self.assertIsNotNone(esperar(lambda: any(pa == "/api/mostrar" for pa, _ in self.srv.posts), 10),
                             "el clic no ha pedido abrir Tenca")
        arr = self.leer(lambda e: e["arrastres"] >= 1, 10)
        self.assertIsNotNone(arr, "no se ha arrastrado")
        self.assertNotEqual(arr["pedido"][:2], con["pedido"][:2])
        self.assertIsNotNone(pildora.leer_posicion(self.tmp), "no recuerda dónde se dejó")
        self.assertEqual(arr["clics"], 1, "arrastrar no es un clic")
        return con

    def test_recorrido_y_se_va_al_parar(self):
        p = self.lanzar("--ocultar-captura", "--auto-hover-ms", "900", "--auto-clic-ms", "1600",
                        "--auto-arrastre-ms", "2300")
        e0 = self.abierta(p)
        self.comprobar_ventana(e0, ocultar=True)
        self.comprobar_recorrido(e0)
        # «Al compartir pantalla» cambia mientras se graba: al momento
        self.srv.ocultar = False
        self.assertIsNotNone(self.leer(lambda e: e["ocultar"] is False, 10))
        self.comprobar_ocultar(self.leer(lambda e: e["ocultar"] is False, 2), False)
        t = time.time()
        self.srv.grabando = False
        r = self.fin(p)
        self.assertEqual(r["resultado"], "parada")
        self.assertEqual((r["clics"], r["arrastres"]), (1, 1))
        self.assertLess(time.time() - t, 5)

    def test_se_va_si_la_app_se_cierra(self):
        self.srv.ocultar = False  # sin --ocultar-captura y con el ajuste apagado
        p = self.lanzar()
        e0 = self.abierta(p)
        self.comprobar_ocultar(e0, False)
        t = time.time()
        self.parar_servidor()
        r = self.fin(p, tope=15)
        self.assertEqual(r["resultado"], "sin-servidor")
        self.assertLess(time.time() - t, pildora.SIN_SERVIDOR_S + 6)

    def test_la_posicion_guardada_vale_la_proxima_vez(self):
        pildora.guardar_posicion(self.tmp, 40, 60)
        p = self.lanzar()
        e0 = self.abierta(p)
        area = e0["area_trabajo"]
        self.assertEqual(e0["pedido"][:2], [max(area[0], 40), max(area[1], 60)])
        self.srv.grabando = False
        self.assertEqual(self.fin(p)["resultado"], "parada")


@unittest.skipIf(sys.platform == "darwin", "en macOS la píldora es la de AppKit (MacVentanaTests)")
class TkVentanaTests(_VentanaBase, unittest.TestCase):
    """Tk de verdad. En Windows no se salta: si la ventana no se abre, falla."""
    GUION = "pildora.py"
    OBLIGATORIA = sys.platform == "win32"

    def comprobar_ventana(self, e, ocultar):
        self.assertTrue(e["visible"])
        area, (x, y, w, h) = e["area_trabajo"], e["pedido"]
        self.assertTrue(area[0] <= x and x + w <= area[2] and area[1] <= y and y + h <= area[3], e)
        if sys.platform == "win32":
            self.assertTrue(e["topmost"])
            self.assertTrue(e["noactivate"] and e["toolwindow"] and e["exstyle_topmost"], e)
            # no roba el foco: la ventana que estaba delante sigue delante (en un escritorio sin ventana activa, como
            # un runner vacío, que no la hemos cambiado), como el aviso de llamada (test_reunion_windows)
            self.assertNotEqual(e["activa_despues"], e["hwnd"], e)
            self.assertEqual(e["activa_despues"], e["activa_antes"], e)
            self.comprobar_ocultar(e, ocultar)

    def comprobar_ocultar(self, e, ocultar):
        if sys.platform != "win32":
            return
        import window
        if not window.capture_support()[0]:
            self.assertIsNone(e["afinidad"])
            return
        self.assertEqual(e["afinidad"], 0x11 if ocultar else 0, e)  # WDA_EXCLUDEFROMCAPTURE / WDA_NONE


def _hay_appkit(python):
    try:
        r = subprocess.run([python, "-c", "import AppKit, Quartz"], capture_output=True, timeout=60)
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@unittest.skipUnless(sys.platform == "darwin", "solo macOS")
class MacVentanaTests(_VentanaBase, unittest.TestCase):
    """AppKit de verdad (pyobjc, el del lock de macOS en la CI). Sin pyobjc se salta, salvo con
    TENCA_PRUEBAS_PILDORA_MAC=1, que es la CI de macOS con el venv del lock."""
    GUION = "mac_pildora.py"
    OBLIGATORIA = os.environ.get("TENCA_PRUEBAS_PILDORA_MAC") == "1"

    def setUp(self):
        if not _hay_appkit(sys.executable):
            if self.OBLIGATORIA:
                self.fail("TENCA_PRUEBAS_PILDORA_MAC=1 y este Python no tiene AppKit y Quartz (pyobjc)")
            self.skipTest("este Python no tiene pyobjc (AppKit y Quartz)")
        super().setUp()

    def comprobar_ventana(self, e, ocultar):
        self.assertTrue(e["en_pantalla"])
        self.assertEqual(e["nivel_ventana"], 25)  # NSStatusWindowLevel: encima de las demás
        self.assertTrue(e["no_activador"])
        self.assertFalse(e["clave"] or e["puede_ser_clave"] or e["propia_activa"], e)
        self.assertEqual(e["politica"], 1)  # accesoria: sin Dock ni menú
        self.assertEqual(e["activa_despues"], e["activa_antes"], "ha cambiado la app de delante")
        self.comprobar_ocultar(e, ocultar)

    def comprobar_ocultar(self, e, ocultar):
        self.assertEqual(e["compartir"], 0 if ocultar else 1, e)  # NSWindowSharingNone / ReadOnly

    def test_captura(self):
        # cómo se ve (para mirar en los artefactos): sin y con el tiempo
        out_dir = os.environ.get("NOTAS_ARTEFACTOS") or self.tmp
        os.makedirs(out_dir, exist_ok=True)
        a, b = os.path.join(out_dir, "pildora-mac.png"), os.path.join(out_dir, "pildora-mac-tiempo.png")
        p = self.lanzar("--auto-hover-ms", "1100", "--captura", a, "--captura", b)
        self.abierta(p)
        self.assertIsNotNone(esperar(lambda: os.path.isfile(a) and os.path.isfile(b), 10))
        with open(b, "rb") as f:
            self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")
        self.srv.grabando = False
        self.assertEqual(self.fin(p)["resultado"], "parada")


class SinNotasInternasTests(unittest.TestCase):
    def test_textos_publicos(self):
        for f in ("pildora.py", "mac_pildora.py"):
            with open(os.path.join(APP, f), encoding="utf-8") as fh:
                t = fh.read()
            self.assertIsNone(re.search(r"\bmsg \d{3,}", t), f)
            self.assertNotIn("Yogurt", t, f)


if __name__ == "__main__":
    unittest.main()
