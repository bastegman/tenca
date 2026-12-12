# -*- coding: utf-8 -*-
"""El aviso de llamada nativo de macOS (mac_aviso.py) de verdad: un NSPanel arriba a la derecha que NO activa Tenca ni
quitar el foco a la app que estaba delante, fuera de lo que se comparte con «ocultar», que solo graba con «● Grabar»
(POST /api/rec/toggle con el token de la sesión), que con «Cambiar»/«Elegir» pide la tarjeta de Grabar de la app
(POST /api/rec/elegir, como el de Windows), se cierra a su tiempo y si ya se graba. Contra un servidor falso.

Solo en macOS con pyobjc (AppKit y Quartz): en la CI de Mac lo corre el paso «Sistema de Mac con las librerías de
verdad» con el entorno del lock; con el Python sin pyobjc del paso de tests, se salta."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "_app", "mac_aviso.py")
TOKEN = "token-de-prueba-0123456789"


def _hay_appkit():
    if sys.platform != "darwin":
        return False
    try:
        import AppKit  # noqa: F401
        import Quartz  # noqa: F401
        return True
    except ImportError:
        return False


class _Api(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._json({"recording": self.server.recording})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        with self.server.lock:
            self.server.posts.append({"path": self.path, "body": body, "token": self.headers.get("X-Chuleta-Token"),
                                      "x_audios": self.headers.get("X-Audios")})
        if self.path == "/api/rec/elegir":  # la app sale delante con la tarjeta (app_grabar.rec_elegir)
            return self._json({"ok": True, "tarjeta": 7})
        self._json({"path": "Reuniones/x.wav", "recording": True})


@unittest.skipUnless(_hay_appkit(), "solo macOS con pyobjc (AppKit y Quartz)")
class AvisoMacTests(unittest.TestCase):
    def setUp(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), _Api)
        self.srv.recording, self.srv.posts, self.srv.lock = False, [], threading.Lock()
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.tmp = tempfile.mkdtemp(prefix="tenca-mac-aviso-")
        with open(os.path.join(self.tmp, "sesion.token"), "w", encoding="utf-8") as f:
            f.write(TOKEN)
        self.procs = []
        self.addCleanup(self._matar)

    def _matar(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()

    def abrir(self, nombre, *extra, segundos=10):
        est = os.path.join(self.tmp, nombre + ".json")
        env = dict(os.environ, CHULETA_DATOS=self.tmp)
        p = subprocess.Popen([sys.executable, SCRIPT, "--puerto", str(self.srv.server_address[1]), "--segundos",
                              str(segundos), "--estado", est, *extra], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, encoding="utf-8", env=env)
        self.procs.append(p)
        return p, est

    def estado(self, est, secs=20):
        fin = time.time() + secs
        while time.time() < fin:
            try:
                with open(est, encoding="utf-8") as f:
                    return json.load(f)
            except (OSError, ValueError):
                time.sleep(0.1)
        self.fail("el aviso no ha escrito su estado")

    def resultado(self, p, secs=30):
        out, err = p.communicate(timeout=secs)
        lineas = [x for x in out.splitlines() if x.startswith("{")]
        self.assertTrue(lineas, (out, err))
        return json.loads(lineas[-1])

    def test_arriba_a_la_derecha_sin_robar_el_foco_y_graba_solo_con_el_boton(self):
        p, est = self.abrir("grabar", "--app", "Zoom", "--ocultar-captura", "--auto-grabar-ms", "2500")
        e = self.estado(est)
        time.sleep(0.5)
        e = self.estado(est)  # ya en pantalla un rato
        with open(os.path.join(self.tmp, "estado-visto.json"), "w", encoding="utf-8") as f:
            json.dump(e, f, ensure_ascii=False, indent=1)
        self.assertEqual(self.srv.posts, [])  # aún nada: nunca graba solo antes del clic
        x, y, w, h = e["frame"]
        vx, vy, vw, vh = e["visible"]
        # arriba a la derecha del área visible (Cocoa: el origen abajo), entera a la vista
        self.assertTrue(vx <= x and x + w <= vx + vw and vy <= y and y + h <= vy + vh, e)
        self.assertLessEqual((vx + vw) - (x + w), 30, e)
        self.assertLessEqual((vy + vh) - (y + h), 30, e)
        # no activa: panel no activador que nunca es la ventana clave, app accesoria (sin Dock) que no está delante,
        # y la app que estaba delante sigue delante
        self.assertTrue(e["no_activador"], e)
        self.assertFalse(e["clave"], e)
        self.assertFalse(e["puede_ser_clave"], e)
        self.assertFalse(e["propia_activa"], e)
        self.assertEqual(e["politica"], 1, e)
        self.assertEqual(e["activa_antes"], e["activa_despues"], e)
        self.assertNotEqual(e["activa_despues"], e["pid"], e)
        self.assertGreaterEqual(e["nivel"], 3, e)  # encima de las ventanas normales (y de las flotantes)
        self.assertEqual(e["compartir"], 0, e)  # NSWindowSharingNone: no sale al compartir pantalla
        self.assertTrue(e["en_pantalla"], e)
        self.assertEqual((e["cabecera"], e["titulo"], e["sub"], e["enlace"]),
                         ("Tenca · estás en una llamada", "Llamada de Zoom", "Sin proyecto", "Elegir"))
        res = self.resultado(p)
        self.assertEqual(res["resultado"], "grabar", res)
        self.assertEqual(res["path"], "Reuniones/x.wav")
        self.assertEqual([(q["path"], q["body"], q["token"], q["x_audios"]) for q in self.srv.posts],
                         [("/api/rec/toggle", {"source": "aviso", "start_only": True, "name": "", "vocab": ""},
                           TOKEN, "1")])

    def test_un_clic_de_appkit_en_grabar_y_en_la_x(self):
        """El clic pasa por el hit-test de AppKit y por acceptsFirstMouse_/mouseUp_ de los botones (no por llamar a
        grabar() directamente): sin activar la app."""
        p, est = self.abrir("clic", "--auto-clic-ms", "1500")
        self.assertFalse(self.estado(est)["propia_activa"])
        res = self.resultado(p)
        self.assertEqual(res["resultado"], "grabar", res)
        self.assertEqual([q["path"] for q in self.srv.posts], ["/api/rec/toggle"])
        p, est = self.abrir("x", "--auto-clic-ms", "1500", "--auto-clic", "cerrar")
        self.estado(est)
        self.assertEqual(self.resultado(p)["resultado"], "cerrar")
        self.assertEqual(len(self.srv.posts), 1)  # la ✕ no graba

    def test_cambiar_pide_la_tarjeta_de_grabar(self):
        """«Cambiar», con un clic de AppKit: POST /api/rec/elegir con el token, sin grabar ni activar la app; el aviso
        se cierra con «elegir» (la app abre la tarjeta). En «Ya ha empezado «X»» no hay enlace."""
        p, est = self.abrir("elegir", "--tema", "Alfa · General", "--auto-clic-ms", "1500", "--auto-clic", "elegir")
        e = self.estado(est)
        self.assertEqual((e["sub"], e["enlace"]), ("Alfa · General", "Cambiar"), e)
        self.assertFalse(e["propia_activa"], e)
        res = self.resultado(p)
        self.assertEqual(res["resultado"], "elegir", res)
        self.assertEqual(res.get("tarjeta"), 7, res)
        self.assertEqual([(q["path"], q["body"], q["token"], q["x_audios"]) for q in self.srv.posts],
                         [("/api/rec/elegir", {"origen": "aviso"}, TOKEN, "1")])
        p, est = self.abrir("siguiente", "--siguiente", "Comité", "--sub", "Ya ha empezado", segundos=2)
        self.assertEqual(self.estado(est)["enlace"], "")
        self.assertEqual(self.resultado(p)["resultado"], "tiempo")

    def test_sin_ocultar_si_se_comparte(self):
        p, est = self.abrir("compartir", segundos=2)
        self.assertNotEqual(self.estado(est)["compartir"], 0)
        self.assertEqual(self.resultado(p)["resultado"], "tiempo")

    def test_se_cierra_a_su_tiempo_y_si_ya_se_graba(self):
        p, est = self.abrir("tiempo", "--titulo", "Daily de producto", segundos=2)
        self.assertEqual(self.estado(est)["titulo"], "Daily de producto")
        t0 = time.time()
        res = self.resultado(p)
        self.assertEqual(res["resultado"], "tiempo", res)
        self.assertLess(time.time() - t0, 10)
        self.srv.recording = True  # Grabar desde la barra de menús: el aviso sobra
        p, est = self.abrir("grabando", segundos=20)
        self.estado(est)
        self.assertEqual(self.resultado(p, secs=15)["resultado"], "grabando")
        self.assertEqual(self.srv.posts, [])


if __name__ == "__main__":
    unittest.main()
