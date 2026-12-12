# -*- coding: utf-8 -*-
"""Detalles de la interfaz de Reuniones, Quién habla, Ajustes y el logo, en un navegador real (Playwright + Chromium).

Cada test dice qué se ve mal sin el arreglo. El servidor es el de verdad; lo que depende del motor de voces (que en un
PC de pruebas puede no estar) se simula con page.route con el contrato de /api/hablantes y /api/voces.

Se salta sin Playwright (la CI lo instala en `ui-smoke.yml`)."""
import base64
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
        cls.voz_dual = cls.reunion("Voces", "2026-11-18 10-00-00 Con resumen", segundos=600.0,
                                   resumen="---\nmodelo: m\ngenerado: 2026-11-18 11:00\n---\n"
                                           "## Resumen\n\nTodo bien.\n")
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

    # ------------------------------------------------------------------ Ajustes
    def test_instrucciones_extra_hasta_500(self):
        """«Instrucciones extra para el resumen» se recortaba a 500 caracteres en el servidor sin decir nada: lo que
        pasaba de ahí se perdía."""
        pg, errores, red = self.pagina()
        self.ajustes(pg, "resumen")
        pg.wait_for_selector("#sExtra", timeout=5000)
        self.assertEqual(pg.get_attribute("#sExtra", "maxlength"), "500")
        self.assertIn("500 caracteres", pg.inner_text("label[for='sExtra']"))
        pg.click("#sExtra")
        pg.keyboard.insert_text("x" * 600)
        self.assertEqual(len(pg.input_value("#sExtra")), 500)
        self.assertEqual(self.limpio(errores, red), ([], []))

    def voces_estado(self, **st):
        base = {"enabled": True, "available": True, "models": {"ready": True}, "personas": []}
        base.update(st)
        return {"**/api/voces": self.json_route(lambda: base)}

    def test_voces_sin_libreria_detalle_aparte(self):
        """Sin la librería de voces, la excepción iba pegada detrás de la frase: ahora va aparte y plegada."""
        pg, errores, red = self.pagina(self.voces_estado(available=False, why="ImportError: DLL load failed",
                                                         models={}))
        self.ajustes(pg, "voces")
        pg.wait_for_selector("#vzModels .vz-why", timeout=5000)
        frase = pg.inner_text("#vzModels > span")
        # en un Mac la interfaz dice «la instalación» donde en Windows dice INSTALAR.bat (txtPlat de app.js)
        fin = "la instalación." if sys.platform == "darwin" else "INSTALAR.bat."
        self.assertTrue(frase.rstrip().endswith(fin), frase)
        self.assertNotIn("DLL", frase)
        self.assertFalse(pg.is_visible("#vzModels .vz-why code"))  # plegado
        pg.click("#vzModels .vz-why summary")
        self.assertIn("ImportError: DLL load failed", pg.inner_text("#vzModels .vz-why code"))
        self.assertEqual(self.limpio(errores, red), ([], []))

    def test_lo_que_el_llavero_no_deja_guardar_se_ve(self):
        """macOS con el Llavero sin contestar: lo que no se ha podido guardar se ve arriba de Ajustes (las claves) y
        encima de la lista de Ajustes › Voces (las personas), con el texto del servidor."""
        def config(route):
            r = route.fetch()
            c = r.json()
            c["secretos_sin_guardar"] = "No se ha podido guardar la API key <prueba>"
            route.fulfill(response=r, json=c)
        rutas = {"**/api/config": config}
        rutas.update(self.voces_estado(sin_guardar="No se han podido guardar los últimos cambios de Voces <prueba>"))
        pg, errores, red = self.pagina(rutas)
        self.ajustes(pg, "voces")
        pg.wait_for_selector("#modal [data-sin-guardar]", timeout=5000)
        self.assertIn("No se ha podido guardar la API key <prueba>", pg.inner_text("#modal [data-sin-guardar]"))
        pg.wait_for_selector("#vzPeople [data-vz-sin-guardar]", timeout=5000)
        self.assertIn("No se han podido guardar los últimos cambios de Voces <prueba>",
                      pg.inner_text("#vzPeople [data-vz-sin-guardar]"))
        self.assertEqual(self.limpio(errores, red), ([], []))

    def test_voces_huellas_por_rehacer(self):
        """Ajustes › Voces no decía nada de las huellas por rehacer (de un modelo de voz anterior), aunque el servidor
        da `por_rehacer` por persona; ni de las personas sin huella, que no se reconocen solas."""
        p = {"es_usuario": False, "ultima": None, "mezcla": False, "proyecto": None}
        personas = [dict(p, id="p1", nombre="Ana", huellas=0, por_rehacer=2),
                    dict(p, id="p2", nombre="Luis", huellas=0, por_rehacer=0),
                    dict(p, id="p3", nombre="Eva", huellas=2, por_rehacer=0)]
        pg, errores, red = self.pagina(self.voces_estado(personas=personas))
        self.ajustes(pg, "voces")
        pg.wait_for_selector("#vzPeople .vz-table", timeout=5000)
        fila = "#vzPeople tr:has([data-vzname='{}'])"
        self.assertIn("2 por rehacer", pg.inner_text(fila.format("p1")))
        self.assertIn("sin huella", pg.inner_text(fila.format("p2")))
        self.assertNotIn("sin huella", pg.inner_text(fila.format("p1")))
        self.assertNotIn("rehacer", pg.inner_text(fila.format("p3")))
        self.assertNotIn("huella", pg.inner_text(fila.format("p3")))
        ayuda = pg.inner_text("#vzPeople .vz-huellas-ayuda")
        self.assertIn("modelo de voz anterior", ayuda)
        self.assertIn("pulsa «Recordar» en una reunión suya", ayuda)
        self.assertEqual(self.limpio(errores, red), ([], []))

    # ------------------------------------------------------------------ resumen
    def test_resumen_fecha_en_otro_formato_y_tarea_con_mas(self):
        """Si `generado` no casaba con AAAA-MM-DD HH:MM, «Resumen hecho con IA…» omitía la fecha sin decir nada; y una
        tarea «+ [ ]» (que el servidor cuenta como tarea) salía sin casilla."""
        pg, errores, red = self.abrir(self.resumen_raro)
        pg.click("#aTabs [data-tab='sum'], [data-tab='sum']")
        pg.wait_for_selector("#aSum .sum-autor", timeout=10000)
        self.assertIn("23/11/2026 10:30", pg.inner_text("#aSum .sum-autor"))
        pg.wait_for_selector("#aSum .sumview li.todo button.todo-box", timeout=5000)
        li = "#aSum .sumview li.todo:has-text('enviar el acta')"
        self.assertEqual(pg.inner_text(li + " button"), "☐")
        ruta = os.path.join(self.root, self.resumen_raro[:-len(".wav")] + ".resumen.md")
        with pg.expect_response(lambda r: "/api/pendientes/hecha" in r.url and r.status == 200):
            pg.click(li + " button")
        pg.wait_for_selector(li + ".done", timeout=5000)
        with open(ruta, encoding="utf-8") as f:
            texto = f.read()
        self.assertIn("+ [x] Ana: enviar el acta", texto)
        self.assertIn("- [ ] Luis: revisar el presupuesto", texto)
        self.assertEqual(self.limpio(errores, red), ([], []))

    def test_resumen_fecha_sin_hora(self):
        pg, errores, red = self.pagina()
        txt = pg.evaluate("() => [resumenAutor({ modelo: 'm', generado: '2026-11-23' }),"
                          " resumenAutor({ modelo: 'm', generado: '2026-11-23 10:30' }),"
                          " resumenAutor({ modelo: 'm' })]")
        self.assertIn("el 23 nov 2026", txt[0])
        self.assertNotIn("a las", txt[0])
        self.assertIn("el 23 nov 2026 a las 10:30", txt[1])
        self.assertTrue(txt[2].endswith("por m"), txt[2])

    # ------------------------------------------------------------------ audio que no va a la papelera
    def test_audio_sin_papelera_dice_que_se_vuelve_a_mirar(self):
        """«sin_papelera» y «grande» no decían que se vuelve a mirar al cambiar qué hacer con el audio."""
        pg, errores, red = self.pagina()
        for no in ("sin_papelera", "grande"):
            html = pg.evaluate("no => conservarLineaHtml({ path: 'x.wav', audio_pol: 'borrar', audio_no: no })",
                               no)
            self.assertIn("se vuelve a mirar", html, no)
            self.assertIn("Cambiar", html, no)
        self.assertEqual(self.limpio(errores, red), ([], []))

    # ------------------------------------------------------------------ logo
    def logo_colores(self, pg, sel=".brand .logo"):
        """Cuántos píxeles del logo tienen el ocre del pico en claro (#9C5A08) y en oscuro (#E8A94A): una captura del
        logo, leída en un <canvas>."""
        png = base64.b64encode(pg.locator(sel).screenshot()).decode()
        return pg.evaluate("""async b64 => {
            const im = new Image(); im.src = 'data:image/png;base64,' + b64; await im.decode();
            const c = document.createElement('canvas'); c.width = im.width; c.height = im.height;
            const x = c.getContext('2d'); x.drawImage(im, 0, 0);
            const d = x.getImageData(0, 0, c.width, c.height).data;
            const cerca = (i, r, g, b) => Math.abs(d[i] - r) + Math.abs(d[i + 1] - g) + Math.abs(d[i + 2] - b) < 30;
            let claro = 0, oscuro = 0;
            for (let i = 0; i < d.length; i += 4) {
              if (cerca(i, 0x9C, 0x5A, 0x08)) claro++;
              if (cerca(i, 0xE8, 0xA9, 0x4A)) oscuro++;
            }
            return { claro, oscuro }; }""", png)

    def test_logo_sigue_el_tema_de_la_app(self):
        """El logo llevaba su propio @media (prefers-color-scheme) y seguía a Windows, no al tema elegido en Ajustes ›
        Aspecto: con «Claro» sobre Windows oscuro salía claro sobre blanco (y al revés)."""
        for sistema, tema, espera in (("dark", "claro", "claro"), ("light", "oscuro", "oscuro"),
                                      ("dark", "windows", "oscuro"), ("light", "windows", "claro")):
            with self.subTest(sistema=sistema, tema=tema):
                pg, errores, red = self.pagina(color_scheme=sistema, device_scale_factor=3)
                pg.evaluate("t => { document.documentElement.dataset.tema = t; }", tema)
                pg.wait_for_timeout(100)
                c = self.logo_colores(pg)
                otro = "oscuro" if espera == "claro" else "claro"
                self.assertGreater(c[espera], 0, c)
                self.assertEqual(c[otro], 0, c)
                self.assertEqual(self.limpio(errores, red), ([], []))

    # ------------------------------------------------------------------ Quién habla a 1366 px
    def medir_bloque(self, pg):
        return pg.evaluate("""() => [...document.querySelectorAll('#qhBloque .qh-principal .qh-fila')].map(f => {
            const r = f.getBoundingClientRect(), n = f.querySelector('[data-qh-nombre]').getBoundingClientRect();
            const fuera = [...f.children].filter(c => c.getBoundingClientRect().right > r.right + 0.5).length;
            const g = f.querySelector('[data-qh-guardar]').getBoundingClientRect();
            const rec = f.querySelector('.qh-rec').getBoundingClientRect();
            return { ancho: Math.round(r.width), nombre: Math.round(n.width), fuera,
                     desborda: f.scrollWidth > f.clientWidth + 1,
                     juntos: Math.abs(g.top - n.top) < 8 && Math.abs(rec.top - n.top) < 8 }; })""")

    def test_bloque_a_1366_apila_por_ancho_de_columna(self):
        """A 1366 px, con el resumen al lado, el bloque va en media página: cada fila iba justa (la casilla del nombre,
        en su mínimo). Se apila por el ancho de su columna, no por el de la ventana."""
        estado = {"hablantes": hablantes()}
        rutas = {"**/api/hablantes?*": self.json_route(lambda: estado["hablantes"])}
        for ancho in (1366, 1920, 900):
            with self.subTest(ancho=ancho):
                pg, errores, red = self.abrir(self.voz_dual, rutas, viewport={"width": ancho, "height": 800})
                dual = pg.evaluate("document.querySelector('#main .reunion-page').classList.contains('dual')")
                self.assertEqual(dual, ancho >= 1360)
                if not dual:  # en una columna, «Quién habla» va con la transcripción
                    pg.click("[data-tab='tx']")
                pg.wait_for_selector("#aVoz [data-act='qh-abrir']", timeout=15000)
                pg.click("#aVoz [data-act='qh-abrir']")
                pg.wait_for_selector("#qhBloque .qh-fila", timeout=5000)
                filas = self.medir_bloque(pg)
                for f in filas:
                    self.assertEqual((f["fuera"], f["desborda"], f["juntos"]), (0, False, True), f)
                    self.assertGreaterEqual(f["nombre"], 180, f)
                self.assertEqual(self.limpio(errores, red), ([], []))

    # ------------------------------------------------------------------ franja de grabación cortada
    def test_franja_no_tapa_la_cabecera_de_hoy(self):
        """La franja roja de una grabación cortada (fija bajo la barra de arriba) tapaba parte de la cabecera de Hoy."""
        for ancho, alto in ((1280, 720), (900, 600)):
            with self.subTest(ancho=ancho):
                pg, errores, red = self.pagina(viewport={"width": ancho, "height": alto})
                pg.evaluate("() => { location.hash = '#/'; }")
                pg.wait_for_selector("#main .page.hoy h1", timeout=10000)
                antes = pg.evaluate("() => document.querySelector('#main h1').getBoundingClientRect().top")
                texto = ("<span><b>Grabación interrumpida a las 10:32</b> («2026-11-20 10-00-00 Comité de dirección»): "
                         "el micrófono se desconectó. <b>No se siguió grabando</b>.</span><span class='sp'></span>"
                         "<button class='btn sm' type='button'>Ver la reunión</button>")
                pg.evaluate("t => franja('corte-prueba', t)", texto)
                pg.wait_for_function("() => parseFloat(getComputedStyle(document.documentElement)"
                                     ".getPropertyValue('--franjas-h')) > 0", timeout=3000)
                pos = pg.evaluate("""() => ({ franja: document.querySelector('#franjas').getBoundingClientRect().bottom,
                    h1: document.querySelector('#main h1').getBoundingClientRect().top })""")
                self.assertGreaterEqual(pos["h1"], pos["franja"] + 4, pos)
                pg.evaluate("() => franja('corte-prueba', '')")
                pg.wait_for_function("t => Math.abs(document.querySelector('#main h1').getBoundingClientRect().top - t)"
                                     " < 1", arg=antes, timeout=3000)
                self.assertEqual(self.limpio(errores, red), ([], []))

    # ------------------------------------------------------------------ reproductor de dos pistas
    def test_eco_de_una_grabacion_en_curso_sin_recargar(self):
        """El reproductor se enteraba del eco=1 de una grabación en curso al volver a cargarla, no al momento."""
        import pistas
        d = os.path.join(self.root, "Pistas")
        os.makedirs(d, exist_ok=True)
        rel = "Pistas/2026-11-17 10-00-00 En curso.wav"
        ruta = os.path.join(self.root, rel)
        with open(ruta, "wb") as f:  # abierta, como la deja la grabadora mientras graba, y con eco=?
            f.write(pistas.cabecera() + b"\0" * 48000 * 4)
        pg, errores, red = self.pagina()
        pg.evaluate("() => refreshTree(true)")
        pg.wait_for_function("p => S.audios.has(p)", arg=rel, timeout=10000)
        pg.evaluate("p => { S.audios.get(p).recording = true; Pistas.vigia.ms = 200; return Pistas.cargar(p); }", rel)

        def eco():
            return pg.evaluate("() => Pistas.estado().then(e => [e.doble, e.eco])")
        self.assertEqual(eco(), [True, None])
        with open(ruta, "r+b") as f:  # la grabadora ve el eco
            f.seek(pistas.eco_off())
            f.write(b"1")
        fin = time.time() + 5
        while eco() != [True, True] and time.time() < fin:
            pg.wait_for_timeout(100)
        self.assertEqual(eco(), [True, True])
        pg.evaluate("() => { Pistas.vigia.ms = 15000; }")
        self.assertEqual(self.limpio(errores, red), ([], []))

    def test_tabla_no_recorre_todas_las_listas_por_fila(self):
        """El proyecto de cada fila de Reuniones buscaba su lista recorriendo todas las listas, varias veces por fila:
        con 2.000 reuniones y 200 listas, ~0,9 s por repintado (y el filtro repinta con cada tecla). Se cuenta cuántas
        veces se lee el nombre de una lista en un repintado: del orden de las listas, no de reuniones × listas."""
        pg, errores, red = self.pagina()
        pg.evaluate("() => { location.hash = '#/r/'; }")
        pg.wait_for_selector(".db-table tr[data-path]", timeout=10000)
        r = pg.evaluate("""([n, nv, p]) => {
            const base = S.audios.get(p);
            for (let i = 0; i < n; i++) {
              const q = `Sint/2026-10-${String(1 + i % 28).padStart(2, '0')} 10-00-00 R${i}.wav`;
              S.audios.set(q, { ...base, path: q, name: q.split('/').pop(), folder: 'Sint',
                props: { workstream: 'WS' + (i % 60), proyecto: i % 3 ? 'P' + (i % 20) : '' } });
            }
            let lecturas = 0;
            S.vocab = Array.from({ length: nv }, (_, k) => ({ id: 'v' + k, project: 'P' + (k % 20),
              get name() { lecturas++; return 'WS' + (k % 60); } }));
            const t0 = performance.now();
            viewTable();
            return { lecturas, ms: performance.now() - t0,
                     filas: document.querySelectorAll('.db-table tr[data-path]').length };
          }""", [2000, 200, self.legal])
        self.assertGreaterEqual(r["filas"], 2000, r)
        self.assertLessEqual(r["lecturas"], 3 * 200, r)
        self.assertEqual(self.limpio(errores, red), ([], []))
