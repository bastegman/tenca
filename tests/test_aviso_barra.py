# -*- coding: utf-8 -*-
"""El aviso de fin de llamada (aviso.py --fin-llamada) con la barra de 3 px que se vacía con la cuenta atrás (con
la cara de Tenca). Tk de verdad contra un servidor falso que da
la cuenta atrás como /api/rec/status. Se salta donde Tk no puede abrir una ventana (Linux sin pantalla)."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from support import APP

import aviso as aviso_mod  # noqa: E402

AVISO = os.path.join(APP, "aviso.py")


class _Estado(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        quedan = max(0.0, self.server.cuenta - (time.time() - self.server.t0))
        body = json.dumps({"recording": True, "fin_llamada": {"app": "Zoom", "quedan_s": quedan}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


# En macOS el aviso flotante no sera el de Tk (sera una ventana nativa): en la VM Intel de macOS 26 de la CI, el
# de Tk no llega a pintar la barra en 20 s
@unittest.skipIf(sys.platform == "darwin", "el aviso flotante de macOS no es el de Tk")
class BarraFinLlamadaTests(unittest.TestCase):
    def setUp(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), _Estado)
        self.srv.cuenta, self.srv.t0 = 20.0, time.time()
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.tmp = tempfile.mkdtemp(prefix="tenca-aviso-barra-")

    def leer(self, est, cond, secs=20):
        fin = time.time() + secs
        while time.time() < fin:
            try:
                with open(est, encoding="utf-8") as f:
                    e = json.load(f)
                if cond(e):
                    return e
            except (OSError, ValueError):
                pass
            time.sleep(0.2)
        return None

    def test_la_barra_se_vacia_con_la_cuenta_atras(self):
        est = os.path.join(self.tmp, "estado.json")
        p = subprocess.Popen([sys.executable, AVISO, "--puerto", str(self.srv.server_address[1]), "--fin-llamada",
                              "--titulo", "La llamada de Zoom ha terminado", "--quedan", "20", "--segundos", "8",
                              "--estado", est, "--aspecto", "claro"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
        self.addCleanup(lambda: p.poll() is None and p.kill())
        primero = self.leer(est, lambda e: "barra" in e)
        if primero is None:
            p.kill()
            out, err = p.communicate(timeout=10)
            if '"error"' in out:  # sin escritorio (Linux de la CI) o sin tkinter
                self.skipTest(f"Tk no abre una ventana aquí: {out.strip()[:200]}")
            self.fail(f"el aviso no escribió la barra: {out[-500:]} {err[-500:]}")
        despues = self.leer(est, lambda e: e.get("barra", 1) < primero["barra"] - 0.04)
        self.assertIsNotNone(despues, f"la barra no baja: {primero}")
        self.assertTrue(0 < despues["barra"] < primero["barra"] <= 1, (primero, despues))
        # 3 px (por la escala de la pantalla), y la ventana crece lo que ocupa con su margen
        escala = primero["escala"]
        self.assertLessEqual(abs(primero["barra_alto"] - 3 * escala), 1.5, primero)
        alto = (aviso_mod.ALTO + aviso_mod.CABECERA_ALTO + aviso_mod.BARRA_FIN) * escala
        self.assertLessEqual(abs(primero["geometry"][3] - alto), 4, primero)
        self.assertEqual((primero["cabecera"], primero["tema"]), ("Tenca · fin de la llamada", "claro"))
        self.assertRegex(despues["sub"], r"^Paro la grabación en \d+ s$")
        out, _ = p.communicate(timeout=25)
        self.assertEqual(json.loads(out.strip().splitlines()[-1])["resultado"], "tiempo")


# En macOS nada lanza aviso.py (el aviso de Tk es el de Windows): pregunta_de_tenca solo se usa en Windows (en Mac,
# «Salir» pregunta con mac_ventana.pregunta), notify y tell solo avisan en Windows y el fin de llamada no se detecta
# fuera de Windows (recording.llamada_mic_estado: «duda»). Aqui, el clic justo al cerrarse se queda colgado 30 s
# (Mac Intel con macOS 26.5.1, 07/12/2026); el aviso de Mac sera nativo
SOLO_TK = unittest.skipIf(sys.platform == "darwin", "el aviso flotante de macOS no es el de Tk")


class _Lento(BaseHTTPRequestHandler):
    """/api/rec/status: sin grabar; los POST («Cambiar», «Grabar») contestan al cabo de `lento` s."""

    def log_message(self, *a):
        pass

    def _json(self, d):
        body = json.dumps(d).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._json({"recording": False})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with self.server.lock:
            self.server.posts.append(self.path)
        time.sleep(self.server.lento)
        with self.server.lock:
            self.server.contestados.append(self.path)
        self._json({"tarjeta": 1} if self.path == "/api/rec/elegir" else {"path": "x.wav", "workstream": ""})


@SOLO_TK
class ClicJustoAlCerrarseTests(unittest.TestCase):
    """Un clic en «Cambiar» o «Grabar» justo antes de que el aviso se cierre solo (los 20 s): se cerraba igual, con la
    petición a medias, y el clic se perdía («tiempo»). Ahora lo cierra la respuesta."""

    def setUp(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), _Lento)
        self.srv.lento, self.srv.posts, self.srv.contestados, self.srv.lock = 1.0, [], [], threading.Lock()
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def lanzar(self, *extra):
        p = subprocess.Popen([sys.executable, AVISO, "--puerto", str(self.srv.server_address[1]), "--titulo",
                              "Reunión semanal", "--nombre", "Reunión semanal", "--tema", "Alfa · General",
                              "--segundos", "1.5", "--aspecto", "claro", *extra],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
        self.addCleanup(lambda: p.poll() is None and p.kill())
        out, err = p.communicate(timeout=30)
        res = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
        if res.get("resultado") == "error" and not self.srv.posts:
            self.skipTest(f"Tk no abre una ventana aquí: {out.strip()[:200]}")
        return res, err

    def test_cambiar_a_punto_de_cerrarse_no_se_pierde(self):
        res, err = self.lanzar("--auto-elegir-ms", "1300")  # 0,2 s antes de cerrarse; la app tarda 1 s
        self.assertEqual(res.get("resultado"), "elegir", (res, err[-500:]))
        self.assertEqual(self.srv.contestados, ["/api/rec/elegir"])

    def test_grabar_a_punto_de_cerrarse_no_se_pierde(self):
        res, err = self.lanzar("--auto-grabar-ms", "1300")
        self.assertEqual(res.get("resultado"), "grabar", (res, err[-500:]))
        self.assertEqual(self.srv.contestados, ["/api/rec/toggle"])

    def test_sin_clic_se_cierra_a_su_tiempo(self):
        t0 = time.time()
        res, _ = self.lanzar()
        self.assertEqual(res.get("resultado"), "tiempo")
        self.assertLess(time.time() - t0, 10)
        self.assertEqual(self.srv.posts, [])


@SOLO_TK
class PreguntaDeTencaTests(unittest.TestCase):
    """aviso.py --pregunta: el Sí/No de salir con trabajos en marcha, con la cara de Tenca (cabecera, tema y un botón
    que dice sí; la ✕ o el tiempo dicen no), en vez del MessageBox de Windows. Tk de verdad."""

    def lanzar(self, *extra):
        tmp = tempfile.mkdtemp(prefix="tenca-pregunta-")
        est = os.path.join(tmp, "estado.json")
        p = subprocess.Popen([sys.executable, AVISO, "--pregunta", "--titulo", "Hay 2 trabajos en marcha", "--sub",
                              "Se cancelan. Podrás relanzarlos.", "--boton", "Salir", "--aspecto", "oscuro",
                              "--puerto", "9", "--estado", est, *extra],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
        self.addCleanup(lambda: p.poll() is None and p.kill())
        e, fin = None, time.time() + 15
        while e is None and time.time() < fin and p.poll() is None:
            try:
                with open(est, encoding="utf-8") as f:
                    e = json.load(f)
            except (OSError, ValueError):
                time.sleep(0.1)
        out, err = p.communicate(timeout=30)
        res = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
        if res.get("resultado") == "error":
            self.skipTest(f"Tk no abre una ventana aquí: {out.strip()[:200]}")
        return res, e, err

    def test_el_boton_dice_que_si(self):
        res, e, err = self.lanzar("--segundos", "5", "--auto-grabar-ms", "900")
        self.assertEqual(res, {"resultado": "si"}, err[-500:])
        self.assertIsNotNone(e, err[-500:])
        self.assertEqual((e["cabecera"], e["tema"], e["titulo"]),
                         ("Tenca · antes de salir", "oscuro", "Hay 2 trabajos en marcha"))
        self.assertEqual(e["sub"], "Se cancelan. Podrás relanzarlos.")
        self.assertIn("si", e["botones"])
        self.assertNotIn("cambiar", e["botones"])  # ni «Cambiar» ni el punto rojo de grabar

    def test_sin_contestar_es_que_no(self):
        res, _, err = self.lanzar("--segundos", "1")
        self.assertEqual(res, {"resultado": "tiempo"}, err[-500:])

    def test_pregunta_de_tenca_de_verdad(self):
        import apagado
        with mock.patch.object(apagado, "log"):
            r = apagado.pregunta_de_tenca("Hay 1 trabajo en marcha", "Se cancelan.", "Salir", segundos=1)
        if r is None:
            self.skipTest("Tk no abre una ventana aquí")
        self.assertIs(r, False)  # nadie la contesta: no


if __name__ == "__main__":
    unittest.main()
