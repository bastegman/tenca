# -*- coding: utf-8 -*-
"""Pruebas que solo corren en Windows con escritorio (job `reunion-windows` de GitHub Actions, o un PC): la ventana
de reunión de Teams se simula con tkinter, el aviso flotante se abre contra un servidor falso, se captura la pantalla
con PowerShell (System.Drawing) como artefacto y se pulsa «Grabar». Fuera de Windows se saltan todas.
Los artefactos van a NOTAS_ARTEFACTOS (o a %TEMP%\\notas-artefactos)."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from support import APP
import aviso as aviso_mod  # noqa: E402
import calendario  # noqa: E402

WIN = sys.platform == "win32"
ART = os.environ.get("NOTAS_ARTEFACTOS") or os.path.join(tempfile.gettempdir(), "notas-artefactos")
AVISO = os.path.join(APP, "aviso.py")
if WIN:
    os.makedirs(ART, exist_ok=True)
    try:  # mismas coordenadas (píxeles físicos) que el aviso, que es per-monitor DPI aware
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

CAPTURA_PS1 = r"""
param([string]$Png, [int]$X = -1, [int]$Y = -1, [int]$W = 0, [int]$H = 0)
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Windows.Forms
$b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
$bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($b.Location, [System.Drawing.Point]::Empty, $b.Size)
$bmp.Save($Png, [System.Drawing.Imaging.ImageFormat]::Png)
if ($W -gt 0 -and $H -gt 0) {
  $rx = [Math]::Max(0, $X); $ry = [Math]::Max(0, $Y)
  $rw = [Math]::Min($W, $b.Width - $rx); $rh = [Math]::Min($H, $b.Height - $ry)
  $crop = $bmp.Clone((New-Object System.Drawing.Rectangle $rx, $ry, $rw, $rh), $bmp.PixelFormat)
  $crop.Save([IO.Path]::ChangeExtension($Png, ".recorte.png"), [System.Drawing.Imaging.ImageFormat]::Png)
}
"""


def captura(png, rect=None, margen=40):
    """Captura la pantalla principal (y un recorte alrededor de `rect`) con PowerShell; devuelve la ruta."""
    ps1 = os.path.join(ART, "captura.ps1")
    with open(ps1, "w", encoding="utf-8-sig") as f:
        f.write(CAPTURA_PS1)
    args = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", ps1, png]
    if rect:
        x, y, w, h = rect
        args += [str(x - margen), str(y - margen), str(w + 2 * margen), str(h + 2 * margen)]
    r = subprocess.run(args, capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-800:])
    return png


class FakeNotas(ThreadingHTTPServer):
    """Lo que el aviso necesita del servidor: /api/rec/status y /api/rec/toggle."""
    daemon_threads = True
    recording, fail = False, False
    fin = None  # fin_llamada de /api/rec/status (aviso.py --fin-llamada)

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.posts, self.lock = [], threading.Lock()


class FakeHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/api/rec/status"):
            return self._json({"recording": self.server.recording, "fin_llamada": self.server.fin})
        self._json({"error": "no"}, 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        with self.server.lock:
            self.server.posts.append({"path": self.path, "host": self.headers.get("Host"),
                                      "x_audios": self.headers.get("X-Audios"), "body": body})
        if self.path == "/api/rec/siguiente":  # «Ya ha empezado «X»» (hoy): graba esa si sigue siendo la propuesta
            if body.get("descartar"):  # «Ahora no» (la ✕ del aviso)
                return self._json({"ok": True})
            if body.get("grabar") != "Revisión de presupuesto":
                return self._json({"error": "Esa reunión ya no está en curso: graba desde «Grabar» si sigues en ella."},
                                  400)
            return self._json({"recording": True, "path": "Reuniones/y.wav", "workstream": None})
        if self.path == "/api/rec/seguir":  # «No terminar» del aviso de fin de llamada
            self.server.fin = None
            return self._json({"ok": True, "seguia": True, "grabando": True})
        if self.path == "/api/rec/elegir":  # «Cambiar»: la tarjeta de Grabar de la app
            return self._json({"ok": True, "tarjeta": 1})
        if self.path == "/api/rec/toggle":
            if self.server.fail:
                return self._json({"error": "No se pudo grabar: prueba"}, 400)
            return self._json({"recording": True, "path": "Reuniones/x.wav", "workstream": "Alfa · General"})
        self._json({"error": "no"}, 404)


def servidor():
    srv = FakeNotas(("127.0.0.1", 0), FakeHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def ventana_activa():
    import ctypes
    ctypes.windll.user32.GetForegroundWindow.restype = ctypes.c_void_p
    return int(ctypes.windll.user32.GetForegroundWindow() or 0)


class VentanaDeTrabajo:
    """Una ventana normal de otro proceso (tkinter) puesta en primer plano: simula la llamada en la que estás."""
    TITULO = "Ventana de trabajo (prueba de foco)"
    SCRIPT = ("import sys, tkinter as tk\nr = tk.Tk(); r.title(sys.argv[1]); r.geometry('480x240+120+120')\n"
              "r.after(60000, r.destroy); r.mainloop()\n")

    def __init__(self):
        import ctypes
        u = ctypes.windll.user32
        u.FindWindowW.restype = ctypes.c_void_p
        self.proc = subprocess.Popen([sys.executable, "-c", self.SCRIPT, self.TITULO])
        self.hwnd = 0
        for _ in range(50):
            self.hwnd = int(u.FindWindowW(None, self.TITULO) or 0)
            if self.hwnd:
                break
            time.sleep(0.1)
        if self.hwnd:
            u.SetForegroundWindow(ctypes.c_void_p(self.hwnd))
            time.sleep(0.4)
        self.en_primer_plano = bool(self.hwnd) and ventana_activa() == self.hwnd

    def cerrar(self):
        if self.proc.poll() is None:
            self.proc.terminate()


def clic(x, y):
    """Clic izquierdo real en coordenadas de pantalla (SetCursorPos + mouse_event)."""
    import ctypes
    u = ctypes.windll.user32
    u.SetCursorPos(int(x), int(y))
    time.sleep(0.15)
    u.mouse_event(0x0002, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTDOWN
    time.sleep(0.08)
    u.mouse_event(0x0004, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTUP


@unittest.skipUnless(WIN, "solo Windows")
class TeamsVentanaTests(unittest.TestCase):
    SCRIPT = ("import sys, tkinter as tk\nr = tk.Tk(); r.title(sys.argv[1]); r.geometry('320x120+60+60')\n"
              "r.after(25000, r.destroy); r.mainloop()\n")

    def ventana(self, title):
        return subprocess.Popen([sys.executable, "-c", self.SCRIPT, title])

    def busca(self, exe_names=("python.exe", "pythonw.exe"), want=True, secs=10):
        for _ in range(int(secs * 10)):
            t = calendario.teams_meeting_title(exe_names=exe_names)
            if bool(t) == want:
                return t
            time.sleep(0.1)
        return calendario.teams_meeting_title(exe_names=exe_names)

    def test_encuentra_y_limpia_la_ventana_de_reunion(self):
        p = self.ventana("Reunión semanal | Microsoft Teams")
        try:
            self.assertEqual(self.busca(), "Reunión semanal")
            self.assertIsNone(calendario.teams_meeting_title())  # con los exe de Teams de verdad, nada
            with open(os.path.join(ART, "teams_ventana.json"), "w", encoding="utf-8") as f:
                json.dump({"ventanas": [(t, os.path.basename(e)) for t, e, _ in calendario._ventanas()]}, f,
                          ensure_ascii=False, indent=1)
        finally:
            p.terminate()

    def test_la_ventana_principal_no_cuenta(self):
        p = self.ventana("Chat | Microsoft Teams")
        try:
            time.sleep(1.5)
            self.assertIsNone(self.busca(want=False, secs=2))
        finally:
            p.terminate()


@unittest.skipUnless(WIN, "solo Windows")
class AvisoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Python y Tk en frío, una vez y fuera de los tests: el primero de la clase lo pagaba dentro de su tope de 25 s
        # y en los runners de Windows lo pasaba alguna vez (TimeoutExpired, Windows 3.12, 16/11/2026)
        subprocess.run([sys.executable, "-c", "import json, tkinter, urllib.request; r = tkinter.Tk(); r.update(); "
                        "r.destroy()"], capture_output=True, timeout=120)

    def setUp(self):
        self.srv = servidor()
        self.port = self.srv.server_address[1]
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
        self.srv.shutdown()
        self.srv.server_close()

    def abrir(self, nombre, *extra, puerto=None, segundos=15):
        est = os.path.join(ART, f"estado-{nombre}.json")
        if os.path.exists(est):
            os.remove(est)
        cmd = [sys.executable, AVISO, "--puerto", str(puerto or self.port), "--titulo", "Reunión semanal",
               "--nombre", "Reunión semanal", "--vocab", "Alfa/Vocabulario/General.txt", "--tema", "Alfa · General",
               "--segundos", str(segundos), "--estado", est, *extra]
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
        self.procs.append(p)
        return p, est

    def estado(self, est, secs=25):
        for _ in range(int(secs * 10)):
            if os.path.exists(est):
                time.sleep(0.2)
                with open(est, encoding="utf-8") as f:
                    return json.load(f)
            time.sleep(0.1)
        self.fail("el aviso no escribió su estado")

    def resultado(self, p, secs=25):
        # 25 s para todos: el primer aviso de la clase arranca Python y Tk en frío y en los runners de Windows pasaba de
        # 12 s alguna vez (test_auto_grabar_con_grabacion_ya_en_marcha_no_para_nada, run 42630015111, 09/11/2026)
        try:
            out, err = p.communicate(timeout=secs)
        except subprocess.TimeoutExpired:  # con lo que dijo hasta ahí: un fallo de la CI se puede leer sin repetirlo
            p.kill()
            out, err = p.communicate()
            self.fail(f"aviso.py no terminó en {secs} s\nsalida: {out[-1500:]}\nerrores: {err[-1500:]}")
        self.assertEqual(p.returncode, 0, err)
        lines = [l for l in out.splitlines() if l.strip()]
        self.assertTrue(lines, err)
        return json.loads(lines[-1])

    def espera_post(self, secs=6):
        for _ in range(int(secs * 10)):
            with self.srv.lock:
                if self.srv.posts:
                    return list(self.srv.posts)
            time.sleep(0.1)
        return []

    def abrir_fin(self, nombre, *extra, segundos=20):
        est = os.path.join(ART, f"estado-{nombre}.json")
        if os.path.exists(est):
            os.remove(est)
        cmd = [sys.executable, AVISO, "--puerto", str(self.port), "--fin-llamada", "--titulo",
               "La llamada de Zoom ha terminado", "--quedan", "30", "--segundos", str(segundos), "--estado", est,
               *extra]
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
        self.procs.append(p)
        return p, est

    def test_fin_de_llamada_cuenta_atras_encima_y_no_terminar(self):
        """Al colgar, un aviso de Tenca siempre visible (encima de las demás
        ventanas, sin quitar el foco) con la cuenta atrás del servidor y «No terminar» (POST /api/rec/seguir)."""
        trabajo = VentanaDeTrabajo()
        self.srv.recording, self.srv.fin = True, {"app": "Zoom", "quedan_s": 25}
        p, est = self.abrir_fin("fin-llamada", "--auto-grabar-ms", "3500")
        e = self.estado(est)
        x, y, w, h = e["geometry"]
        png = captura(os.path.join(ART, "aviso-fin-llamada.png"), (x, y, w, h))
        trabajo.cerrar()
        self.assertTrue(os.path.isfile(png))
        self.assertEqual(e["titulo"], "La llamada de Zoom ha terminado")
        self.assertRegex(e["sub"], r"^Paro la grabación en \d+ s$")
        # la cara de Tenca: la cabecera con el pájaro y el nombre, y el tema de Windows
        self.assertEqual((e["cabecera"], e["pajaro"]), ("Tenca · fin de la llamada", True))
        self.assertIn(e["tema"], ("claro", "oscuro"))
        self.assertIn("no_terminar", e["botones"], e)
        self.assertTrue(0 < e["barra"] <= 1 and e["barra_alto"] >= 2, e)  # la barra de 3 px de la cuenta atrás
        self.assertTrue(e.get("exstyle", 0) & 0x8, e)  # WS_EX_TOPMOST: encima de las demás ventanas
        self.assertTrue(e.get("exstyle", 0) & 0x08000000, e)  # WS_EX_NOACTIVATE: no le quita el foco a la llamada
        l, t, r, b = e["area_trabajo"]
        self.assertTrue(l <= x and x + w <= r and t <= y and y + h <= b, e)  # entera a la vista
        res = self.resultado(p)
        self.assertEqual(res["resultado"], "seguir", res)
        self.assertEqual([(q["path"], q["body"]) for q in self.srv.posts], [("/api/rec/seguir", {"origen": "aviso"})])

    def test_los_dos_temas_con_la_cara_de_tenca(self):
        for aspecto in ("claro", "oscuro"):
            p, est = self.abrir(f"tema-{aspecto}", "--aspecto", aspecto, segundos=4)
            e = self.estado(est)
            x, y, w, h = e["geometry"]
            captura(os.path.join(ART, f"aviso-{aspecto}.png"), (x, y, w, h))
            self.assertEqual((e["tema"], e["cabecera"], e["pajaro"]), (aspecto, "Tenca · estás en una llamada", True))
            self.resultado(p)

    def test_mensaje_con_la_cara_de_tenca_en_vez_del_de_powershell(self):
        """recording.notify: «Grabación parada…» por aviso.py --mensaje, sin botón y sin servidor."""
        est = os.path.join(ART, "estado-mensaje.json")
        if os.path.exists(est):
            os.remove(est)
        p = subprocess.Popen([sys.executable, AVISO, "--mensaje", "--titulo=■ Grabación parada",
                              "--sub=La transcripción termina sola", "--segundos", "4", "--estado", est],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
        self.procs.append(p)
        e = self.estado(est)
        x, y, w, h = e["geometry"]
        captura(os.path.join(ART, "aviso-mensaje.png"), (x, y, w, h))
        self.assertEqual((e["cabecera"], e["titulo"], e["sub"]),
                         ("Tenca · ahora mismo", "■ Grabación parada", "La transcripción termina sola"))
        self.assertTrue(e.get("exstyle", 0) & 0x08000000, e)  # no le quita el foco a nadie
        self.assertEqual(self.resultado(p)["resultado"], "tiempo")
        self.assertEqual(self.srv.posts, [])

    def test_fin_de_llamada_se_para_y_lo_dice(self):
        self.srv.recording, self.srv.fin = True, {"app": "Zoom", "quedan_s": 2}
        p, est = self.abrir_fin("fin-parada")
        self.estado(est)
        time.sleep(2.5)
        self.srv.recording, self.srv.fin = False, None
        res = self.resultado(p)
        self.assertEqual(res["resultado"], "parada", res)
        self.assertEqual(self.srv.posts, [])

    def test_fin_de_llamada_la_llamada_sigue(self):
        self.srv.recording, self.srv.fin = True, {"app": "Zoom", "quedan_s": 20}
        p, est = self.abrir_fin("fin-sigue")
        self.estado(est)
        time.sleep(2.5)
        self.srv.fin = None  # el servidor quitó su aviso: la llamada sigue
        res = self.resultado(p)
        self.assertEqual(res["resultado"], "cancelada", res)
        self.assertEqual(self.srv.posts, [])

    def test_con_ocultar_captura_no_sale_al_compartir_pantalla(self):
        """«Al compartir pantalla» (ítem 18): el aviso, que sale justo al empezar una llamada con el nombre de la
        reunión y «Grabar», lleva WDA_EXCLUDEFROMCAPTURE como la ventana de la app; sin la opción, no."""
        p, est = self.abrir("ocultar", "--ocultar-captura", segundos=4)
        e = self.estado(est)
        self.assertEqual(e.get("afinidad"), 0x11, e)  # Windows Server 2025 del runner: build 26100
        self.assertEqual(self.resultado(p)["resultado"], "tiempo")
        p, est = self.abrir("sin-ocultar", segundos=4)
        e = self.estado(est)
        self.assertIsNone(e.get("afinidad"), e)
        self.resultado(p)

    def test_geometria_estilo_captura_y_auto_grabar(self):
        trabajo = VentanaDeTrabajo()
        p, est = self.abrir("auto", "--auto-grabar-ms", "6000")
        e = self.estado(est)
        time.sleep(0.6)
        activa_con_aviso = ventana_activa()  # medido desde fuera, con el aviso ya en pantalla
        x, y, w, h = e["geometry"]
        l, t, r, b = e["area_trabajo"]
        png = captura(os.path.join(ART, "aviso.png"), (x, y, w, h))  # la evidencia primero, las aserciones después
        foco = {"ventana_trabajo": trabajo.hwnd, "trabajo_en_primer_plano_antes": trabajo.en_primer_plano,
                "activa_antes_segun_aviso": e.get("activa_antes"),
                "activa_despues_segun_aviso": e.get("activa_despues"),
                "activa_con_aviso_segun_test": activa_con_aviso, "hwnd_aviso": e.get("hwnd"),
                "exstyle": hex(e.get("exstyle", 0))}
        with open(os.path.join(ART, "foco.json"), "w", encoding="utf-8") as f:
            json.dump(foco, f, indent=1)
        trabajo.cerrar()
        # arriba a la derecha del área de trabajo (sin pisar la barra de tareas), como la tarjeta de llamada de Yogurt
        # (abajo en el centro hasta el 8/12/2026), tamaño ~380×84 × escala (340 hasta que llevó «Cambiar» junto al
        # proyecto, 16/11/2026; 64 de alto hasta la cabecera de marca, 29/11/2026)
        self.assertGreaterEqual(x, l)
        self.assertLessEqual(x + w, r)
        self.assertLessEqual(y + h, b)
        self.assertLessEqual(abs((r - (x + w)) - aviso_mod.MARGEN * e["escala"]), 2, e)
        self.assertLessEqual(abs((y - t) - aviso_mod.MARGEN * e["escala"]), 2, e)
        self.assertLessEqual(abs(w - 380 * e["escala"]), 4)
        self.assertLessEqual(abs(h - (aviso_mod.ALTO + aviso_mod.CABECERA_ALTO) * e["escala"]), 4)
        self.assertTrue(e.get("exstyle", 0) & 0x08000000, "WS_EX_NOACTIVATE")  # no roba el foco
        self.assertTrue(e.get("exstyle", 0) & 0x80, "WS_EX_TOOLWINDOW")  # ni sale en la barra de tareas
        self.assertGreater(os.path.getsize(png), 1000)
        if trabajo.en_primer_plano:  # la ventana en la que estabas sigue activa con el aviso en pantalla
            self.assertEqual(activa_con_aviso, trabajo.hwnd, foco)
            self.assertEqual(e.get("activa_despues"), trabajo.hwnd, foco)
        else:  # en un escritorio sin ventana activa (runner vacío) solo se comprueba que no la hemos cambiado
            self.assertEqual(e.get("activa_antes"), e.get("activa_despues"), foco)
        res = self.resultado(p)
        self.assertEqual(res["resultado"], "grabar", res)
        self.assertEqual(res["path"], "Reuniones/x.wav")
        posts = self.espera_post()
        self.assertEqual(len(posts), 1, posts)
        self.assertEqual(posts[0]["path"], "/api/rec/toggle")
        self.assertEqual(posts[0]["x_audios"], "1")
        self.assertEqual(posts[0]["host"], f"127.0.0.1:{self.port}")
        self.assertEqual(posts[0]["body"], {"source": "aviso", "start_only": True, "name": "Reunión semanal",
                                            "vocab": "Alfa/Vocabulario/General.txt"})
        with open(os.path.join(ART, "aviso_auto.json"), "w", encoding="utf-8") as f:
            json.dump({"estado": e, "resultado": res, "posts": posts}, f, ensure_ascii=False, indent=1)

    def test_cambiar_pide_la_tarjeta_de_grabar(self):
        """«Cambiar», junto al proyecto (16/11/2026): POST /api/rec/elegir y el aviso se cierra; la app sale
        delante con la tarjeta de Grabar. Primero con --auto-elegir-ms (el POST) y luego con un clic real en él."""
        p, est = self.abrir("elegir", "--auto-elegir-ms", "2500")
        e = self.estado(est)
        self.assertIn("cambiar", e["botones"], e)
        self.assertEqual(e["sub"], "Alfa · General")  # el proyecto entero, sin «Tema:» ni recortar, junto a Cambiar
        x, y, w, h = e["geometry"]
        cx, cy = e["botones"]["cambiar"]
        self.assertTrue(x <= cx <= x + w and y <= cy <= y + h, e)  # dentro del aviso, a la vista
        res = self.resultado(p)
        self.assertEqual(res, {"resultado": "elegir", "tarjeta": 1})
        posts = self.espera_post()
        self.assertEqual([(q["path"], q["body"]) for q in posts], [("/api/rec/elegir", {"origen": "aviso"})])
        with self.srv.lock:
            self.srv.posts.clear()
        p, est = self.abrir("elegir-clic")
        e = self.estado(est)
        time.sleep(0.5)
        clic(*e["botones"]["cambiar"])
        posts = self.espera_post(5)
        if not posts:
            p.kill()
            self.skipTest("el clic sintético no llegó a la ventana en este escritorio (el POST, con --auto-elegir-ms)")
        self.assertEqual(self.resultado(p)["resultado"], "elegir")
        self.assertEqual(posts[0]["path"], "/api/rec/elegir")

    def test_sin_proyecto_dice_sin_proyecto_y_elegir(self):
        """Sin proyecto, «Sin proyecto · Elegir», entero (con «Elegir proyecto» al lado, «Pulsa Grabar
        para tomar notas» se recortaba)."""
        est = os.path.join(ART, "estado-sin-proyecto.json")
        if os.path.exists(est):
            os.remove(est)
        p = subprocess.Popen([sys.executable, AVISO, "--puerto", str(self.port), "--titulo", "Reunión semanal",
                              "--segundos", "4", "--estado", est], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, encoding="utf-8")
        self.procs.append(p)
        e = self.estado(est)
        self.assertEqual(e["sub"], "Sin proyecto")
        self.assertIn("cambiar", e["botones"], e)
        self.resultado(p)

    def test_en_la_siguiente_reunion_no_hay_cambiar(self):
        p, est = self.abrir("siguiente-sin-cambiar", "--siguiente", "Revisión de presupuesto", segundos=4)
        e = self.estado(est)
        self.assertNotIn("cambiar", e["botones"], e)
        self.resultado(p)

    def test_clic_real_en_grabar(self):
        trabajo = VentanaDeTrabajo()
        p, est = self.abrir("clic")
        e = self.estado(est)
        time.sleep(0.5)
        activa_antes_del_clic = ventana_activa()
        clic(*e["botones"]["grabar"])
        time.sleep(0.4)
        activa_tras_el_clic = ventana_activa()  # pulsar el aviso no debe quitarle el foco a la llamada
        posts = self.espera_post(5)
        foco = {"ventana_trabajo": trabajo.hwnd, "trabajo_en_primer_plano_antes": trabajo.en_primer_plano,
                "activa_antes_del_clic": activa_antes_del_clic, "activa_tras_el_clic": activa_tras_el_clic,
                "hwnd_aviso": e.get("hwnd"), "foco_devuelto": e.get("foco_devuelto")}
        with open(os.path.join(ART, "foco_clic.json"), "w", encoding="utf-8") as f:
            json.dump(foco, f, indent=1)
        trabajo.cerrar()
        if not posts:
            p.kill()
            self.skipTest("el clic sintético no llegó a la ventana en este escritorio "
                          "(el POST se prueba con --auto-grabar-ms)")
        res = self.resultado(p)
        self.assertEqual(res["resultado"], "grabar", res)
        self.assertEqual(posts[0]["body"]["start_only"], True)
        if trabajo.en_primer_plano:
            self.assertEqual(activa_tras_el_clic, trabajo.hwnd, foco)

    def test_clic_real_en_cerrar(self):
        p, est = self.abrir("cerrar")
        e = self.estado(est)
        time.sleep(0.5)
        clic(*e["botones"]["cerrar"])
        try:
            res = self.resultado(p, secs=4)
        except subprocess.TimeoutExpired:
            p.kill()
            self.skipTest("el clic sintético no llegó a la ventana en este escritorio")
        self.assertEqual(res["resultado"], "cerrar", res)
        self.assertEqual(self.srv.posts, [])

    def test_clic_real_en_cerrar_la_siguiente_es_ahora_no(self):
        """La ✕ de «Ya ha empezado «X»»: «Ahora no», como en la app, y no solo cerrar."""
        p, est = self.abrir("siguiente-cerrar", "--siguiente", "Revisión de presupuesto")
        e = self.estado(est)
        time.sleep(0.5)
        clic(*e["botones"]["cerrar"])
        try:
            res = self.resultado(p, secs=8)
        except subprocess.TimeoutExpired:
            p.kill()
            self.skipTest("el clic sintético no llegó a la ventana en este escritorio")
        self.assertEqual((res["resultado"], res.get("descartada")), ("cerrar", True), res)
        self.assertEqual([(x["path"], x["body"]) for x in self.srv.posts],
                         [("/api/rec/siguiente", {"descartar": True, "origen": "aviso"})])

    def test_se_cierra_si_ya_se_graba(self):
        self.srv.recording = True
        p, est = self.abrir("grabando")
        self.estado(est)
        res = self.resultado(p)
        self.assertEqual(res["resultado"], "grabando", res)
        self.assertEqual(self.srv.posts, [])

    def test_siguiente_reunion_graba_esa(self):
        """«Ya ha empezado «X»» al parar una grabación (hoy): el mismo aviso, con sus textos, y «Grabar» va a
        /api/rec/siguiente con la reunión que enseña (no a /api/rec/toggle con la de la llamada)."""
        extra = ("--siguiente", "Revisión de presupuesto", "--sub", "10:00–10:45 · Pulsa Grabar para tomar notas",
                 "--auto-grabar-ms", "1500")
        p, est = self.abrir("siguiente", *extra)
        self.estado(est)
        res = self.resultado(p)
        self.assertEqual(res["resultado"], "grabar", res)
        posts = self.espera_post()
        self.assertEqual([x["path"] for x in posts], ["/api/rec/siguiente"])
        self.assertEqual(posts[0]["body"], {"grabar": "Revisión de presupuesto", "origen": "aviso"})
        # si ya no es la propuesta, el aviso dice por qué y no graba
        with self.srv.lock:
            self.srv.posts.clear()
        p, est = self.abrir("siguiente-otra", "--siguiente", "Otra", "--auto-grabar-ms", "1500")
        res = self.resultado(p)
        self.assertEqual(res["resultado"], "error", res)
        self.assertIn("ya no está en curso", res.get("error", ""))

    def test_auto_grabar_con_grabacion_ya_en_marcha_no_para_nada(self):
        self.srv.recording = True
        p, est = self.abrir("grabando2", "--auto-grabar-ms", "300")
        res = self.resultado(p)
        self.assertEqual(res["resultado"], "grabando", res)
        self.assertEqual(self.srv.posts, [])  # consulta el estado antes de pulsar: ningún toggle

    def test_error_del_servidor_se_ensena_y_cierra(self):
        self.srv.fail = True
        p, est = self.abrir("error", "--auto-grabar-ms", "500")
        res = self.resultado(p)
        self.assertEqual(res["resultado"], "error", res)
        self.assertIn("prueba", res["error"])

    def test_sin_servidor_se_cierra_solo(self):
        import socket
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        libre = s.getsockname()[1]
        s.close()
        p, est = self.abrir("sin-servidor", puerto=libre)
        res = self.resultado(p)
        self.assertEqual(res["resultado"], "sin-servidor", res)

    def test_tiempo_agotado(self):
        p, est = self.abrir("tiempo", segundos=3)
        res = self.resultado(p)
        self.assertEqual(res["resultado"], "tiempo", res)


@unittest.skipUnless(WIN, "solo Windows")
class OutlookRealTests(unittest.TestCase):
    def test_sin_outlook_abierto_motivo_legible_y_rapido(self):
        try:
            import win32com.client  # noqa: F401
        except ImportError:
            self.skipTest("sin pywin32")
        t0 = time.time()
        m, reason = calendario.outlook_current_meeting()
        self.assertIsNone(m)
        self.assertIn("Outlook", reason)
        self.assertLess(time.time() - t0, 9)
        with open(os.path.join(ART, "outlook_sin_abrir.json"), "w", encoding="utf-8") as f:
            json.dump({"reason": reason, "segundos": round(time.time() - t0, 2)}, f, ensure_ascii=False)

    def test_fecha_jet_regional_sin_segundos(self):
        s = calendario.fecha_jet(datetime(2026, 10, 31, 14, 5, 9))
        self.assertIn("2026", s)
        self.assertTrue("14:05" in s or "2:05" in s, s)
        self.assertNotIn(":09", s)


@unittest.skipUnless(WIN, "solo Windows")
class FinDeLlamadaWindowsTests(unittest.TestCase):
    """B6, contra el Windows de verdad: el registro de privacidad del micro (una entrada NonPackaged como la
    que deja el Teams clásico, escrita en HKCU) con un proceso «ms-teams.exe» de verdad (ping.exe copiado con ese
    nombre), y la ventana de la reunión (tkinter con el título de Teams). Lo que no se puede aquí: el Teams real."""
    BASE = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone\NonPackaged"

    def setUp(self):
        import shutil
        import winreg
        self.winreg = winreg
        self.dir = tempfile.mkdtemp(prefix="tenca-teams-")
        self.exe = os.path.join(self.dir, "ms-teams.exe")
        shutil.copy(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "PING.EXE"), self.exe)
        self.nombre = self.exe.replace("\\", "#")
        self.key = winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.BASE + "\\" + self.nombre)
        self.proc = None
        import recording
        self.recording = recording
        recording._IMAGES.update(at=-1e9, set=None)

    def tearDown(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(10)
        self.key.Close()
        try:
            self.winreg.DeleteKey(self.winreg.HKEY_CURRENT_USER, self.BASE + "\\" + self.nombre)
        except OSError:
            pass
        self.recording._IMAGES.update(at=-1e9, set=None)

    def poner(self, start, stop):
        self.winreg.SetValueEx(self.key, "LastUsedTimeStart", 0, self.winreg.REG_QWORD, start)
        self.winreg.SetValueEx(self.key, "LastUsedTimeStop", 0, self.winreg.REG_QWORD, stop)
        self.recording._IMAGES.update(at=-1e9, set=None)

    def ft(self, hace_s=0.0):
        return int((time.time() - hace_s + 11644473600) * 10_000_000)

    def test_registro_y_proceso_de_verdad(self):
        rec = self.recording
        self.proc = subprocess.Popen([self.exe, "-n", "120", "127.0.0.1"], stdout=subprocess.DEVNULL)
        time.sleep(1.0)
        self.poner(self.ft(300), 0)
        self.assertEqual(rec.teams_mic_estado(), "uso")
        self.assertEqual(rec.mic_meeting_app(), "Teams")  # lo mismo que ve el vigilante de llamadas
        # coste de una lectura (lo que hace el vigilante cada 8 s, y cada segundo solo en los ~40 s del final)
        rec._IMAGES.update(at=-1e9, set=None)
        t0 = time.perf_counter()
        rec.teams_mic_estado()
        primera = time.perf_counter() - t0
        t0 = time.perf_counter()
        for _ in range(20):
            rec.teams_mic_estado()
        cacheada = (time.perf_counter() - t0) / 20
        print(f"\n   teams_mic_estado: {primera * 1000:.0f} ms con tasklist, {cacheada * 1000:.1f} ms con la caché",
              flush=True)
        with open(os.path.join(ART, "teams_mic_coste.json"), "w", encoding="utf-8") as f:
            json.dump({"con_tasklist_ms": round(primera * 1000, 1), "con_cache_ms": round(cacheada * 1000, 2)}, f)
        # se cierra Teams sin que Windows apunte el fin: la entrada sigue «en uso» sin proceso; sin Teams no hay
        # llamada (cerrar Teams también es colgar)
        self.proc.kill()
        self.proc.wait(10)
        rec._IMAGES.update(at=-1e9, set=None)
        self.assertEqual(rec.teams_mic_estado(), "libre")
        # cuelga bien: Windows apunta el fin
        self.poner(self.ft(300), self.ft(1))
        self.assertEqual(rec.teams_mic_estado(), "libre")

    def test_ventanas_de_la_reunion_de_verdad(self):
        exes = ("python.exe", "pythonw.exe")
        self.assertEqual(calendario.teams_reuniones(exe_names=exes), set())
        titulo = "Comité de seguimiento | Microsoft Teams"
        p = subprocess.Popen([sys.executable, "-c", TeamsVentanaTests.SCRIPT, titulo])
        q = subprocess.Popen([sys.executable, "-c", TeamsVentanaTests.SCRIPT, "Chat | Ana | Microsoft Teams"])
        try:
            for _ in range(100):
                if calendario.teams_reuniones(exe_names=exes):
                    break
                time.sleep(0.1)
            # la reunión, con su título limpio; la ventana principal (Chat) no cuenta
            self.assertEqual(calendario.teams_reuniones(exe_names=exes), {"Comité de seguimiento"})
            self.assertEqual(calendario.teams_reuniones(), set())  # con los exe de Teams de verdad, nada
        finally:
            for x in (p, q):
                x.terminate()
                x.wait(10)
        for _ in range(50):
            if calendario.teams_reuniones(exe_names=exes) == set():
                break
            time.sleep(0.1)
        self.assertEqual(calendario.teams_reuniones(exe_names=exes), set())


if __name__ == "__main__":
    unittest.main()
