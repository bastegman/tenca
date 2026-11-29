# -*- coding: utf-8 -*-
"""Ronda del 29/11/2026, parte de interfaz, en un navegador real (Playwright + Chromium):

- 15: «Copiar ruta» y «Copiar ruta del resumen» en el menú «⋯» de la reunión, con la ruta completa entre comillas y el
  aviso «Ruta copiada».
- 11: el límite del vocabulario a la vista, en términos (no en tokens), desde que se abre: el editor de listas y el
  vocabulario de las reuniones sin proyecto de Ajustes.
- 2: «Estado» fuera de la tabla de Reuniones y de Detalles (lo guardado no se toca).

Se salta sin Playwright (la CI lo instala en `ui-smoke.yml`)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

from support import REPO, srt_text, wav_bytes, nuevo_contexto
from test_ui_smoke import PERMITIDAS, puerto_libre

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - sin Playwright el test se salta
    sync_playwright = None


def mismo(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


@unittest.skipUnless(sync_playwright, "playwright no instalado")
class Ronda1129Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="tenca-ui-1129-")
        cls.root = os.path.join(cls.tmp, "Tenca")
        shutil.copytree(os.path.join(REPO, "_app"), os.path.join(cls.root, "_app"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        cls.datos = os.path.join(cls.tmp, "datos")
        os.makedirs(cls.datos)
        with open(os.path.join(cls.datos, "settings.json"), "w", encoding="utf-8") as f:
            json.dump({"language": "es"}, f)
        cls.reuniones()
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
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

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
    def reuniones(cls):
        """Dos reuniones en una carpeta con espacios: una con transcripción y resumen, otra solo con transcripción. La
        primera lleva «Estado» en su cabecera (lo de antes del punto 2)."""
        d = os.path.join(cls.root, "Carpeta con espacios")
        os.makedirs(d)
        for nombre, resumen in (("2026-11-27 10-00-00 Con resumen", True), ("2026-11-28 10-00-00 Sin resumen", False)):
            base = os.path.join(d, nombre)
            with open(base + ".wav", "wb") as f:
                f.write(wav_bytes(1.0))
            with open(base + ".srt", "w", encoding="utf-8") as f:
                f.write(srt_text([(0.5, 9.5, "Hola a todos."), (10.5, 19.5, "Seguimos.")]))
            with open(base + ".txt", "w", encoding="utf-8") as f:
                f.write("Hola a todos. Seguimos.\n")
            if resumen:
                with open(base + ".resumen.md", "w", encoding="utf-8") as f:
                    f.write("## Resumen\n\nSe habló de todo.\n")
                with open(base + ".md", "w", encoding="utf-8") as f:
                    f.write("---\nestado: Revisada\n---\n")
        cls.con = "Carpeta con espacios/2026-11-27 10-00-00 Con resumen.wav"
        cls.sin = "Carpeta con espacios/2026-11-28 10-00-00 Sin resumen.wav"
        cls.con_abs = os.path.join(d, "2026-11-27 10-00-00 Con resumen")

    def api(self, path, body=None):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"X-Chuleta-Token": self.token, "X-Audios": "1",
                                              "Content-Type": "application/json"})
        return json.load(urllib.request.urlopen(req, timeout=10))

    def pagina(self):
        ctx = nuevo_contexto(self.browser, bypass_csp=True, permissions=["clipboard-read", "clipboard-write"])
        self.addCleanup(ctx.close)
        pg = ctx.new_page()
        errores, red = [], []
        pg.on("console", lambda m: errores.append(f"console.{m.type}: {m.text}") if m.type == "error" else None)
        pg.on("pageerror", lambda e: errores.append(f"pageerror: {e}"))
        pg.on("response", lambda r: red.append(f"{r.status} {r.url}") if r.status >= 400 else None)
        pg.goto(f"{self.base}/?t={self.token}", wait_until="networkidle")
        pg.wait_for_selector("#main h1", timeout=15000)
        return pg, errores, red

    def abrir(self, rel):
        pg, errores, red = self.pagina()
        pg.evaluate("p => { location.hash = '#/a/' + encodeURIComponent(p); }", rel)
        pg.wait_for_selector("#aHead [data-act='mas']", timeout=15000)
        return pg, errores, red

    def limpio(self, errores, red):
        red = [r for r in red if not any(p in r for p in PERMITIDAS)]
        return [e for e in errores if not (not red and "Failed to load resource" in e)], red

    def toast_con(self, pg, txt):
        pg.wait_for_function("t => [...document.querySelectorAll('.toast')].some(x => x.textContent.includes(t))",
                             arg=txt, timeout=5000)

    # ------------------------------------------------------------------ 15
    def test_copiar_ruta_y_ruta_del_resumen(self):
        pg, errores, red = self.abrir(self.con)
        pg.click("#aHead [data-act='mas']")
        menu = pg.inner_text("#aHead .pmenu")
        self.assertIn("Copiar ruta", menu)
        self.assertIn("Copiar ruta del resumen", menu)
        pg.click("#aHead .pmenu [data-act='copy-ruta']")
        self.toast_con(pg, "Ruta copiada")
        copiado = pg.evaluate("navigator.clipboard.readText()")
        self.assertTrue(copiado.startswith('"') and copiado.endswith('"'), copiado)
        self.assertTrue(mismo(copiado[1:-1], self.con_abs + ".txt"), copiado)
        self.assertTrue(os.path.isabs(copiado[1:-1]))
        pg.click("#aHead [data-act='mas']")
        pg.click("#aHead .pmenu [data-act='copy-ruta-sum']")
        pg.wait_for_function("() => navigator.clipboard.readText().then(t => t.includes('.resumen.md'))", timeout=5000)
        copiado = pg.evaluate("navigator.clipboard.readText()")
        self.assertTrue(mismo(copiado.strip('"'), self.con_abs + ".resumen.md"), copiado)
        self.assertEqual(self.limpio(errores, red), ([], []))

    def test_sin_resumen_no_ofrece_su_ruta(self):
        pg, errores, red = self.abrir(self.sin)
        pg.click("#aHead [data-act='mas']")
        menu = pg.inner_text("#aHead .pmenu")
        self.assertIn("Copiar ruta", menu)
        self.assertNotIn("Copiar ruta del resumen", menu)
        self.assertEqual(self.limpio(errores, red), ([], []))

    def test_api_ruta(self):
        r = self.api("/api/ruta?path=" + urllib.request.quote(self.con))
        self.assertTrue(mismo(r["transcripcion"], self.con_abs + ".txt"))
        self.assertTrue(mismo(r["resumen"], self.con_abs + ".resumen.md"))
        r = self.api("/api/ruta?path=" + urllib.request.quote(self.sin))
        self.assertIsNone(r["resumen"])
        with self.assertRaises(urllib.error.HTTPError) as e:  # fuera de las carpetas de la app: no
            self.api("/api/ruta?path=" + urllib.request.quote("../../etc/passwd"))
        self.assertIn(e.exception.code, (403, 404))

    # ------------------------------------------------------------------ 11
    def test_vocabulario_en_terminos_desde_que_se_abre(self):
        pg, errores, red = self.pagina()
        pg.click("#btnSettings")
        pg.wait_for_selector("#modal .dialog.aj", timeout=5000)
        pg.click(".aj-nav [data-sec='vocabulario']")
        # vacío y sin escribir nada: ya dice cuánto cabe, en términos
        pg.wait_for_function("() => (document.querySelector('#sPromptFit')?.textContent || '').includes('Caben unos')",
                             timeout=8000)
        txt = pg.inner_text("#sPromptFit")
        self.assertIn("términos", txt)
        self.assertNotIn("token", txt)
        # muchos términos: cuántos sobran, y cuáles
        pg.fill("#sPrompt", ", ".join(f"Término número {i}" for i in range(80)))
        pg.wait_for_function("() => /sobran \\d+/.test(document.querySelector('#sPromptFit')?.textContent || '')",
                             timeout=8000)
        txt = pg.inner_text("#sPromptFit")
        self.assertIn("80 términos", txt)
        self.assertIn("Término número 79", txt)
        self.assertNotIn("token", txt)
        # unos pocos: cuántos caben aún
        pg.fill("#sPrompt", "Alfa, Beta, Gamma")
        pg.wait_for_function(
            "() => /caben unos \\d+ más/.test(document.querySelector('#sPromptFit')?.textContent || '')", timeout=8000)
        self.assertIn("3 términos", pg.inner_text("#sPromptFit"))
        self.assertEqual(self.limpio(errores, red), ([], []))

    def test_editor_de_lista_lo_dice_al_abrirse(self):
        pg, errores, red = self.pagina()
        pg.evaluate("openVocabEditor(null, () => closeModal())")
        pg.wait_for_selector("#veFit", timeout=5000)
        txt = pg.inner_text("#veFit")  # al abrirse, sin esperar a la respuesta del servidor
        self.assertIn("Caben unos", txt)
        self.assertNotIn("token", txt)
        pg.fill("#veTerms", "Alfa, Beta")
        pg.wait_for_function("() => (document.querySelector('#veFit')?.textContent || '').includes('2 términos')",
                             timeout=8000)
        self.assertIn("más", pg.inner_text("#veFit"))
        self.assertEqual(self.limpio(errores, red), ([], []))

    # ------------------------------------------------------------------ 2
    def test_estado_fuera_de_la_vista(self):
        pg, errores, red = self.pagina()
        pg.evaluate("location.hash = '#/r/'")
        pg.wait_for_selector(".db-table table", timeout=10000)
        cab = pg.inner_text(".db-table thead")
        self.assertNotIn("Estado", cab)
        self.assertEqual(pg.locator("[data-tbl='estado']").count(), 0)
        grupos = pg.eval_on_selector("[data-tbl='group']", "s => [...s.options].map(o => o.textContent)")
        self.assertNotIn("Agrupar por estado", grupos)
        # en Detalles de la reunión que lo lleva en su cabecera, tampoco
        pg.evaluate("p => { location.hash = '#/a/' + encodeURIComponent(p); }", self.con)
        pg.wait_for_selector("#aHead .pdet", timeout=10000)
        pg.evaluate("document.querySelector('#aHead .pdet').open = true")
        self.assertEqual(pg.locator("#aHead [data-prop='estado']").count(), 0)
        # lo guardado sigue ahí
        with open(self.con_abs + ".md", encoding="utf-8") as f:
            self.assertIn("estado: Revisada", f.read())
        self.assertEqual(self.limpio(errores, red), ([], []))


if __name__ == "__main__":
    unittest.main()
