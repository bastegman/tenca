# -*- coding: utf-8 -*-
"""Hoy (rediseño B7) en un navegador real (Playwright + Chromium), con la app de verdad.

- Biblioteca vacía: «Graba tu primera reunión» con las tres formas de grabar y la de subir un audio; sin Outlook, la
  agenda dice por qué en una línea y la pantalla funciona igual.
- Biblioteca llena y una agenda de Outlook falsa (CHULETA_PRUEBAS_OUTLOOK=tests/fake_outlook/agenda.json: el hilo y la
  caché de la agenda de verdad, leyendo citas de un fichero): la reunión de ahora sale de la agenda, con el proyecto de
  la última vez que se grabó y «La última vez (…): 3 tareas abiertas»; «Para revisar» con su botón por fila; «Esta
  semana»; la agenda de un mes por día, sin canceladas, de todo el día ni lo de más de 31 días; y «Grabar» manda a
  /api/rec/start el plan que se ve, con el idioma cambiado en el chip.
Capturas a 1500×920 y 900×600 en NOTAS_ARTEFACTOS (ui-smoke.yml las sube). Se salta sin Playwright.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from datetime import datetime, timedelta

from support import REPO, nuevo_contexto

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - sin Playwright el test se salta
    sync_playwright = None

AGENDA = os.path.join(REPO, "tests", "fake_outlook", "agenda.json")
SIN_DISPOSITIVOS = ("/api/rec/devices",)  # sin soundcard (como en test_ui_smoke): la tarjeta de grabar lo pide


def puerto_libre():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def wav(path, minutos):
    """Un WAV pequeño que dice durar `minutos` (byte_rate de 10: la duración sale de la cabecera, como en la app)."""
    data = int(minutos * 60 * 10)
    with open(path, "wb") as f:
        f.write(b"RIFF" + (36 + data).to_bytes(4, "little") + b"WAVEfmt " + (16).to_bytes(4, "little")
                + (1).to_bytes(2, "little") + (1).to_bytes(2, "little") + (16000).to_bytes(4, "little")
                + (10).to_bytes(4, "little") + (2).to_bytes(2, "little") + (16).to_bytes(2, "little")
                + b"data" + data.to_bytes(4, "little") + b"\0" * data)


def reunion(root, carpeta, cuando, nombre, minutos, md=None, txt=False, resumen=None, hablantes=None):
    d = os.path.join(root, carpeta) if carpeta else root
    os.makedirs(d, exist_ok=True)
    base = os.path.join(d, f"{cuando:%Y-%m-%d %H-%M-%S} - {nombre}")
    wav(base + ".wav", minutos)
    if md:
        with open(base + ".md", "w", encoding="utf-8") as f:
            f.write("---\n" + "".join(f"{k}: {v}\n" for k, v in md.items()) + "---\n")
    if txt:
        with open(base + ".txt", "w", encoding="utf-8") as f:
            f.write("Hola.\n")
    if resumen:
        with open(base + ".resumen.md", "w", encoding="utf-8") as f:
            f.write(resumen)
    if hablantes:
        with open(base + ".hablantes.json", "w", encoding="utf-8") as f:
            json.dump(hablantes, f)
    return base


class Servidor:
    """La app de verdad en un puerto libre, con su raíz y su carpeta de datos (y ajustes de partida)."""

    def __init__(self, preparar, ajustes=None, env=None):
        self.tmp = tempfile.mkdtemp(prefix="tenca-hoy-")
        self.root = os.path.join(self.tmp, "Tenca")
        shutil.copytree(os.path.join(REPO, "_app"), os.path.join(self.root, "_app"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        preparar(self.root)
        self.datos = os.path.join(self.tmp, "datos")
        os.makedirs(self.datos)
        if ajustes:
            with open(os.path.join(self.datos, "settings.json"), "w", encoding="utf-8") as f:
                json.dump(ajustes, f)
        self.port = puerto_libre()
        self.log = open(os.path.join(self.tmp, "salida.log"), "w", encoding="utf-8")
        e = dict(os.environ, PYTHONIOENCODING="utf-8", **(env or {}))
        self.proc = subprocess.Popen([sys.executable, os.path.join(self.root, "_app", "server.py"), "--port",
                                      str(self.port), "--data", self.datos, "--no-browser"],
                                     cwd=self.root, stdout=self.log, stderr=subprocess.STDOUT, env=e)
        self.base = f"http://127.0.0.1:{self.port}"
        token_file, fin, self.token = os.path.join(self.datos, "sesion.token"), time.time() + 60, None
        while time.time() < fin and self.proc.poll() is None:
            if os.path.isfile(token_file):
                with open(token_file, encoding="utf-8") as f:
                    self.token = f.read().strip()
                try:
                    req = urllib.request.Request(self.base + "/api/ping", headers={"X-Chuleta-Token": self.token})
                    if json.load(urllib.request.urlopen(req, timeout=2)).get("app") == "audios":
                        return
                except Exception:
                    pass
            time.sleep(0.3)
        self.cerrar()
        raise unittest.SkipTest("el servidor de prueba no arrancó")

    def api(self, path):
        req = urllib.request.Request(self.base + path, headers={"X-Chuleta-Token": self.token})
        return json.load(urllib.request.urlopen(req, timeout=10))

    def cerrar(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.log.close()
        shutil.rmtree(self.tmp, ignore_errors=True)


@unittest.skipUnless(sync_playwright, "playwright no instalado")
class Base(unittest.TestCase):
    AJUSTES, ENV = None, None

    @classmethod
    def preparar(cls, root):
        pass

    @classmethod
    def setUpClass(cls):
        cls.srv = Servidor(cls.preparar, cls.AJUSTES, cls.ENV)
        cls.art = os.environ.get("NOTAS_ARTEFACTOS")
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        for cerrar in (lambda: cls.browser.close(), lambda: cls.pw.stop(), lambda: cls.srv.cerrar()):
            try:
                cerrar()
            except Exception:
                pass

    def pagina(self, ancho=1500, alto=920, elegido=True):
        ctx = nuevo_contexto(self.browser, bypass_csp=True, viewport={"width": ancho, "height": alto})
        if elegido:  # ya se eligió dónde procesar: sin la tarjeta de bienvenida encima
            ctx.add_init_script("localStorage.setItem('procElegido', '1'); localStorage.setItem('avisoProbar', '1')")
        self.addCleanup(ctx.close)
        pg = ctx.new_page()
        self.errores, self.red = [], []
        pg.on("console", lambda m: self.errores.append(m.text) if m.type == "error" else None)
        pg.on("pageerror", lambda e: self.errores.append(f"pageerror: {e}"))
        pg.on("response", lambda r: self.red.append(f"{r.status} {r.url}") if r.status >= 400 else None)
        pg.goto(f"{self.srv.base}/?t={self.srv.token}", wait_until="networkidle")
        pg.wait_for_selector("#main h1:has-text('Hoy')", timeout=15000)
        return pg

    def captura(self, pg, nombre):
        if self.art:
            os.makedirs(self.art, exist_ok=True)
            pg.screenshot(path=os.path.join(self.art, f"hoy_{nombre}.png"), full_page=True)

    def sin_errores(self, permitidas=()):
        red = [r for r in self.red if not any(p in r for p in SIN_DISPOSITIVOS + tuple(permitidas))]
        err = [e for e in self.errores if not (not red and "Failed to load resource" in e)]
        self.assertEqual((err, red), ([], []))


class HoyVacioTests(Base):
    """Instalación nueva: sin reuniones y con el calendario apagado (como viene)."""

    def test_estado_vacio_y_sin_outlook(self):
        for ancho, alto, elegido in ((1500, 920, False), (900, 600, True)):
            pg = self.pagina(ancho, alto, elegido)
            pg.wait_for_selector(".hoy-vacio h2:has-text('Graba tu primera reunión')", timeout=5000)
            vacio = pg.inner_text(".hoy-vacio")
            for t in ("Grabar", "Ctrl", "Alt", "R", "desde cualquier programa", "Teams", "arrastra aquí un audio"):
                self.assertIn(t, vacio)
            # la agenda dice por qué no hay agenda, en una línea (apagado, o no es Windows, o sin Outlook clásico)
            pg.wait_for_selector("#hoyAgenda .ag-estado", timeout=10000)
            linea = pg.inner_text("#hoyAgenda .ag-estado")
            self.assertTrue(any(t in linea for t in ("Activa el calendario de Outlook", "solo se lee en Windows",
                                                     "no tiene el Outlook clásico", "Outlook nuevo")), linea)
            # sin reunión ahora ni reuniones grabadas (y /api/hoy ya ha contestado: la agenda se ha pintado), la tarjeta
            # de ahora no sale: lo dice «Graba tu primera reunión»
            self.assertEqual(pg.inner_text("#hoyAhora").strip(), "")
            self.assertEqual(pg.locator(".hoy-revisar, .hoy-semana").count(), 0)
            self.captura(pg, f"vacia_{ancho}x{alto}")
            # «Grabar» del estado vacío abre la tarjeta de grabar (sin reunión, para ponerle nombre)
            pg.click(".hoy-vacio [data-act='hoy-tarjeta']")
            pg.wait_for_selector("#modal:not(.hidden) .dialog.gr", timeout=5000)
            pg.keyboard.press("Escape")
            self.sin_errores()


class HoyLlenoTests(Base):
    """Una semana de reuniones y la agenda de Outlook (falsa) de un mes, con una reunión en curso."""
    AJUSTES = {"outlook_on": True}
    ENV = {"CHULETA_PRUEBAS_OUTLOOK": AGENDA}

    @classmethod
    def preparar(cls, root):
        for proy, ws in (("Alfa", "General"), ("Alfa", "Infraestructura"), ("Beta", "General")):
            os.makedirs(os.path.join(root, proy, "Vocabulario"), exist_ok=True)
            with open(os.path.join(root, proy, "Vocabulario", ws + ".txt"), "w", encoding="utf-8") as f:
                f.write(f"{proy} {ws}, término\n")
        now = datetime.now().replace(second=0, microsecond=0)
        alfa = {"proyecto": "Alfa", "workstream": "General"}
        cls.ultima = now - timedelta(days=7)
        reunion(root, "Alfa", cls.ultima, "Comité de seguimiento", 52, dict(alfa, titulo="Comité de seguimiento",
                participantes="Ana, Luis, Carmen"), txt=True,
                resumen="## Resumen\nTodo bien.\n## Próximos pasos\n- [ ] Ana: presupuesto\n- [ ] Luis: informe\n"
                        "- [x] Carmen: sala\n- [ ] Yo: acta\n")
        reunion(root, "Beta", now - timedelta(days=1, hours=1), "Revisión de presupuesto", 40,
                {"proyecto": "Beta", "workstream": "General", "titulo": "Revisión de presupuesto"}, txt=True,
                resumen="## Resumen\nOk.\n", hablantes={"tramos": [[0, 5, "A"]], "tu": "C",
                                                        "hablantes": {"A": {}, "B": {}, "C": {}}})
        reunion(root, "Beta", now - timedelta(days=2), "Entrevista equipo", 2,
                {"proyecto": "Beta", "workstream": "General", "titulo": "Entrevista equipo"})
        reunion(root, "", now - timedelta(hours=2), "", 12, txt=True)  # sin proyecto ni nombre
        # ahora (no hace 30 min): así es de esta semana también si la prueba corre el lunes a las 00:10
        reunion(root, "Alfa", now, "Migración de servidores", 38,
                {"proyecto": "Alfa", "workstream": "Infraestructura", "titulo": "Migración de servidores"},
                txt=True, resumen="## Resumen\nHecho.\n")

    def esperar_agenda(self, pg):
        pg.wait_for_selector("#hoyAgenda .ag-cita", timeout=30000)
        pg.wait_for_selector("#hoyAhora .ha-titulo:has-text('Comité de seguimiento')", timeout=30000)

    def test_hoy_con_agenda_y_reuniones(self):
        pg = self.pagina()
        self.esperar_agenda(pg)
        # la reunión de ahora: de la agenda, con el proyecto de la última vez y sus tareas abiertas
        ahora = pg.inner_text("#hoyAhora")
        self.assertRegex(ahora, r"(?i)ahora · \d\d:\d\d–\d\d:\d\d")
        self.assertIn("La última vez (", ahora)
        self.assertIn("3 tareas abiertas", ahora)
        self.assertIn("ver resumen", ahora)
        self.assertIn("como la última «Comité de seguimiento»", ahora)
        proy = pg.eval_on_selector("[data-hoy='vocab']", "s => s.options[s.selectedIndex].text")
        self.assertEqual(proy, "Alfa › General")  # el chip cerrado dice el proyecto y el workstream
        # para revisar: cada una con su botón
        filas = pg.locator(".hoy-revisar .hr-fila")
        textos = [filas.nth(i).inner_text() for i in range(filas.count())]
        botones = {t.split("\n")[1]: t.split("\n")[-1] for t in textos}
        self.assertEqual(sorted(botones.values()), ["Elegir proyecto", "Ponles nombre", "Transcribir"], textos)
        self.assertTrue(any("2 voces sin nombre" in t for t in textos), textos)
        # esta semana: lo que no pide nada (la de hoy con resumen; la de hace 7 días ya no es de esta semana)
        semana = pg.inner_text(".hoy-semana")
        self.assertIn("Migración de servidores", semana)
        self.assertIn("Resumen", semana)
        self.assertNotIn("Comité de seguimiento", semana)
        # la agenda: por día, la de ahora marcada, sin canceladas, de todo el día ni lo de más de un mes
        ag = pg.inner_text("#hoyAgenda")
        for t in ("AHORA", "MAÑANA", "Daily de Infraestructura", "Kick-off Proyecto Beta", "Sala 3 · Torre Picasso"):
            self.assertIn(t, ag.upper() if t.isupper() else ag)
        for t in ("Cancelada", "Vacaciones", "40 días"):
            self.assertNotIn(t, ag)
        self.assertIn("Ver el resto del mes", ag)
        self.assertNotIn("Cierre trimestral", ag)
        self.captura(pg, "llena_1500x920")
        pg.click("[data-act='hoy-agenda-todo']")
        pg.wait_for_selector("#hoyAgenda :text('Cierre trimestral')", timeout=5000)
        # cambiar el idioma en el chip pide el plan otra vez; «Grabar» manda ese plan a /api/rec/start
        enviado = []

        def start(route):
            enviado.append(json.loads(route.request.post_data))
            route.fulfill(status=400, content_type="application/json",
                          body=json.dumps({"error": "Prueba: no se graba"}))
        pg.route("**/api/rec/start", start)
        with pg.expect_response(lambda r: "/api/grabar/plan" in r.url):
            pg.select_option("[data-hoy='idioma']", "pt")
        pg.wait_for_function("document.querySelector('[data-hoy=idioma]').value === 'pt'", timeout=5000)
        pg.click("[data-act='hoy-grabar']")
        pg.wait_for_function("document.querySelector('#toasts').textContent.includes('Prueba: no se graba')",
                             timeout=5000)
        self.assertEqual(len(enviado), 1)
        cuerpo = enviado[0]
        self.assertEqual((cuerpo["name"], cuerpo["language"], cuerpo["plan"]), ("Comité de seguimiento", "pt", True))
        self.assertTrue(cuerpo["vocab"])
        self.assertIn("Comité de seguimiento", cuerpo["resumen"])
        self.sin_errores(permitidas=("/api/rec/start",))  # el 400 de la prueba (no se graba de verdad)

    def test_estrecha_y_acciones(self):
        pg = self.pagina(900, 600)
        self.esperar_agenda(pg)
        self.captura(pg, "llena_900x600")
        # una sola columna: la reunión de ahora, lo que pide algo de ti, la agenda y esta semana
        y = [pg.eval_on_selector(s, "e => e.getBoundingClientRect().top") for s in
             ("#hoyAhora", ".hoy-revisar", "#hoyAgenda", ".hoy-semana")]
        self.assertEqual(y, sorted(y))
        # «Elegir proyecto»: un diálogo con los proyectos; «Ponles nombre» abre la reunión (no la fila con otro clic)
        pg.click(".hoy-revisar [data-k='proyecto']")
        pg.wait_for_selector("#modal:not(.hidden) #hoyProy", timeout=5000)
        pg.keyboard.press("Escape")
        pg.click(".hoy-revisar [data-k='voces']")
        pg.wait_for_function("location.hash.startsWith('#/a/') && location.hash.includes('Revisi')", timeout=5000)
        # por debajo de 1.000 px el lateral va plegado (B5): a Hoy, por el logo
        self.assertFalse(pg.is_visible("[data-nav='home']"))
        pg.click(".brand")
        pg.wait_for_selector("#hoyAhora .ha-titulo:has-text('Comité de seguimiento')", timeout=10000)
        # «ver resumen» de la última vez abre esa reunión
        pg.click("[data-act='hoy-ultima']")
        pg.wait_for_function("location.hash.startsWith('#/a/') && location.hash.includes('Comit')", timeout=5000)
        # Calendario (donde se buscaban «las siguientes reuniones»): las citas de Outlook que vienen
        pg.click("#btnSide")  # el lateral, encima del contenido
        pg.click("[data-nav='c']")
        pg.wait_for_selector(".cday .cev.outlook:has-text('Comité de seguimiento')", timeout=10000)
        self.assertFalse(pg.is_visible("[data-nav='c']"))  # se cierra solo al navegar
        self.captura(pg, "calendario_900x600")
        self.sin_errores()

    def test_preparar_desde_la_agenda(self):
        """«Preparar» una cita que aún no ha empezado: proyecto, idioma y contexto, guardados en el servidor; la fila
        lo dice y «Cambiar» lo reabre con lo elegido. (Que se usa al grabarla lo prueba test_hoy, con la hora.)"""
        pg = self.pagina()
        self.esperar_agenda(pg)
        fila = pg.locator(".ag-cita", has_text="Kick-off Proyecto Beta")
        fila.locator("[data-act='hoy-preparar']").click()
        pg.wait_for_selector("#modal:not(.hidden) h3:has-text('Preparar «Kick-off Proyecto Beta»')", timeout=5000)
        self.assertEqual(pg.locator("#modal [data-act='hoy-preparar'], #modal [data-m='quitar']").count(), 0)
        beta = pg.eval_on_selector("#hpVocab", "s => [...s.options].find(o => o.text === 'Beta › General').value")
        pg.select_option("#hpVocab", beta)
        pg.select_option("#hpIdioma", "en")
        pg.fill("#hpCtx", "Arranque con el cliente")
        pg.click("#modal [data-m='ok']")
        pg.wait_for_selector(".ag-cita:has-text('Kick-off Proyecto Beta') .ag-prep-txt", timeout=10000)
        self.assertEqual(fila.locator(".ag-prep-txt").inner_text().strip(),
                         "Preparada · Beta › General · Solo inglés · con contexto")
        self.captura(pg, "preparada_1500x920")
        fila.locator("[data-act='hoy-preparar']").click()  # ahora dice «Cambiar» y trae lo elegido
        pg.wait_for_selector("#modal:not(.hidden) [data-m='quitar']", timeout=5000)
        self.assertEqual((pg.input_value("#hpVocab"), pg.input_value("#hpIdioma"), pg.input_value("#hpCtx")),
                         (beta, "en", "Arranque con el cliente"))
        pg.click("#modal [data-m='quitar']")
        pg.wait_for_function("!document.querySelector('.ag-cita .ag-prep-txt')", timeout=10000)
        self.sin_errores()

    def test_api_hoy(self):
        """El contrato de /api/hoy con la agenda leída: la agenda pública no lleva asistentes ni nada protegido."""
        fin = time.time() + 30
        while True:
            r = self.srv.api("/api/hoy")
            if r["agenda"]["estado"] == "ok" or time.time() > fin:
                break
            time.sleep(0.5)
        self.assertEqual(r["agenda"]["estado"], "ok", r["agenda"])
        self.assertEqual(r["agenda"]["dias"], 31)
        self.assertEqual(r["ahora"]["fuente"], "outlook")
        self.assertEqual(r["plan"]["nombre"]["valor"], "Comité de seguimiento")
        self.assertEqual(r["plan"]["proyecto"]["origen"], "historial")
        self.assertEqual(r["ultima"]["tareas"], 3)
        claves = set().union(*(c.keys() for c in r["agenda"]["citas"]))
        self.assertEqual(claves, {"subject", "start", "end", "location", "is_teams", "recurring", "categories"})
        asuntos = [c["subject"] for c in r["agenda"]["citas"]]
        self.assertNotIn("Cancelada: no sale", asuntos)
        self.assertNotIn("Dentro de 40 días: no sale", asuntos)
        self.assertEqual(asuntos.count("Comité de seguimiento"), 2)
        self.assertEqual(asuntos, [c["subject"] for c in sorted(r["agenda"]["citas"], key=lambda c: c["start"])])


class HoyCambiosTests(Base):
    """Lo que cambia mientras Hoy está abierta (revisión 1 de la rama, 09/11/2026): la reunión de ahora cambia con el
    foco en un chip (antes la tarjeta enseñaba la anterior y «Grabar» grababa la nueva: P0), y «Actualizar» de la agenda
    (antes no repintaba con el foco en el botón: P1)."""
    AJUSTES = {"outlook_on": True}

    @classmethod
    def setUpClass(cls):
        cls.dir_agenda = tempfile.mkdtemp(prefix="tenca-hoy-agenda-")
        cls.agenda = os.path.join(cls.dir_agenda, "agenda.json")
        cls.escribir([{"asunto": "Reunión A", "en": -20, "duracion": 60},
                      {"asunto": "Primera cita", "dia": 1, "hora": "10:00"}])
        cls.ENV = {"CHULETA_PRUEBAS_OUTLOOK": cls.agenda}
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(cls.dir_agenda, ignore_errors=True)

    @classmethod
    def preparar(cls, root):
        reunion(root, "", datetime.now() - timedelta(days=1), "Vieja", 3, txt=True)

    @classmethod
    def escribir(cls, citas):
        with open(cls.agenda, "w", encoding="utf-8") as f:
            json.dump(citas, f)

    def releer(self, nombre):
        """Que el servidor relea la agenda y ya dé esa reunión de ahora (el hilo lee en segundo plano)."""
        self.srv.api("/api/hoy?refrescar=1")
        fin = time.time() + 20
        while time.time() < fin and self.srv.api("/api/hoy")["plan"]["nombre"]["valor"] != nombre:
            time.sleep(0.3)

    def test_cambia_la_reunion_con_el_foco_en_un_chip_y_se_graba_la_que_se_ve(self):
        self.escribir([{"asunto": "Reunión A", "en": -20, "duracion": 60}])
        self.releer("Reunión A")
        pg = self.pagina()
        pg.wait_for_selector("#hoyAhora .ha-titulo:has-text('Reunión A')", timeout=30000)
        with pg.expect_response(lambda r: "/api/grabar/plan" in r.url):
            pg.select_option("[data-hoy='idioma']", "pt")
        pg.wait_for_function("document.activeElement && document.activeElement.dataset.hoy === 'idioma'", timeout=5000)
        self.escribir([{"asunto": "Reunión B", "en": -10, "duracion": 60}])
        self.releer("Reunión B")
        pg.evaluate("hoyCargar()")  # el sondeo de cada 30 s, sin esperarlo
        pg.wait_for_selector("#hoyAhora .ha-titulo:has-text('Reunión B')", timeout=10000)
        self.assertEqual(pg.input_value("[data-hoy='idioma']"), "")  # lo cambiado era para la otra
        self.assertEqual(pg.evaluate("document.activeElement.dataset.hoy"), "idioma")  # el foco sigue en su chip
        enviado = []

        def start(route):
            enviado.append(json.loads(route.request.post_data))
            route.fulfill(status=400, content_type="application/json", body=json.dumps({"error": "Prueba: no"}))
        pg.route("**/api/rec/start", start)
        pg.click("[data-act='hoy-grabar']")
        pg.wait_for_function("document.querySelector('#toasts').textContent.includes('Prueba: no')", timeout=5000)
        self.assertEqual((enviado[0]["name"], enviado[0]["language"]),
                         (pg.inner_text("#hoyAhora .ha-titulo"), ""))
        self.sin_errores(permitidas=("/api/rec/start",))

    def test_un_plan_que_llega_tarde_no_vuelve_a_la_reunion_anterior(self):
        """Revisión 2 (P1): cambias un chip en A, el sondeo trae B y después llega la respuesta del plan de A: no puede
        volver a pintar A (ni «Grabar» grabarla) con el servidor ya en B."""
        self.escribir([{"asunto": "Reunión A", "en": -20, "duracion": 60}])
        self.releer("Reunión A")
        pg = self.pagina()
        pg.wait_for_selector("#hoyAhora .ha-titulo:has-text('Reunión A')", timeout=30000)
        retenida = {}

        def plan(route):  # el servidor calcula el plan de A ya, pero la respuesta tarda en llegar
            retenida["r"], retenida["route"] = route.fetch(), route
        pg.route("**/api/grabar/plan", plan)
        pg.select_option("[data-hoy='idioma']", "pt")
        fin = time.time() + 10
        while "r" not in retenida and time.time() < fin:
            pg.wait_for_timeout(100)
        self.assertEqual(retenida["r"].json()["nombre"]["valor"], "Reunión A")
        self.escribir([{"asunto": "Reunión B", "en": -10, "duracion": 60}])
        self.releer("Reunión B")
        pg.evaluate("hoyCargar()")
        pg.wait_for_selector("#hoyAhora .ha-titulo:has-text('Reunión B')", timeout=10000)
        retenida["route"].fulfill(response=retenida["r"])
        pg.wait_for_timeout(800)
        self.assertEqual(pg.inner_text("#hoyAhora .ha-titulo"), "Reunión B")
        self.assertEqual(pg.input_value("[data-hoy='idioma']"), "")
        pg.unroute("**/api/grabar/plan")
        enviado = []

        def start(route):
            enviado.append(json.loads(route.request.post_data))
            route.fulfill(status=400, content_type="application/json", body=json.dumps({"error": "Prueba: no"}))
        pg.route("**/api/rec/start", start)
        pg.click("[data-act='hoy-grabar']")
        pg.wait_for_function("document.querySelector('#toasts').textContent.includes('Prueba: no')", timeout=5000)
        self.assertEqual((enviado[0]["name"], enviado[0]["language"]), ("Reunión B", ""))
        self.sin_errores(permitidas=("/api/rec/start",))

    # revisión 3: dos carreras más de la tarjeta (sondas del revisor, con aserciones)
    def _abrir_a(self):
        self.escribir([{"asunto": "Reunión A", "en": -20, "duracion": 60}])
        self.releer("Reunión A")
        datos_a = self.srv.api("/api/hoy")
        pg = self.pagina()
        pg.wait_for_selector("#hoyAhora .ha-titulo:has-text('Reunión A')", timeout=30000)
        return pg, datos_a

    def _start_capturado(self, pg):
        enviado = []

        def start(route):
            enviado.append(json.loads(route.request.post_data))
            route.fulfill(status=400, content_type="application/json", body=json.dumps({"error": "Prueba: no"}))
        pg.route("**/api/rec/start", start)
        return enviado

    def test_el_servidor_ya_en_otra_antes_del_sondeo_se_graba_lo_que_se_ve(self):
        """El servidor ya está en B y cambias el idioma antes de que el sondeo de 30 s lo traiga: el plan que llega es
        de B. No se pinta sobre la tarjeta de A ni se queda el chip en «pt» sin aplicarse (revisiones 3 y 4): se avisa,
        se trae B y se repinta, y «Grabar» manda lo que se ve."""
        pg, _ = self._abrir_a()
        self.escribir([{"asunto": "Reunión B", "en": -1, "duracion": 60}])
        self.releer("Reunión B")  # el servidor ya en B; la página, en A hasta su sondeo
        with pg.expect_response("**/api/grabar/plan") as resp:
            pg.select_option("[data-hoy='idioma']", "pt")
        self.assertEqual(resp.value.json()["nombre"]["valor"], "Reunión B")
        pg.wait_for_function("document.querySelector('#toasts').textContent.includes('ha cambiado')", timeout=5000)
        pg.wait_for_selector("#hoyAhora .ha-titulo:has-text('Reunión B')", timeout=10000)
        self.assertEqual(pg.input_value("[data-hoy='idioma']"), "")  # lo cambiado era para A: se ve que no está
        kicker = pg.inner_text("#hoyAhora .ha-kicker")
        b = self.srv.api("/api/hoy")["ahora"]
        self.assertIn(f"{b['inicio'][11:16]}–{b['fin'][11:16]}", kicker)  # la hora es la de B
        enviado = self._start_capturado(pg)
        pg.click("[data-act='hoy-grabar']")
        pg.wait_for_function("document.querySelector('#toasts').textContent.includes('Prueba: no')", timeout=5000)
        self.assertEqual((enviado[0]["name"], enviado[0]["language"]), ("Reunión B", ""))

    def test_acaba_la_reunion_antes_del_sondeo_y_cambias_un_chip(self):
        """Revisión 4 (P0): la reunión deja de ser «ahora» y cambias un chip antes del sondeo: el plan llega sin nombre.
        Antes se pintaba sobre «Reunión A» y «Grabar» grababa sin nombre; ahora la tarjeta pasa a «No estás en ninguna
        reunión»."""
        pg, _ = self._abrir_a()
        self.escribir([{"asunto": "Reunión A", "en": -80, "duracion": 60}])  # acabó hace 20 min
        self.releer("")
        with pg.expect_response("**/api/grabar/plan") as resp:
            pg.select_option("[data-hoy='idioma']", "pt")
        self.assertEqual(resp.value.json()["nombre"]["valor"], "")
        pg.wait_for_selector("#hoyAhora :text('No estás en ninguna reunión')", timeout=10000)
        self.assertEqual(pg.locator("[data-act='hoy-grabar']").count(), 0)

    def test_grabar_con_el_plan_en_camino_y_se_acaba_la_reunion_no_graba(self):
        pg, _ = self._abrir_a()
        retenidas = []
        pg.route("**/api/grabar/plan", lambda route: retenidas.append((route.fetch(), route)))
        pg.select_option("[data-hoy='idioma']", "pt")
        fin = time.time() + 10
        while not retenidas and time.time() < fin:
            pg.wait_for_timeout(100)
        enviado = self._start_capturado(pg)
        pg.click("[data-act='hoy-grabar']")  # espera a HOY.pendiente
        self.escribir([{"asunto": "Reunión A", "en": -80, "duracion": 60}])
        self.releer("")
        pg.evaluate("hoyCargar()")
        pg.wait_for_selector("#hoyAhora :text('No estás en ninguna reunión')", timeout=10000)
        retenidas[0][1].fulfill(response=retenidas[0][0])
        pg.wait_for_function("document.querySelector('#toasts').textContent.includes('ha cambiado')", timeout=5000)
        self.assertEqual(enviado, [])

    def test_grabar_con_el_plan_en_camino_y_cambia_la_reunion_no_graba_la_otra(self):
        pg, _ = self._abrir_a()
        retenidas = []
        pg.route("**/api/grabar/plan", lambda route: retenidas.append((route.fetch(), route)))
        pg.select_option("[data-hoy='idioma']", "pt")
        fin = time.time() + 10
        while not retenidas and time.time() < fin:
            pg.wait_for_timeout(100)
        enviado = self._start_capturado(pg)
        pg.click("[data-act='hoy-grabar']")  # espera a HOY.pendiente
        self.escribir([{"asunto": "Reunión B", "en": -1, "duracion": 60}])
        self.releer("Reunión B")
        pg.evaluate("hoyCargar()")
        pg.wait_for_selector("#hoyAhora .ha-titulo:has-text('Reunión B')", timeout=10000)
        retenidas[0][1].fulfill(response=retenidas[0][0])
        pg.wait_for_function("document.querySelector('#toasts').textContent.includes('ha cambiado')", timeout=5000)
        self.assertEqual(enviado, [])  # ni la que se veía al pulsar (A) ni la otra (B)

    def test_actualizar_la_agenda_la_repinta(self):
        self.escribir([{"asunto": "Reunión A", "en": -20, "duracion": 60},
                       {"asunto": "Primera cita", "dia": 1, "hora": "10:00"}])
        self.releer("Reunión A")
        pg = self.pagina()
        pg.wait_for_selector("#hoyAgenda :text('Primera cita')", timeout=30000)
        self.escribir([{"asunto": "Reunión A", "en": -20, "duracion": 60},
                       {"asunto": "Primera cita", "dia": 1, "hora": "10:00"},
                       {"asunto": "Cita nueva", "dia": 2, "hora": "10:00"}])
        pg.click("[data-act='hoy-agenda-leer']")
        pg.wait_for_selector("#hoyAgenda :text('Cita nueva')", timeout=15000)  # sin sacar el foco de la agenda
        self.assertTrue(pg.evaluate("document.querySelector('#hoyAgenda').contains(document.activeElement)"))
        self.sin_errores()


class SiguienteReunionTests(Base):
    """«Ya ha empezado «X» · Grabar · Ahora no» al parar una grabación (B7), en el navegador: encima de la tarjeta
    en Hoy y, en las demás páginas, junto a los avisos. La propuesta la decide el servidor (test_hoy.Siguiente*); aquí
    se inyecta en /api/rec/status como si se acabara de parar, y «Grabar» y «Ahora no» van a /api/rec/siguiente."""

    @classmethod
    def preparar(cls, root):
        reunion(root, "", datetime.now() - timedelta(days=1), "Vieja", 3, txt=True)

    def test_se_ve_en_hoy_y_fuera_y_sus_botones(self):
        pg = self.pagina()
        ini = datetime.now().replace(second=0, microsecond=0) - timedelta(minutes=3)
        g = {"titulo": "Revisión de presupuesto", "inicio": ini.isoformat(timespec="minutes"),
             "fin": (ini + timedelta(minutes=45)).isoformat(timespec="minutes"), "teams": False, "tema": ""}

        def status(route):
            r = route.fetch()
            d = r.json()
            if not d.get("recording"):
                d["siguiente"] = g
            route.fulfill(response=r, body=json.dumps(d), content_type="application/json")
        pg.route("**/api/rec/status*", status)
        enviado = []

        def siguiente(route):
            b = json.loads(route.request.post_data)
            enviado.append(b)
            if b.get("descartar"):
                route.fulfill(status=200, content_type="application/json", body='{"ok": true}')
            else:
                route.fulfill(status=400, content_type="application/json", body=json.dumps({"error": "Prueba: no"}))
        pg.route("**/api/rec/siguiente", siguiente)
        texto = f"Ya ha empezado «Revisión de presupuesto» · {ini:%H:%M}–{ini + timedelta(minutes=45):%H:%M}"
        pg.wait_for_selector(f"#hoySiguiente .hoy-siguiente:has-text('{texto}')", timeout=10000)
        self.assertEqual(pg.locator("#sigToast").count(), 0)  # en Hoy, una sola vez: encima de la tarjeta
        self.captura(pg, "siguiente_ancha")
        pg.set_viewport_size({"width": 900, "height": 600})
        self.captura(pg, "siguiente_estrecha")
        pg.set_viewport_size({"width": 1500, "height": 920})
        # en otra página, junto a los avisos; «Grabar» manda la que se ve
        pg.evaluate("location.hash = '#/r/'")
        pg.wait_for_selector(f"#sigToast .hoy-siguiente:has-text('{texto}')", timeout=10000)
        pg.click("#sigToast [data-sig-act='grabar']")
        pg.wait_for_function("document.querySelector('#toasts').textContent.includes('Prueba: no')", timeout=5000)
        self.assertEqual(enviado, [{"grabar": "Revisión de presupuesto"}])
        self.assertTrue(pg.is_enabled("#sigToast [data-sig-act='grabar']"))  # tras el error, se puede reintentar
        # «Ahora no»: se va al momento, aunque el servidor (aquí, el inyectado) la siga dando
        pg.click("#sigToast [data-sig-act='no']")
        pg.wait_for_selector("#sigToast", state="detached", timeout=5000)
        self.assertEqual(enviado[-1], {"descartar": True})
        pg.wait_for_timeout(2000)  # un sondeo más: no vuelve
        self.assertEqual(pg.locator("#sigToast").count(), 0)
        self.sin_errores(permitidas=("/api/rec/siguiente",))


class RevisarSeVaciaTests(Base):
    """«Para revisar» que se puede vaciar (punto 38 del review del 14/11/2026): «No es de ningún proyecto» es una
    respuesta que quita la fila; «No se pudo transcribir» dice por qué, con su botón; y «Actualizar» en una llamada dice
    que la agenda se leerá al colgar (el servidor no relee Outlook mientras: _agenda_paso). Su propio servidor: aquí se
    responde por reuniones que otras clases esperan ver pendientes."""
    AJUSTES = {"outlook_on": True}
    ENV = {"CHULETA_PRUEBAS_OUTLOOK": AGENDA}

    @classmethod
    def preparar(cls, root):
        os.makedirs(os.path.join(root, "Alfa", "Vocabulario"), exist_ok=True)
        with open(os.path.join(root, "Alfa", "Vocabulario", "General.txt"), "w", encoding="utf-8") as f:
            f.write("Alfa, término\n")
        now = datetime.now().replace(second=0, microsecond=0)
        reunion(root, "", now - timedelta(hours=3), "Charla suelta", 10, txt=True)
        reunion(root, "", now - timedelta(hours=4), "Charla de antes", 10, txt=True)  # «ninguno» de otra versión
        base = reunion(root, "Alfa", now - timedelta(hours=1), "Entrevista fallida", 5,
                       {"proyecto": "Alfa", "workstream": "General", "titulo": "Entrevista fallida"})
        cls.fallida = os.path.relpath(base + ".wav", root).replace(os.sep, "/")

    def test_fallo_de_programa_con_frase_propia(self):
        """Un error que explicar.py no reconoce («KeyError»): en la fila, una frase nuestra con «Copiar diagnóstico»;
        el texto técnico, solo en el título."""
        import explicar
        aviso = explicar.explicar("KeyError")
        self.assertNotEqual(aviso["frase"], "KeyError")
        job = {"id": "t2", "path": self.fallida, "name": "a.wav", "preset": "rapido", "engine": "local",
               "status": "error", "progress": 0, "stage": "Error", "error": "KeyError", "kind": "transcribe",
               "created": 1, "elapsed": 3, "aviso": aviso}
        pg = self.pagina()
        cuerpo = json.dumps({"jobs": [job], "movimientos": []})
        pg.route("**/api/jobs", lambda route: route.fulfill(status=200, content_type="application/json", body=cuerpo))
        self.addCleanup(pg.unroute_all, behavior="ignoreErrors")
        pg.reload(wait_until="networkidle")
        fallida = pg.locator(".hoy-revisar .hr-fila", has_text="Entrevista fallida")
        fallida.wait_for(timeout=15000)
        self.assertEqual(fallida.locator(".hr-motivo").inner_text(), aviso["frase"])
        self.assertIn("Algo ha fallado dentro de", fallida.inner_text())
        self.assertEqual(fallida.locator(".hr-motivo").get_attribute("title"), "KeyError")
        self.assertEqual(fallida.locator("[data-cfg-accion='diagnostico']").count(), 1)

    def test_fallo_con_su_motivo_y_sin_proyecto_que_quita_la_fila(self):
        aviso = {"frase": "Claude Code no tiene la sesión iniciada: entra con tu cuenta y vuelve a probar.",
                 "accion": {"tipo": "procesado", "etiqueta": "Revisar en Ajustes"}, "tecnico": "Please run /login"}
        job = {"id": "t1", "path": self.fallida, "name": "a.wav", "preset": "rapido", "engine": "local",
               "status": "error", "progress": 0, "stage": "Error", "error": "Please run /login", "kind": "transcribe",
               "created": 1, "elapsed": 3, "aviso": aviso}
        pg = self.pagina()
        cuerpo = json.dumps({"jobs": [job], "movimientos": []})
        pg.route("**/api/jobs", lambda route: route.fulfill(status=200, content_type="application/json", body=cuerpo))
        self.addCleanup(pg.unroute_all, behavior="ignoreErrors")
        notas = []

        def peticion(r):
            if r.url.endswith("/api/notes") and r.method == "POST":
                notas.append(json.loads(r.post_data))
        pg.on("request", peticion)
        pg.reload(wait_until="networkidle")
        fallida = pg.locator(".hoy-revisar .hr-fila", has_text="Entrevista fallida")
        fallida.wait_for(timeout=15000)
        # por qué falló, en la fila (antes solo en la Cola), con el botón de explicar.py junto a «Reintentar»
        self.assertIn("No se pudo transcribir", fallida.inner_text())
        self.assertEqual(fallida.locator(".hr-motivo").inner_text(), aviso["frase"])
        self.assertEqual(fallida.locator(".hr-motivo").get_attribute("title"), "Please run /login")
        self.assertEqual(fallida.locator("[data-k='transcribir']").inner_text(), "Reintentar")
        antes = pg.evaluate("location.hash")
        fallida.locator("[data-cfg-accion='procesado']").click()  # Ajustes › Procesado, sin abrir la reunión
        pg.wait_for_selector("#modal .dialog.aj section[data-secc='procesado']:not([hidden])", timeout=5000)
        self.assertEqual(pg.evaluate("location.hash"), antes)
        pg.keyboard.press("Escape")
        pg.wait_for_selector("#modal.hidden", state="attached", timeout=5000)
        # «No es de ningún proyecto»: una respuesta; la fila se va y no vuelve al recargar
        suelta = pg.locator(".hoy-revisar .hr-fila", has_text="Charla suelta")
        suelta.locator("[data-k='proyecto']").click()
        pg.wait_for_selector("#modal:not(.hidden) #hoyProy", timeout=5000)
        self.assertTrue(pg.is_disabled("#modal [data-m='ok']"))  # sin elegir, «Guardar» no guarda nada
        pg.click("#modal [data-m='ninguno']")
        pg.wait_for_selector("#modal.hidden", state="attached", timeout=5000)
        suelta.wait_for(state="detached", timeout=5000)
        self.assertIn({"sin_proyecto": "sí"}, [n.get("props") for n in notas])
        self.captura(pg, "revisar_sin_proyecto")
        pg.reload(wait_until="networkidle")
        pg.wait_for_selector(".hoy-revisar .hr-fila:has-text('Entrevista fallida')", timeout=15000)
        self.assertEqual(suelta.count(), 0)
        # y si luego se elige uno, el «ninguno» se olvida
        pg.evaluate("() => { const a = allAudios().find(x => (x.label || '').includes('Charla suelta'));"
                    " hoyElegirProyecto(a); }")
        pg.wait_for_selector("#modal:not(.hidden) #hoyProy", timeout=5000)
        alfa = pg.eval_on_selector("#hoyProy", "s => [...s.options].find(o => o.text.startsWith('General')).value")
        pg.select_option("#hoyProy", alfa)
        pg.click("#modal [data-m='ok']")
        pg.wait_for_selector("#modal.hidden", state="attached", timeout=5000)
        self.assertEqual(notas[-1]["props"], {"vocabulario": alfa, "sin_proyecto": ""})
        self.assertNotIn("Charla suelta", pg.evaluate("JSON.stringify(localStorage.getItem('tenca.sinProyecto'))"))
        self.sin_errores()

    def test_lo_apuntado_en_este_pc_pasa_al_servidor(self):
        """«No es de ningún proyecto» contestado con una versión que solo lo apuntaba en este PC (localStorage): al
        abrir Hoy se le manda al servidor, que lo guarda en la reunión, y deja de estar aquí. Desde entonces manda el
        .md."""
        pg = self.pagina()
        ruta = pg.evaluate("allAudios().find(x => (x.label || '').includes('Charla de antes')).path")
        notas = []
        pg.on("request", lambda r: notas.append(json.loads(r.post_data)) if r.url.endswith("/api/notes")
              and r.method == "POST" else None)
        pg.evaluate("p => localStorage.setItem('tenca.sinProyecto', JSON.stringify([p, 'Otra/que ya no está.wav']))",
                    ruta)
        pg.reload(wait_until="networkidle")
        pg.wait_for_function("JSON.parse(localStorage.getItem('tenca.sinProyecto') || '[]').length === 1",
                             timeout=10000)
        self.assertEqual(notas, [{"path": ruta, "props": {"sin_proyecto": "sí"}}])
        self.assertEqual(pg.evaluate("JSON.parse(localStorage.getItem('tenca.sinProyecto'))"),
                         ["Otra/que ya no está.wav"])  # la que no está en la lista se queda
        arbol = json.dumps(self.srv.api("/api/tree"), ensure_ascii=False)
        self.assertIn('"sin_proyecto": "sí"', arbol)
        # sin nada en este PC, la fila sigue sin salir: lo dice la reunión
        pg.evaluate("() => localStorage.removeItem('tenca.sinProyecto')")
        pg.reload(wait_until="networkidle")
        pg.wait_for_selector(".hoy-revisar .hr-fila", timeout=15000)
        self.assertEqual(pg.locator(".hoy-revisar .hr-fila", has_text="Charla de antes").count(), 0)
        self.sin_errores()

    def test_actualizar_en_una_llamada_se_lee_al_colgar(self):
        pg = self.pagina()
        pg.wait_for_selector("#hoyAgenda .ag-pie [data-act='hoy-agenda-leer']", timeout=30000)
        llamada = {"en": True}

        def status(route):
            r = route.fetch()
            d = r.json()
            if llamada["en"]:
                d["meeting"] = "Teams"
            route.fulfill(response=r, body=json.dumps(d), content_type="application/json")

        def hoy_(route):  # en una llamada, el servidor lo dice también en la agenda (agenda.ocupado)
            r = route.fetch()
            d = r.json()
            if d.get("agenda") is not None:
                d["agenda"]["ocupado"] = "llamada" if llamada["en"] else None
            route.fulfill(response=r, body=json.dumps(d), content_type="application/json")
        pg.route("**/api/rec/status*", status)
        pg.route("**/api/hoy*", hoy_)
        self.addCleanup(pg.unroute_all, behavior="ignoreErrors")
        pg.wait_for_function("S.rec.meeting === 'Teams'", timeout=10000)
        pg.evaluate("hoyCargar()")
        pg.wait_for_function("HOY.datos?.agenda?.ocupado === 'llamada'", timeout=10000)
        hoy = []
        pg.on("request", lambda r: hoy.append(r.url) if "/api/hoy" in r.url else None)
        pg.click("#hoyAgenda .ag-pie [data-act='hoy-agenda-leer']")
        pg.wait_for_selector("#hoyAgenda .ag-pie:has-text('En una llamada no se lee Outlook: se leerá al colgar')",
                             timeout=5000)
        self.assertNotIn("Leyendo de Outlook", pg.inner_text("#hoyAgenda .ag-pie"))
        pg.wait_for_timeout(800)
        self.assertFalse([u for u in hoy if "refrescar=1" in u], hoy)  # no se pide una lectura que no se hará
        self.captura(pg, "actualizar_en_llamada")
        # al colgar: el sondeo de Hoy pide la lectura y el aviso se va
        llamada["en"] = False
        pg.wait_for_function("!S.rec.meeting", timeout=10000)
        with pg.expect_request(lambda r: "/api/hoy?refrescar=1" in r.url, timeout=10000):
            pg.evaluate("hoyCargar()")
        pg.wait_for_function("!document.querySelector('#hoyAgenda .ag-pie').textContent.includes('al colgar')",
                             timeout=10000)
        self.sin_errores()


if __name__ == "__main__":
    unittest.main()
