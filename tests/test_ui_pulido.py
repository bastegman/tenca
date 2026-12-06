# -*- coding: utf-8 -*-
"""Detalles de la interfaz de Reuniones, Quién habla, Ajustes y el logo, en un navegador real (Playwright + Chromium).

Cada test dice qué se ve mal sin el arreglo. El servidor es el de verdad; lo que depende del motor de voces (que en un
PC de pruebas puede no estar) se simula con page.route con el contrato de /api/hablantes y /api/voces.

Se salta sin Playwright (la CI lo instala en `ui-smoke.yml`)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

from support import REPO, srt_text, wav_bytes, nuevo_contexto
from test_ui_smoke import PERMITIDAS, puerto_libre

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - sin Playwright el test se salta
    sync_playwright = None


def hablantes(creado="2026-12-01T10:00:00", provisional=True, nombres=None, **mas):
    """Lo que da /api/hablantes de una reunión con tres voces: h1 «parece Ana» (o Ana, si no es provisional), h2 y h3
    sin nombre. nombres: {h: id de persona} para las que ya tienen nombre."""
    personas = mas.pop("personas", None) or [{"id": "p1", "nombre": "Ana"}, {"id": "p2", "nombre": "Luis"}]
    hs = {"h1": {"segundos": 300.0, "persona": "p1", "provisional": provisional, "label": "Persona 1"},
          "h2": {"segundos": 200.0, "persona": None, "label": "Persona 2"},
          "h3": {"segundos": 100.0, "persona": None, "label": "Persona 3"}}
    for h, pid in (nombres or {}).items():
        hs[h]["persona"] = pid
        hs[h]["label"] = next(p["nombre"] for p in personas if p["id"] == pid)
    r = {"exists": True, "hablantes": hs, "who": [], "known": 0 if provisional else 1, "personas": personas,
         "usuario": None, "enabled": True, "creado": creado, "proyecto": ""}
    r.update(mas)
    return r


@unittest.skipUnless(sync_playwright, "playwright no instalado")
class PulidoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="tenca-ui-pulido-")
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
    def reunion(cls, carpeta, nombre, md=None, resumen=None, segundos=60.0):
        d = os.path.join(cls.root, carpeta)
        os.makedirs(d, exist_ok=True)
        base = os.path.join(d, nombre)
        with open(base + ".wav", "wb") as f:
            f.write(wav_bytes(segundos, rate=8000, channels=1))
        with open(base + ".srt", "w", encoding="utf-8") as f:
            f.write(srt_text([(s + 0.5, s + 9.5, f"Frase {s // 10}.") for s in range(0, int(segundos), 10)]))
        if md:
            with open(base + ".md", "w", encoding="utf-8") as f:
                f.write(md)
        if resumen:
            with open(base + ".resumen.md", "w", encoding="utf-8") as f:
                f.write(resumen)
        return f"{carpeta}/{nombre}.wav"

    @classmethod
    def reuniones(cls):
        cls.legal = cls.reunion("Trabajo", "2026-11-20 10-00-00 Contratos", md="---\nworkstream: Legal\n---\n")
        cls.alfa = cls.reunion("Trabajo", "2026-11-21 10-00-00 Seguimiento",
                               md="---\nproyecto: Alfa\nworkstream: General\n---\n")
        cls.voz = cls.reunion("Voces", "2026-11-22 10-00-00 Comité", segundos=600.0)
        cls.resumen_raro = cls.reunion("Resumen", "2026-11-23 10-00-00 Acta", resumen=(
            "---\nmodelo: m\ngenerado: 23/11/2026 10:30\n---\n## Tareas\n\n+ [ ] Ana: enviar el acta\n"
            "- [ ] Luis: revisar el presupuesto\n"))

    # ------------------------------------------------------------------ utilidades
    def pagina(self, rutas=None, viewport=None, **ctx_kw):
        ctx = nuevo_contexto(self.browser, bypass_csp=True, viewport=viewport or {"width": 1400, "height": 880},
                             **ctx_kw)
        self.addCleanup(ctx.close)
        pg = ctx.new_page()
        for patron, fn in (rutas or {}).items():
            pg.route(patron, fn)
        if rutas:
            self.addCleanup(pg.unroute_all, behavior="ignoreErrors")
        errores, red = [], []
        pg.on("console", lambda m: errores.append(f"console.{m.type}: {m.text}") if m.type == "error" else None)
        pg.on("pageerror", lambda e: errores.append(f"pageerror: {e}"))
        pg.on("response", lambda r: red.append(f"{r.status} {r.url}") if r.status >= 400 else None)
        pg.goto(f"{self.base}/?t={self.token}", wait_until="networkidle")
        pg.wait_for_selector("#main h1", timeout=15000)
        pg.wait_for_function("() => window.__modulos", timeout=10000)
        pg.evaluate("() => window.__modulos")
        return pg, errores, red

    def abrir(self, rel, rutas=None, **kw):
        pg, errores, red = self.pagina(rutas, **kw)
        pg.evaluate("p => { location.hash = '#/a/' + encodeURIComponent(p); }", rel)
        pg.wait_for_selector("#aHead [data-act='mas']", timeout=15000)
        return pg, errores, red

    def limpio(self, errores, red):
        red = [r for r in red if not any(p in r for p in PERMITIDAS)]
        return [e for e in errores if not (not red and "Failed to load resource" in e)], red

    def json_route(self, datos):
        """Un manejador de page.route que contesta con `datos()` (una función: el test lo cambia sobre la marcha)."""
        return lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(datos()))

    def abrir_quien(self, estado, extra_rutas=None, **kw):
        rutas = {"**/api/hablantes?*": self.json_route(lambda: estado["hablantes"])}
        rutas.update(extra_rutas or {})
        pg, errores, red = self.abrir(self.voz, rutas, **kw)
        pg.wait_for_selector("#aVoz [data-act='qh-abrir']", timeout=15000)
        return pg, errores, red

    def ajustes(self, pg, sec):
        pg.click("#btnSettings")
        pg.wait_for_selector("#modal .dialog.aj", timeout=5000)
        pg.click(f".aj-nav [data-sec='{sec}']")

    # ------------------------------------------------------------------ Reuniones: workstream sin proyecto
    def test_workstream_sin_proyecto_dice_sin_proyecto(self):
        """Una reunión con workstream y sin proyecto salía «Legal» en la celda «Proyecto» (como si Legal fuera un
        proyecto), mientras «Agrupar por proyecto» y el filtro la ponían en «Sin proyecto»."""
        pg, errores, red = self.pagina()
        pg.evaluate("() => { location.hash = '#/r/'; }")
        fila = f".db-table tr[data-path=\"{self.legal}\"]"
        pg.wait_for_selector(fila, timeout=10000)
        self.assertEqual(pg.inner_text(fila + " td:nth-child(4)").strip(), "Sin proyecto › Legal")
        self.assertEqual(pg.inner_text(f".db-table tr[data-path=\"{self.alfa}\"] td:nth-child(4)").strip(),
                         "Alfa › General")
        pg.select_option("select[data-tbl='group']", "proy")
        grupo = pg.evaluate("""p => { let g = null; for (const tr of document.querySelectorAll('.db-table tbody tr')) {
            if (tr.classList.contains('grp')) g = tr.textContent.split('·')[0].trim();
            else if (tr.dataset.path === p) return g; } return null; }""", self.legal)
        self.assertEqual(grupo, "Sin proyecto")
        pg.select_option("select[data-tbl='proy']", "")
        pg.wait_for_selector(fila, timeout=5000)
        self.assertEqual(pg.locator(f".db-table tr[data-path=\"{self.alfa}\"]").count(), 0)
        self.assertEqual(self.limpio(errores, red), ([], []))

    # ------------------------------------------------------------------ Quién habla
    def test_aria_controls_solo_con_el_bloque(self):
        """aria-controls="qhBloque" apuntaba a un id que no existe con el bloque plegado."""
        estado = {"hablantes": hablantes()}
        pg, errores, red = self.abrir_quien(estado)
        boton = "#aVoz [data-act='qh-abrir']"
        self.assertIsNone(pg.get_attribute(boton, "aria-controls"))
        self.assertEqual(pg.get_attribute(boton, "aria-expanded"), "false")
        pg.click(boton)
        pg.wait_for_selector("#qhBloque .qh-fila", timeout=5000)
        self.assertEqual(pg.get_attribute(boton, "aria-controls"), "qhBloque")
        self.assertEqual(pg.locator("#" + pg.get_attribute(boton, "aria-controls")).count(), 1)
        self.assertEqual(self.limpio(errores, red), ([], []))

    def test_voz_provisional_dice_a_quien_se_parece(self):
        """En el bloque, una voz provisional salía sin nombre y sin la pista «Parece…» que sí da el globo."""
        estado = {"hablantes": hablantes()}
        pg, errores, red = self.abrir_quien(estado)
        pg.click("#aVoz [data-act='qh-abrir']")
        pg.wait_for_selector("#qhBloque .qh-fila", timeout=5000)
        fila = "#qhBloque .qh-fila[data-h='h1']"
        self.assertIn("Parece Ana", pg.inner_text(fila))
        self.assertEqual(pg.input_value(fila + " [data-qh-nombre]"), "")  # sigue sin nombre hasta confirmarlo
        self.assertIn("Ana", pg.get_attribute(fila + " [data-qh-nombre]", "placeholder"))
        self.assertNotIn("Parece", pg.inner_text("#qhBloque .qh-fila[data-h='h2']"))
        self.assertEqual(self.limpio(errores, red), ([], []))

    def test_consentimiento_en_singular(self):
        """El consentimiento se pide en cada guardado con «Recordar»: la casilla no puede hablar de «las personas»."""
        estado = {"hablantes": hablantes()}
        pg, errores, red = self.abrir_quien(estado)
        pg.click("#aVoz [data-act='qh-abrir']")
        pg.wait_for_selector("#qhBloque .qh-fila", timeout=5000)
        pg.check("#qhBloque .qh-fila[data-h='h2'] [data-qh-rec]")
        texto = pg.inner_text("#qhBloque .qh-consent")
        self.assertNotIn("las personas", texto)
        self.assertIn("de la persona", texto)
        self.assertEqual(self.limpio(errores, red), ([], []))

    def test_foco_tras_nombrar_la_ultima(self):
        """Tras guardar la última voz sin nombre, el foco iba a «Son la misma persona» (desactivado) y acababa en
        <body>: con el teclado había que volver a empezar desde arriba."""
        estado = {"hablantes": hablantes(provisional=False, nombres={"h2": "p2"})}

        def guardar(route):
            estado["hablantes"] = hablantes(provisional=False, nombres={"h2": "p2", "h3": "p3"},
                                            personas=[{"id": "p1", "nombre": "Ana"}, {"id": "p2", "nombre": "Luis"},
                                                      {"id": "p3", "nombre": "Eva"}])
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "id": "p3"}))
        pg, errores, red = self.abrir_quien(estado, {"**/api/voces/persona": guardar})
        pg.click("#aVoz [data-act='qh-abrir']")
        pg.wait_for_selector("#qhBloque .qh-fila[data-h='h3']", timeout=5000)
        pg.fill("#qhBloque .qh-fila[data-h='h3'] [data-qh-nombre]", "Eva")
        pg.click("#qhBloque .qh-fila[data-h='h3'] [data-qh-guardar]")
        pg.wait_for_function("() => document.querySelector(\"#qhBloque .qh-fila[data-h='h3'] .spk\")"
                             "?.textContent.includes('Eva')", timeout=5000)
        pg.wait_for_function("() => document.activeElement && document.activeElement !== document.body", timeout=3000)
        foco = pg.evaluate("() => ({ tag: document.activeElement.tagName, off: document.activeElement.disabled,"
                           " act: document.activeElement.dataset.act || '' })")
        self.assertFalse(foco["off"], foco)
        self.assertEqual(foco["act"], "qh-abrir", foco)  # «Plegar»: lo siguiente que se puede hacer
        self.assertEqual(self.limpio(errores, red), ([], []))

    def test_volver_a_identificar_con_el_bloque_abierto_avisa(self):
        """Al volver a identificar las voces con el bloque abierto, lo escrito se perdía sin aviso."""
        estado = {"hablantes": hablantes()}
        pg, errores, red = self.abrir_quien(estado)
        pg.click("#aVoz [data-act='qh-abrir']")
        pg.wait_for_selector("#qhBloque .qh-fila", timeout=5000)
        pg.fill("#qhBloque .qh-fila[data-h='h2'] [data-qh-nombre]", "Marta")
        pg.click("#aHead")  # el foco fuera del bloque: así un repintado no se lo salta por estar escribiendo
        # se vuelven a identificar (otro `creado`): las filas pueden ser ya otras voces
        estado["hablantes"] = hablantes(creado="2026-12-02T09:00:00")
        pg.evaluate("""async () => { S.spk = null; const a = S.audios.get(S.route.path);
            await loadSpeakers(a); }""")
        pg.wait_for_selector("#qhBloque[data-creado='2026-12-02T09:00:00']", timeout=5000)
        self.assertEqual(pg.input_value("#qhBloque .qh-fila[data-h='h2'] [data-qh-nombre]"), "")
        aviso = pg.inner_text("#qhBloque")
        self.assertIn("se han vuelto a identificar", aviso)
        self.assertIn("Marta", aviso)
        self.assertEqual(self.limpio(errores, red), ([], []))

    def test_volver_a_identificar_sin_escribir_no_avisa(self):
        estado = {"hablantes": hablantes()}
        pg, errores, red = self.abrir_quien(estado)
        pg.click("#aVoz [data-act='qh-abrir']")
        pg.wait_for_selector("#qhBloque .qh-fila", timeout=5000)
        estado["hablantes"] = hablantes(creado="2026-12-02T09:00:00")
        pg.evaluate("""async () => { S.spk = null; await loadSpeakers(S.audios.get(S.route.path)); }""")
        pg.wait_for_selector("#qhBloque[data-creado='2026-12-02T09:00:00']", timeout=5000)
        self.assertNotIn("se han vuelto a identificar", pg.inner_text("#qhBloque"))
        self.assertEqual(self.limpio(errores, red), ([], []))

    def test_rechazo_por_otra_identificacion_no_habla_de_la_etiqueta(self):
        """El rechazo del servidor sale igual en el bloque «Quién habla» que en el globo: no puede decir «la
        etiqueta»."""
        import voices
        rel = self.reunion("Voces", "2026-11-19 10-00-00 Rechazo", segundos=30.0)
        base = os.path.join(self.root, rel[:-len(".wav")])
        voices.write_sidecar(base + voices.SIDECAR_EXT, {
            "version": 1, "creado": "2026-12-02T09:00:00", "tramos": [{"inicio": 0, "fin": 30, "h": "h1"}],
            "hablantes": {"h1": {"segundos": 30.0, "persona": None}}})
        req = urllib.request.Request(self.base + "/api/voces/persona", data=json.dumps({
            "path": rel, "h": "h1", "nombre": "Ana", "creado": "2026-12-01T10:00:00"}).encode(),
            headers={"X-Chuleta-Token": self.token, "X-Audios": "1", "Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=10)
        msg = json.loads(e.exception.read().decode("utf-8")).get("error", "")
        self.assertIn("se han vuelto a identificar", msg)
        self.assertNotIn("etiqueta", msg)
