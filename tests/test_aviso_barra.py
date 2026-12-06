# -*- coding: utf-8 -*-
"""El aviso de fin de llamada (aviso.py --fin-llamada) con la barra de 3 px que se vacía con la cuenta atrás (ronda
del 29/11/2026, petición 2: la maqueta del aviso con la cara de Tenca). Tk de verdad contra un servidor falso que da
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


if __name__ == "__main__":
    unittest.main()
