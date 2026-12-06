# -*- coding: utf-8 -*-
"""Diálogos, en un navegador real (Playwright + Chromium):

- «Volver a transcribir» una reunión con correcciones en el texto avisa de que se perderán antes de tirarlas; sin
  correcciones, la confirmación de siempre, también si las únicas son las que hizo Tenca con lo aprendido (se vuelven
  a aplicar). Con el servidor de verdad (la corrección se guarda con /api/transcript/save, que hace la copia del
  original); solo /api/transcribe se simula, para no transcribir.
- Los diálogos anidados van en pila: uno abierto encima (el editor de listas sobre Ajustes, Ajustes sobre la tarjeta
  de grabar) deja el de abajo intacto, y su cleanup se ejecuta cuando se cierra él, no cuando otro se abre encima.

Se salta sin Playwright (la CI lo instala en `ui-smoke.yml`)."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
import urllib.request

from support import REPO, srt_text, wav_bytes, nuevo_contexto
from test_ui_smoke import PERMITIDAS, puerto_libre

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - sin Playwright el test se salta
    sync_playwright = None


@unittest.skipUnless(sync_playwright, "playwright no instalado")
class DialogosTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="tenca-ui-dialogos-")
        cls.root = os.path.join(cls.tmp, "Tenca")
        shutil.copytree(os.path.join(REPO, "_app"), os.path.join(cls.root, "_app"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        cls.datos = os.path.join(cls.tmp, "datos")
        os.makedirs(cls.datos)
        with open(os.path.join(cls.datos, "settings.json"), "w", encoding="utf-8") as f:
            json.dump({"language": "es"}, f)
        d = os.path.join(cls.root, "Equipo")
        os.makedirs(d)
        for nombre in ("2026-11-27 10-00-00 Corregida", "2026-11-28 10-00-00 Sin tocar"):
            base = os.path.join(d, nombre)
            with open(base + ".wav", "wb") as f:
                f.write(wav_bytes(1.0))
            with open(base + ".srt", "w", encoding="utf-8") as f:
                f.write(srt_text([(0.5, 9.5, "Hola a todos."), (10.5, 19.5, "Seguimos.")]))
            with open(base + ".txt", "w", encoding="utf-8") as f:
                f.write("Hola a todos. Seguimos.\n")
        cls.corregida = "Equipo/2026-11-27 10-00-00 Corregida.wav"
        cls.sin_tocar = "Equipo/2026-11-28 10-00-00 Sin tocar.wav"
        cls.aprendida = "Equipo/2026-11-29 10-00-00 Aprendida.wav"
        cls.solo_tenca(cls.aprendida)
        cls.port = puerto_libre()
        cls.log = open(os.path.join(cls.tmp, "salida.log"), "w", encoding="utf-8")
        cls.proc = subprocess.Popen([sys.executable, os.path.join(cls.root, "_app", "server.py"), "--port",
                                     str(cls.port), "--data", cls.datos, "--no-browser"], cwd=cls.root,
                                    stdout=cls.log, stderr=subprocess.STDOUT,
                                    env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        cls.base = f"http://127.0.0.1:{cls.port}"
        token_file, fin, cls.token = os.path.join(cls.datos, "sesion.token"), time.time() + 60, None
        while time.time() < fin and cls.proc.poll() is None:
            if os.path.isfile(token_file):
                with open(token_file, encoding="utf-8") as f:
                    cls.token = f.read().strip()
                try:
                    req = urllib.request.Request(cls.base + "/api/ping", headers={"X-Chuleta-Token": cls.token})
                    if json.load(urllib.request.urlopen(req, timeout=2)).get("app") == "audios":
                        break
                except Exception:
                    pass
            time.sleep(0.3)
        else:
            cls.tearDownClass()
            raise unittest.SkipTest("el servidor de prueba no arrancó (ver salida.log)")
        # una corrección a mano, por la API de la app: el servidor guarda la copia de lo que transcribió Whisper
        cls.api("/api/transcript/save", {"path": cls.corregida, "segments": [
            {"start": 0.5, "end": 9.5, "text": "Hola a todas."}, {"start": 10.5, "end": 19.5, "text": "Seguimos."}]})
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def solo_tenca(cls, rel):
        """Una reunión que solo ha cambiado Tenca con lo aprendido, como la deja aprendido.aplicar_aprendido: la copia
        de lo de Whisper con «auto» en meta.json, el registro de lo cambiado y el texto ya cambiado."""
        base = os.path.join(cls.root, *os.path.splitext(rel)[0].split("/"))
        with open(base + ".wav", "wb") as f:
            f.write(wav_bytes(1.0))
        bdir = os.path.join(cls.datos, "originales", hashlib.md5(rel.encode("utf-8")).hexdigest())
        os.makedirs(bdir)
        for carpeta, texto in ((bdir + os.sep + "original", "Hola a orbalia."), (base, "Hola a Orvalia.")):
            with open(carpeta + ".srt", "w", encoding="utf-8") as f:
                f.write(srt_text([(0.5, 9.5, texto), (10.5, 19.5, "Seguimos.")]))
            with open(carpeta + ".txt", "w", encoding="utf-8-sig") as f:
                f.write(texto + "\nSeguimos.\n")
        with open(os.path.join(bdir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump({"path": rel, "at": time.time(), "auto": True}, f)
        with open(os.path.join(bdir, "aprendido.json"), "w", encoding="utf-8") as f:
            json.dump({"cambios": [{"start": 0.5, "de": "orbalia", "a": "Orvalia", "pos": 7,
                                    "texto": "Hola a Orvalia."}], "deshechas": [], "respondidas": []}, f)

    @classmethod
    def tearDownClass(cls):
        for attr in ("browser", "pw"):
            try:
                getattr(cls, attr).stop() if attr == "pw" else getattr(cls, attr).close()
            except Exception:
                pass
        if getattr(cls, "proc", None) and cls.proc.poll() is None:
            cls.proc.terminate()
            try:
                cls.proc.wait(10)
            except subprocess.TimeoutExpired:
                cls.proc.kill()
        try:
            cls.log.close()
        except Exception:
            pass
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def api(cls, path, body=None):
        req = urllib.request.Request(cls.base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"X-Chuleta-Token": cls.token, "X-Audios": "1",
                                              "Content-Type": "application/json"})
        return json.load(urllib.request.urlopen(req, timeout=10))

    def pagina(self):
        ctx = nuevo_contexto(self.browser, bypass_csp=True, viewport={"width": 1400, "height": 880})
        self.addCleanup(ctx.close)
        pg = ctx.new_page()
        self.transcribir = []

        def transcribe(route):  # no se transcribe de verdad: se apunta y se contesta como el servidor
            self.transcribir.append(json.loads(route.request.post_data or "{}"))
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"added": []}))
        pg.route("**/api/transcribe", transcribe)
        self.addCleanup(pg.unroute_all, behavior="ignoreErrors")
        errores, red = [], []
        pg.on("console", lambda m: errores.append(f"console.{m.type}: {m.text}") if m.type == "error" else None)
        pg.on("pageerror", lambda e: errores.append(f"pageerror: {e}"))
        pg.on("response", lambda r: red.append(f"{r.status} {r.url}") if r.status >= 400 else None)
        pg.goto(f"{self.base}/?t={self.token}", wait_until="networkidle")
        pg.wait_for_selector("#main h1", timeout=15000)
        pg.wait_for_function("() => window.__modulos", timeout=10000)
        return pg, errores, red

    def limpio(self, errores, red):
        red = [r for r in red if not any(p in r for p in PERMITIDAS)]
        return [e for e in errores if not (not red and "Failed to load resource" in e)], red

    def volver_a_transcribir(self, pg, rel):
        """Abre la reunión, «⋯» › «Volver a transcribir» y el botón de la caja: devuelve el texto de la confirmación."""
        pg.evaluate("p => { location.hash = '#/a/' + encodeURIComponent(p); }", rel)
        pg.wait_for_selector("#aHead [data-act='mas']", timeout=15000)
        pg.click("#aHead [data-act='mas']")
        pg.click("#aHead .pmenu [data-act='tx-toggle']")
        pg.click("#aBox [data-act='tx-go']")
        pg.wait_for_selector("#modal:not(.hidden) .dialog [data-m='ok']", timeout=5000)
        return pg.inner_text("#modal .dialog")

    # ------------------------------------------------------------------ «Volver a transcribir»
    def test_con_correcciones_avisa_de_que_se_pierden(self):
        pg, errores, red = self.pagina()
        texto = self.volver_a_transcribir(pg, self.corregida)
        self.assertIn("Se perderán las correcciones que hiciste en el texto", texto)
        self.assertIn("Volver a transcribir", pg.inner_text("#modal .dialog [data-m='ok']"))
        pg.click("#modal .dialog [data-m='no']")  # «Cancelar»: no se transcribe y el texto corregido sigue
        pg.wait_for_selector("#modal.hidden", state="attached", timeout=5000)
        pg.wait_for_timeout(300)
        self.assertEqual(self.transcribir, [])
        with open(os.path.join(self.root, "Equipo", "2026-11-27 10-00-00 Corregida.txt"), encoding="utf-8-sig") as f:
            self.assertIn("Hola a todas.", f.read())
        pg.click("#aBox [data-act='tx-go']")  # y aceptando, sí
        pg.wait_for_selector("#modal:not(.hidden) .dialog [data-m='ok']", timeout=5000)
        pg.click("#modal .dialog [data-m='ok']")
        pg.wait_for_function("() => document.querySelector('#modal').classList.contains('hidden')", timeout=5000)
        fin = time.time() + 5
        while not self.transcribir and time.time() < fin:
            pg.wait_for_timeout(100)
        self.assertEqual([t["paths"] for t in self.transcribir], [[self.corregida]])
        self.assertEqual(self.limpio(errores, red), ([], []))

    def test_solo_lo_que_cambio_tenca_la_confirmacion_de_siempre(self):
        self.assertTrue(self.api("/api/transcript?path=" + urllib.parse.quote(self.aprendida))["has_backup"])
        pg, errores, red = self.pagina()
        texto = self.volver_a_transcribir(pg, self.aprendida)
        self.assertIn("Sobrescribir la transcripción", texto)
        self.assertNotIn("correcciones", texto)
        pg.click("#modal .dialog [data-m='no']")
        self.assertEqual(self.limpio(errores, red), ([], []))

    def test_sin_correcciones_la_confirmacion_de_siempre(self):
        pg, errores, red = self.pagina()
        texto = self.volver_a_transcribir(pg, self.sin_tocar)
        self.assertIn("Sobrescribir la transcripción", texto)
        self.assertNotIn("correcciones", texto)
        pg.click("#modal .dialog [data-m='no']")
        self.assertEqual(self.limpio(errores, red), ([], []))

    # ------------------------------------------------------------------ diálogos en pila
    def test_pila_generica(self):
        """Uno de otra familia encima: el de abajo vuelve con sus nodos, y cada cleanup al cerrarse el suyo."""
        pg, errores, red = self.pagina()
        r = pg.evaluate("""async () => {
          const log = [];
          const abajo = openModal('<p>Abajo</p><input id="campoAbajo">', null, 'gr');
          S.modalCleanup = () => log.push('abajo');
          document.querySelector('#campoAbajo').value = 'escrito';
          const nodo = document.querySelector('#modal .dialog');
          const arriba = openModal('<p id="arriba">Arriba</p>', null, '');
          S.modalCleanup = () => log.push('arriba');
          const tras_abrir = log.slice();
          closeModal('A');
          const vuelta = document.querySelector('#modal .dialog') === nodo
            && document.querySelector('#campoAbajo').value === 'escrito' && !document.querySelector('#arriba')
            && !document.querySelector('#modal').classList.contains('hidden');
          const tras_arriba = log.slice();
          closeModal('B');
          const oculto = document.querySelector('#modal').classList.contains('hidden');
          return { tras_abrir, tras_arriba, vuelta, fin: log, oculto,
                   promesas: await Promise.race([Promise.all([arriba, abajo]),
                                                 new Promise(r => setTimeout(() => r('sin resolver'), 3000))]) };
        }""")
        self.assertEqual(r["tras_abrir"], [])  # abrir otro encima no ejecuta el cleanup del de abajo
        self.assertEqual(r["tras_arriba"], ["arriba"])
        self.assertTrue(r["vuelta"])
        self.assertEqual(r["fin"], ["arriba", "abajo"])
        self.assertTrue(r["oculto"])
        self.assertEqual(r["promesas"], ["A", "B"])
        self.assertEqual(self.limpio(errores, red), ([], []))

    def test_editor_de_listas_encima_de_ajustes(self):
        """El caso del inventario: el editor de listas abierto desde Ajustes. Escape en el editor vuelve a Ajustes
        (el mismo, con su cleanup sin ejecutar); Escape en Ajustes lo cierra y ejecuta el suyo."""
        pg, errores, red = self.pagina()
        pg.evaluate("() => openSettings()")
        pg.wait_for_selector("#modal:not(.hidden) .dialog.aj", timeout=10000)
        pg.evaluate("() => { document.querySelector('#modal .dialog.aj').marca = 1; }")
        self.assertTrue(pg.evaluate("() => document.body.classList.contains('aj-abierto')"))
        pg.evaluate("() => openVocabEditor(null)")
        pg.wait_for_function("() => !document.querySelector('#modal .dialog.aj')"
                             " && !document.querySelector('#modal').classList.contains('hidden')", timeout=5000)
        self.assertFalse(pg.evaluate("() => document.body.classList.contains('aj-abierto')"))
        pg.keyboard.press("Escape")
        pg.wait_for_selector("#modal:not(.hidden) .dialog.aj", timeout=5000)
        self.assertEqual(pg.evaluate("() => document.querySelector('#modal .dialog.aj').marca"), 1)  # el mismo
        self.assertTrue(pg.evaluate("() => document.body.classList.contains('aj-abierto')"))  # su cleanup, sin hacer
        pg.keyboard.press("Escape")
        pg.wait_for_function("() => document.querySelector('#modal').classList.contains('hidden')", timeout=5000)
        self.assertFalse(pg.evaluate("() => document.body.classList.contains('aj-abierto')"))  # ahora sí
        # «Cancelar» en el editor vuelve a Ajustes repintado (su `after`), sin dejar nada debajo
        pg.evaluate("() => openSettings()")
        pg.wait_for_selector("#modal:not(.hidden) .dialog.aj", timeout=10000)
        pg.evaluate("() => openVocabEditor(null)")
        pg.wait_for_function("() => !document.querySelector('#modal .dialog.aj')", timeout=5000)
        pg.click("#modal .dialog [data-m='no']")
        pg.wait_for_selector("#modal:not(.hidden) .dialog.aj", timeout=10000)
        self.assertEqual(pg.locator("#modal .dialog").count(), 1)
        pg.keyboard.press("Escape")
        pg.wait_for_function("() => document.querySelector('#modal').classList.contains('hidden')", timeout=5000)
        self.assertEqual(self.limpio(errores, red), ([], []))

    def test_ajustes_encima_de_la_tarjeta_de_grabar(self):
        """Ajustes abierto con la tarjeta de grabar debajo (p. ej. «Revisar en Ajustes» de un aviso): al cerrarlo
        vuelve la tarjeta con lo escrito, y su cleanup (parar la escucha de micrófonos) llega al cerrarla a ella."""
        pg, errores, red = self.pagina()
        pg.evaluate("() => abrirGrabar()")
        pg.wait_for_selector("#modal:not(.hidden) .dialog.gr #grNombre", timeout=10000)
        pg.fill("#grNombre", "Mi reunión")
        pg.evaluate("() => openSettings()")
        pg.wait_for_selector("#modal:not(.hidden) .dialog.aj", timeout=10000)
        self.assertTrue(pg.evaluate("() => G !== null"))  # la tarjeta sigue viva debajo
        pg.keyboard.press("Escape")
        pg.wait_for_selector("#modal:not(.hidden) .dialog.gr", timeout=5000)
        self.assertEqual(pg.input_value("#grNombre"), "Mi reunión")
        self.assertFalse(pg.evaluate("() => document.body.classList.contains('aj-abierto')"))  # el de Ajustes, hecho
        self.assertTrue(pg.evaluate("() => G !== null"))
        pg.keyboard.press("Escape")
        pg.wait_for_function("() => document.querySelector('#modal').classList.contains('hidden')", timeout=5000)
        self.assertTrue(pg.evaluate("() => G === null"))  # y el de la tarjeta, al cerrarla
        self.assertEqual(self.limpio(errores, red), ([], []))


if __name__ == "__main__":
    unittest.main()
