# -*- coding: utf-8 -*-
"""Ronda del 29/11/2026, parte de interfaz, en un navegador real (Playwright + Chromium):

- 15: «Copiar ruta» y «Copiar ruta del resumen» en el menú «⋯» de la reunión, con la ruta completa entre comillas y el
  aviso «Ruta copiada».
- 11: el límite del vocabulario a la vista, en términos (no en tokens), desde que se abre: el editor de listas y el
  vocabulario de las reuniones sin proyecto de Ajustes.
- 2: «Estado» fuera de la tabla de Reuniones y de Detalles (lo guardado no se toca).
- 13 (la parte de Ajustes): «Audios» con el valor de serie y, aparte, la confirmación para las reuniones de antes. El
  motor (audio_defecto, /api/conservar/*) es de la rama de Linus: aquí se simula con page.route, con su contrato
  (COORDINACION.md de la ronda).
- 10: «Quién habla» de la que más habla a la que menos, con minutos y %, y las que hablan poco plegadas y sin nombre.
- 5: «Oír» una voz no mueve la página (antes bajaba hasta esa frase y se perdía el bloque).
- 8: Reuniones por días, de lo más antiguo a lo que viene (las citas de Outlook), y se abre en «Hoy».
- 7 (la parte visual): ordenar carpetas arrastrando (o con ↑ ↓), ocultarlas del panel, y una reunión, una línea.

Se salta sin Playwright (la CI lo instala en `ui-smoke.yml`). Con NOTAS_CAPTURAS=<carpeta>, deja capturas de cada
punto en esa carpeta."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from datetime import datetime, timedelta

from support import REPO, srt_text, wav_bytes, nuevo_contexto
from test_ui_smoke import PERMITIDAS, puerto_libre

import voices  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - sin Playwright el test se salta
    sync_playwright = None


def sin_fecha(rutas):
    """Sin la carpeta de una reunión (va con su fecha delante): solo las de nombre."""
    return [r for r in rutas if not r.rsplit("/", 1)[-1][:1].isdigit()]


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
            json.dump({"language": "es", "voices_enabled": True}, f)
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
        cls.voces()
        cls.antiguas()
        for n in ("Zeta", "Alfa", "Beta"):  # tres carpetas hermanas más, para ordenar
            os.makedirs(os.path.join(cls.root, "Orden", n))
            with open(os.path.join(cls.root, "Orden", n, "2026-11-20 10-00-00 Algo.wav"), "wb") as fh:
                fh.write(wav_bytes(0.5, rate=8000, channels=1))
        # la carpeta que la app crea para una reunión, con un documento al lado (una exportación)
        dr = os.path.join(cls.root, "Orden", "2026-11-21 10-00-00 Con documento")
        os.makedirs(dr)
        with open(os.path.join(dr, "2026-11-21 10-00-00 Con documento.wav"), "wb") as fh:
            fh.write(wav_bytes(0.5, rate=8000, channels=1))
        with open(os.path.join(dr, "Acta exportada.md"), "w", encoding="utf-8") as fh:
            fh.write("# Acta\n")
        with open(os.path.join(cls.root, "Orden", "Alfa", "Notas sueltas.md"), "w", encoding="utf-8") as fh:
            fh.write("# Notas\n")  # un documento suelto en una carpeta normal
        cls.con = "Carpeta con espacios/2026-11-27 10-00-00 Con resumen.wav"
        cls.sin = "Carpeta con espacios/2026-11-28 10-00-00 Sin resumen.wav"
        cls.con_abs = os.path.join(d, "2026-11-27 10-00-00 Con resumen")

    # h1 300 s, h2 60 s, h3 8 s (breve: menos de 10 s) y h4 10 s (no es breve, pero es el 2,6 % del tiempo de voz)
    VOCES = [("h1", 0, 300), ("h2", 300, 360), ("h3", 360, 368), ("h4", 368, 378)]

    @classmethod
    def voces(cls):
        """Una reunión de 6 min 20 s con cuatro voces y una frase cada 10 s (la página es larga: «Oír» la h2, que habla
        a partir del min 5, haría bajar la página hasta allí si la transcripción siguiera al audio)."""
        d = os.path.join(cls.root, "Voces")
        os.makedirs(d)
        base = os.path.join(d, "2026-11-26 09-00-00 Comité")
        with open(base + ".wav", "wb") as f:
            f.write(wav_bytes(380.0, rate=8000, channels=1))
        segs = [(s + 0.5, s + 9.5, f"Frase {s // 10}: seguimos con el punto del orden del día, sin prisa y con calma.")
                for s in range(0, 380, 10)]
        with open(base + ".srt", "w", encoding="utf-8") as f:
            f.write(srt_text(segs))
        voices.write_sidecar(base + voices.SIDECAR_EXT, {
            "version": 1, "tramos": [{"inicio": a, "fin": b, "h": h} for h, a, b in cls.VOCES],
            "hablantes": {h: {"segundos": float(b - a), "persona": None, "breve": (b - a) < voices.BREVE_S}
                          for h, a, b in cls.VOCES}})
        cls.voz = "Voces/2026-11-26 09-00-00 Comité.wav"

    @classmethod
    def antiguas(cls):
        """Una reunión cada día del último mes y una de hoy a primera hora: la tabla es más larga que la ventana."""
        d = os.path.join(cls.root, "Antiguas")
        os.makedirs(d)
        hoy = datetime.now().replace(hour=0, minute=0, second=1, microsecond=0)
        for k in range(0, 31):
            f = hoy - timedelta(days=k) + (timedelta(hours=10) if k else timedelta())
            with open(os.path.join(d, f.strftime("%Y-%m-%d %H-%M-%S") + f" Seguimiento {k}.wav"), "wb") as fh:
                fh.write(wav_bytes(0.5, rate=8000, channels=1))

    def hoy_en_vista(self, pg):
        pos = pg.evaluate("""() => { const m = document.querySelector('#main').getBoundingClientRect(),
            h = document.querySelector('.db-table tr[data-hoy]').getBoundingClientRect();
            return { top: h.top - m.top, bottom: m.bottom - h.bottom,
                     scroll: document.querySelector('#main').scrollTop }; }""")
        self.assertGreaterEqual(pos["top"], 0, pos)
        self.assertGreaterEqual(pos["bottom"], 0, pos)
        return pos

    def abrir_quien(self):
        pg, errores, red = self.abrir(self.voz)
        pg.wait_for_selector("#aVoz [data-act='qh-abrir']", timeout=15000)
        pg.click("#aVoz [data-act='qh-abrir']")
        pg.wait_for_selector("#qhBloque .qh-fila", timeout=10000)
        return pg, errores, red

    def api(self, path, body=None):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"X-Chuleta-Token": self.token, "X-Audios": "1",
                                              "Content-Type": "application/json"})
        return json.load(urllib.request.urlopen(req, timeout=10))

    def captura(self, pg, nombre):
        carpeta = os.environ.get("NOTAS_CAPTURAS")
        if carpeta:
            os.makedirs(carpeta, exist_ok=True)
            pg.screenshot(path=os.path.join(carpeta, nombre + ".png"))

    def pagina(self, rutas=None):
        ctx = nuevo_contexto(self.browser, bypass_csp=True, permissions=["clipboard-read", "clipboard-write"],
                             viewport={"width": 1400, "height": 880})
        self.addCleanup(ctx.close)
        pg = ctx.new_page()
        for patron, fn in (rutas or {}).items():  # antes de cargar: /api/config se pide al arrancar
            pg.route(patron, fn)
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
        self.captura(pg, "15_menu_copiar_ruta")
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
        self.captura(pg, "11_vocab_ajustes_vacio")
        # muchos términos: cuántos sobran, y cuáles
        pg.fill("#sPrompt", ", ".join(f"Término número {i}" for i in range(80)))
        pg.wait_for_function("() => /sobran \\d+/.test(document.querySelector('#sPromptFit')?.textContent || '')",
                             timeout=8000)
        txt = pg.inner_text("#sPromptFit")
        self.assertIn("80 términos", txt)
        self.assertIn("Término número 25", txt)  # los primeros que no entran, y cuántos más
        self.assertIn("y 49 más", txt)
        self.assertNotIn("token", txt)
        self.captura(pg, "11_vocab_ajustes_sobran")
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
        self.captura(pg, "11_vocab_editor")
        self.assertEqual(self.limpio(errores, red), ([], []))

    # ------------------------------------------------------------------ 10
    def test_quien_habla_por_participacion_y_las_que_hablan_poco(self):
        pg, errores, red = self.abrir(self.voz)
        pg.wait_for_selector("#aVoz [data-act='qh-abrir']", timeout=15000)
        barra = pg.inner_text("#aVoz .voz-bar")
        self.assertIn("2 personas (y 2 que hablan poco)", barra)
        self.assertIn("Ponles nombre (2)", barra)  # solo las que importan
        pg.click("#aVoz [data-act='qh-abrir']")
        pg.wait_for_selector("#qhBloque .qh-principal .qh-fila", timeout=10000)
        principal = pg.eval_on_selector_all("#qhBloque .qh-principal .qh-fila", "fs => fs.map(f => f.dataset.h)")
        self.assertEqual(principal, ["h1", "h2"])  # de la que más habla a la que menos
        t1 = pg.inner_text("#qhBloque .qh-fila[data-h='h1'] .qh-t")
        self.assertIn("5 min", t1)
        self.assertIn("79 %", t1)  # 300 de 378 s
        pocas = pg.eval_on_selector_all("#qhBloque .qh-pocas .qh-fila", "fs => fs.map(f => f.dataset.h)")
        self.assertEqual(pocas, ["h4", "h3"])
        self.assertFalse(pg.evaluate("document.querySelector('#qhBloque .qh-pocas').open"))  # plegadas
        self.assertIn("2 voces hablan poco", pg.inner_text("#qhBloque .qh-pocas summary"))
        self.assertIn("3 %", pg.inner_text("#qhBloque .qh-pocas summary"))
        # el foco, en la primera de las que importan
        self.assertEqual(pg.evaluate("document.activeElement.closest('.qh-fila')?.dataset.h"), "h1")
        # se pueden abrir y siguen abiertas tras repintar
        self.captura(pg, "10_quien_habla")
        pg.click("#qhBloque .qh-pocas summary")
        self.captura(pg, "10_quien_habla_pocas_abiertas")
        pg.evaluate("renderVoicesBar(curAudio())")
        self.assertTrue(pg.evaluate("document.querySelector('#qhBloque .qh-pocas').open"))
        self.assertEqual(self.limpio(errores, red), ([], []))

    # ------------------------------------------------------------------ 5
    def test_oir_una_voz_no_mueve_la_pagina(self):
        pg, errores, red = self.abrir_quien()
        pg.evaluate("document.querySelector('#aVoz').scrollIntoView({block: 'start'})")
        antes = pg.evaluate("document.querySelector('#main').scrollTop")
        pg.click("#qhBloque .qh-fila[data-h='h2'] [data-qh-oir]")
        # suena la muestra de h2 (desde el segundo 300)
        pg.wait_for_function("() => { const au = document.querySelector('#audio'); "
                             "return !au.paused && au.currentTime > 300.5; }", timeout=10000)
        time.sleep(1.5)  # unos timeupdate: con la transcripción siguiendo al audio, aquí ya habría bajado
        self.assertTrue(pg.evaluate("S.qhMuestra"))
        despues = pg.evaluate("document.querySelector('#main').scrollTop")
        self.assertLess(abs(despues - antes), 5, (antes, despues))
        dentro = pg.evaluate("""() => { const r = document.querySelector('#qhBloque').getBoundingClientRect(),
            m = document.querySelector('#main').getBoundingClientRect();
            return r.top < m.bottom && r.bottom > m.top; }""")
        self.assertTrue(dentro, "el bloque ya no se ve")
        # la frase que suena sí se marca, aunque no se vaya a ella
        self.assertTrue(pg.evaluate("!!document.querySelector('#txBody .s.cur')"))
        # al acabar la muestra (5 s), se para y todo vuelve a ser como siempre
        pg.wait_for_function("() => document.querySelector('#audio').paused", timeout=10000)
        self.assertFalse(pg.evaluate("S.qhMuestra"))
        self.assertEqual(self.limpio(errores, red), ([], []))

    # ------------------------------------------------------------------ 8
    def test_reuniones_abre_en_hoy_con_lo_de_antes_arriba_y_lo_que_viene_abajo(self):
        manana = (datetime.now() + timedelta(days=1)).replace(hour=9, minute=30, second=0, microsecond=0)

        def hoy(route):
            r = route.fetch()
            j = r.json()
            ya = datetime.now().replace(microsecond=0) - timedelta(minutes=10)
            j["agenda"] = dict(j.get("agenda") or {}, estado="ok", leida=datetime.now().isoformat(), citas=[
                {"subject": "Comité de mañana", "start": manana.isoformat(),
                 "end": (manana + timedelta(hours=1)).isoformat()},
                {"subject": "La que ya ha empezado", "start": ya.isoformat(),
                 "end": (ya + timedelta(hours=1)).isoformat()}])
            route.fulfill(response=r, json=j)

        pg, errores, red = self.pagina({"**/api/hoy*": hoy})
        pg.evaluate("localStorage.removeItem('tbl')")
        pg.evaluate("location.hash = '#/r/'")
        pg.wait_for_selector(".db-table tr[data-hoy]", timeout=10000)
        self.assertEqual(pg.input_value("[data-tbl='group']"), "day")
        self.assertEqual(pg.input_value("[data-tbl='sort']"), "asc")
        # «Hoy» a la vista (arriba si hay bastante debajo; si no, donde acaba la tabla), con lo de antes encima
        pos = self.hoy_en_vista(pg)
        self.assertGreater(pos["scroll"], 200, pos)
        filas = pg.eval_on_selector_all(".db-table tbody tr", "trs => trs.map(t => t.textContent.trim().slice(0, 40))")
        i_hoy = next(i for i, x in enumerate(filas) if x.startswith("Hoy"))
        self.assertTrue(any(x.startswith("Ayer") for x in filas[:i_hoy]), filas[:i_hoy])
        # lo que viene, debajo: la cita de Outlook de mañana, que no se abre y se puede preparar
        pg.wait_for_selector(".db-table tr.tcita", timeout=10000)
        self.captura(pg, "08_reuniones_abre_en_hoy")
        cita = pg.inner_text(".db-table tr.tcita:has-text('Comité de mañana')")
        self.assertIn("Comité de mañana", cita)
        # la que ya ha empezado: sin «Preparar» (como en Hoy: se cambia en la tarjeta de grabar)
        empezada = ".db-table tr.tcita:has-text('La que ya ha empezado')"
        self.assertIn("Ahora", pg.inner_text(empezada))
        self.assertEqual(pg.locator(empezada + " [data-act='hoy-preparar']").count(), 0)
        self.assertIn("De tu Outlook", cita)
        self.assertIn("Preparar", cita)
        filas = pg.eval_on_selector_all(".db-table tbody tr", "trs => trs.map(t => t.textContent.trim().slice(0, 40))")
        self.assertGreater(next(i for i, x in enumerate(filas) if "Comité de mañana" in x),
                           next(i for i, x in enumerate(filas) if x.startswith("Hoy")))
        self.assertTrue(any(x.startswith("Mañana") for x in filas), filas)
        # la cifra de arriba cuenta solo lo grabado
        self.assertNotIn(str(len(filas)), pg.inner_text(".db-head h1 .sub"))
        # con «Más recientes primero», lo que viene queda arriba y se sigue abriendo en «Hoy»
        pg.select_option("[data-tbl='sort']", "desc")
        pg.wait_for_selector(".db-table tr[data-hoy]", timeout=5000)
        pos = self.hoy_en_vista(pg)
        self.assertLess(pos["top"], 80, pos)  # arriba: debajo hay un mes de reuniones
        self.assertEqual(self.limpio(errores, red), ([], []))

    # ------------------------------------------------------------------ 7
    def hijas(self, pg, padre):
        """Las carpetas hermanas de nombre (no la de una reunión, que va con fecha) que salen en el panel."""
        todas = pg.evaluate("""p => [...document.querySelectorAll('#tree .trow.folder')].map(r => r.dataset.folder)
            .filter(x => x.startsWith(p + '/') && !x.slice(p.length + 1).includes('/'))""", padre)
        return sin_fecha(todas)

    def test_carpetas_ordenar_y_ocultar(self):
        pg, errores, red = self.pagina()
        pg.evaluate("S.exp.add('Orden'); renderTree()")
        self.assertEqual(self.hijas(pg, "Orden"), ["Orden/Alfa", "Orden/Beta", "Orden/Zeta"])  # por nombre
        # arrastrar Zeta delante de Alfa
        pg.locator("#tree [data-folder='Orden/Zeta']").drag_to(pg.locator("#tree [data-folder='Orden/Alfa']"),
                                                               target_position={"x": 20, "y": 2})
        pg.wait_for_function("() => { const o = (S.config.carpetas_orden || {})['Orden'] || []; "
                             "return o.includes('Orden/Zeta') && o.indexOf('Orden/Zeta') < o.indexOf('Orden/Alfa'); }",
                             timeout=5000)
        self.assertEqual(self.hijas(pg, "Orden"), ["Orden/Zeta", "Orden/Alfa", "Orden/Beta"])
        self.assertEqual(sin_fecha(self.api("/api/config")["carpetas_orden"]["Orden"]),
                         ["Orden/Zeta", "Orden/Alfa", "Orden/Beta"])
        # con teclado: en «Ordenar y ocultar», ↓ en Zeta
        pg.click("#tree [data-carp-editar]")
        pg.wait_for_selector("#tree .carp-ayuda", timeout=3000)
        self.captura(pg, "07_ordenar_y_ocultar")
        pg.click("#tree [data-folder='Orden/Zeta'] [data-carp-mover='1']")
        pg.wait_for_function("() => { const o = (S.config.carpetas_orden || {})['Orden'] || []; "
                             "return o.indexOf('Orden/Zeta') > o.indexOf('Orden/Alfa'); }", timeout=5000)
        self.assertEqual(self.hijas(pg, "Orden"), ["Orden/Alfa", "Orden/Zeta", "Orden/Beta"])
        # ocultar Beta: en este modo se ve tachada; al terminar, no sale, y abajo dice cuántas hay ocultas
        pg.click("#tree [data-folder='Orden/Beta'] [data-carp-ojo]")
        pg.wait_for_function("() => (S.config.carpetas_ocultas || []).includes('Orden/Beta')", timeout=5000)
        self.assertIn("oculta", pg.get_attribute("#tree [data-folder='Orden/Beta']", "class"))
        pg.click("#tree .tsec [data-carp-editar]")
        self.assertEqual(self.hijas(pg, "Orden"), ["Orden/Alfa", "Orden/Zeta"])
        self.assertIn("1 carpeta oculta", pg.inner_text("#tree .carp-ocultas"))
        self.captura(pg, "07_una_oculta")
        # buscando, sí sale
        pg.fill("#filter", "Beta")
        pg.wait_for_selector("#tree [data-folder='Orden/Beta']", timeout=3000)
        pg.fill("#filter", "")
        # renombrar Zeta: su sitio va con ella
        self.api("/api/rename-folder", {"path": "Orden/Zeta", "name": "Omega"})
        st = self.api("/api/config")
        self.assertEqual(sin_fecha(st["carpetas_orden"]["Orden"]), ["Orden/Alfa", "Orden/Omega", "Orden/Beta"])
        self.assertEqual(st["carpetas_ocultas"], ["Orden/Beta"])
        self.api("/api/carpetas/ocultar", {"path": "Orden/Beta", "oculta": False})
        self.api("/api/rename-folder", {"path": "Orden/Omega", "name": "Zeta"})
        self.assertEqual(self.limpio(errores, red), ([], []))

    def test_una_reunion_una_linea(self):
        """La carpeta que la app crea para una reunión se ve como la reunión aunque lleve un documento al lado; el
        documento se ve en la página de la reunión, y en el panel solo si se pide."""
        def arbol(route):
            r = route.fetch()
            j = r.json()

            def marcar(n):
                if n.get("path") == "Orden/2026-11-21 10-00-00 Con documento":
                    n["mia"] = True  # la app la creó para esa reunión (el servidor lo lee de su registro)
                for x in n.get("folders") or []:
                    marcar(x)
            marcar(j.get("tree") or j)
            route.fulfill(response=r, json=j)

        pg, errores, red = self.pagina({"**/api/tree*": arbol})
        pg.evaluate("S.exp.add('Orden'); S.exp.add('Orden/Alfa'); renderTree()")
        rel = "Orden/2026-11-21 10-00-00 Con documento"
        self.assertEqual(pg.locator(f"#tree .trow.folder[data-folder='{rel}']").count(), 0)
        self.assertEqual(pg.locator(f"#tree .trow.audio[data-audio='{rel}/2026-11-21 10-00-00 Con documento.wav']")
                         .count(), 1)
        self.assertEqual(pg.locator("#tree .trow.doc").count(), 0)  # los documentos sueltos, no
        pg.click(f"#tree .trow.audio[data-audio='{rel}/2026-11-21 10-00-00 Con documento.wav']")
        pg.wait_for_selector("#aHead .related", timeout=10000)
        self.assertIn("Acta exportada.md", pg.inner_text("#aHead .related"))
        # «Ver también los documentos»
        pg.click("#tree [data-carp-editar]")
        pg.check("#tree [data-carp-docs]")
        pg.wait_for_selector("#tree .trow.doc", timeout=3000)
        pg.uncheck("#tree [data-carp-docs]")
        pg.click("#tree .tsec [data-carp-editar]")
        self.assertEqual(self.limpio(errores, red), ([], []))

    # ------------------------------------------------------------------ 13
    def test_audios_en_ajustes_y_las_reuniones_de_antes(self):
        estado = {"pol": "3-dias", "aplicar": [], "n": 12}

        politicas = ["guardar", "3-dias", "15-dias", "60-dias", "borrar"]  # lo que dice el servidor nuevo

        def config(route):
            r = route.fetch()
            j = r.json()
            j["audio_defecto"], j["audio_politicas"] = estado["pol"], politicas
            route.fulfill(response=r, json=j)

        def settings(route):
            body = json.loads(route.request.post_data or "{}")
            if "audio_defecto" in body:
                estado["pol"] = body["audio_defecto"]
            r = route.fetch()
            j = r.json()
            j["audio_defecto"], j["audio_politicas"] = estado["pol"], politicas
            route.fulfill(response=r, json=j)

        def anteriores(route):
            route.fulfill(json={"n": estado["n"], "bytes": 3_200_000_000, "ya": 4, "ya_bytes": 900_000_000,
                                "papelera_bytes": 500_000_000})

        def aplicar(route):
            body = json.loads(route.request.post_data)
            estado["aplicar"].append(body)
            if len(estado["aplicar"]) == 1:  # entre medias ha llegado otra reunión: el número ya no es el que se vio
                estado["n"] = 13
                return route.fulfill(status=409, json={"error": "Ya son 13", "n": 13})
            route.fulfill(json={"n": body["n"]})

        pg, errores, red = self.pagina({"**/api/config": config, "**/api/settings": settings,
                                        "**/api/conservar/anteriores*": anteriores,
                                        "**/api/conservar/aplicar": aplicar})
        pg.click("#btnSettings")
        pg.wait_for_selector("#modal .dialog.aj #agAudio", timeout=8000)
        sel = pg.locator("#agAudio")
        self.assertEqual(sel.input_value(), "3-dias")
        opciones = pg.eval_on_selector("#agAudio", "s => [...s.options].map(o => o.textContent)")
        self.assertEqual(opciones, ["Borrar al terminar", "Borrar a los 3 días", "Borrar a los 15 días",
                                    "Borrar a los 60 días", "No borrar"])
        self.assertIn("reuniones nuevas", pg.inner_text("label[for='agAudio']"))
        # las de antes: cuántas y cuánto ocupan, sin tocarlas
        pg.wait_for_selector("#agAudioAntes [data-aud-aplicar]", timeout=5000)
        antes = pg.inner_text("#agAudioAntes")
        self.assertIn("12 reuniones anteriores", antes)
        self.assertIn("3,2 GB", antes)
        self.assertEqual(estado["aplicar"], [])
        self.captura(pg, "13_ajustes_audios")
        # cambiar el de serie se guarda solo (y no aplica nada a las de antes)
        with pg.expect_response(lambda r: "/api/settings" in r.url):
            sel.select_option("15-dias")
        self.assertEqual(estado["pol"], "15-dias")
        pg.wait_for_function("() => (document.querySelector('#agAudioAntes')?.textContent || '').includes('15 días')",
                             timeout=5000)
        self.assertEqual(estado["aplicar"], [])
        # aplicar: confirmación aparte, con número, tamaño y el aviso de la papelera llena
        pg.click("#agAudioAntes [data-aud-aplicar]")
        pg.wait_for_selector(".sobre .btns [data-m='ok'], #modal .btns [data-m='ok']", timeout=5000)
        dialogo = pg.inner_text("body")
        self.assertIn("12 reuniones anteriores", dialogo)
        self.assertIn("3,2 GB", dialogo)
        self.assertIn("borra para siempre lo más antiguo", dialogo)
        self.captura(pg, "13_confirmar_anteriores")
        pg.click("text=Sí, a las 12")
        self.toast_con(pg, "Ha cambiado el número")
        self.assertEqual(estado["aplicar"][0], {"pol": "15-dias", "n": 12})
        pg.wait_for_function(
            "() => (document.querySelector('#agAudioAntes')?.textContent || '').includes('13 reuniones')", timeout=5000)
        pg.click("#agAudioAntes [data-aud-aplicar]")
        pg.click("text=Sí, a las 13")
        self.toast_con(pg, "13 reuniones anteriores")
        self.assertEqual(estado["aplicar"][1], {"pol": "15-dias", "n": 13})
        # «No borrar»: nada que ofrecer
        with pg.expect_response(lambda r: "/api/settings" in r.url):
            sel.select_option("guardar")
        pg.wait_for_function("() => !document.querySelector('#agAudioAntes [data-aud-aplicar]')", timeout=5000)
        red = [r for r in red if "/api/conservar/aplicar" not in r]  # el 409, el simulado
        self.assertEqual([r for r in red if not any(p in r for p in PERMITIDAS)], [])
        self.assertEqual([e for e in errores if "Failed to load resource" not in e], [])

    # ------------------------------------------------------------------ petición 1 (el interruptor de Ajustes)
    def test_parar_al_colgar_en_ajustes(self):
        """El motor (parar_al_colgar) es de la otra rama: aquí, con /api/config y /api/settings simulados."""
        estado = {"parar": True, "mandado": []}

        def config(route):
            r = route.fetch()
            j = r.json()
            j["parar_al_colgar"] = estado["parar"]
            route.fulfill(response=r, json=j)

        def settings(route):
            body = json.loads(route.request.post_data or "{}")
            estado["mandado"].append(body)
            if "parar_al_colgar" in body:
                estado["parar"] = body["parar_al_colgar"]
            r = route.fetch()
            j = r.json()
            j["parar_al_colgar"] = estado["parar"]
            route.fulfill(response=r, json=j)

        pg, errores, red = self.pagina({"**/api/config": config, "**/api/settings": settings})
        pg.click("#btnSettings")
        pg.wait_for_selector("#modal .dialog.aj #agParar", timeout=8000)
        self.assertTrue(pg.is_checked("#agParar"))
        self.assertIn("No terminar", pg.inner_text("label:has(#agParar)"))
        with pg.expect_response(lambda r: "/api/settings" in r.url):
            pg.uncheck("#agParar")
        self.assertIs(estado["parar"], False)
        self.assertTrue(any(b.get("parar_al_colgar") is False for b in estado["mandado"]))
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
