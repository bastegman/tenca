# -*- coding: utf-8 -*-
"""Lo que se les atragantó a quienes abrieron Tenca por primera vez (29/12/2026), en un navegador real (Playwright +
Chromium) con la app de verdad. Se salta sin Playwright."""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta

from test_ui_hoy import Base, reunion

SRT = ("1\n00:00:00,000 --> 00:00:02,000\nHola, buenos días.\n\n"
       "2\n00:00:02,000 --> 00:00:05,000\nEl proveedor entrega el lunes.\n")


def con_texto(base, srt=SRT):
    with open(base + ".srt", "w", encoding="utf-8") as f:
        f.write(srt)
    with open(base + ".txt", "w", encoding="utf-8") as f:
        f.write("\n".join(b.split("\n", 2)[2] for b in srt.strip().split("\n\n")) + "\n")


def rel_de(root, base):
    return os.path.relpath(base + ".wav", root).replace(os.sep, "/")


class UsuariosBase(Base):
    def abrir(self, pg, rel):
        pg.evaluate("p => location.hash = '#/a/' + encodeURIComponent(p)", rel)
        pg.wait_for_selector("#aTabs [data-tab]", timeout=15000)

    def captura(self, pg, nombre):
        if self.art:
            os.makedirs(self.art, exist_ok=True)
            pg.screenshot(path=os.path.join(self.art, f"usuarios_{nombre}.png"))


VISTA = """() => ({marcada: [...document.querySelectorAll('#aTabs [data-tab].on')].map(x => x.dataset.tab).join(),
    tx: document.querySelector('#aTx').offsetParent !== null,
    notas: document.querySelector('#aNotes').offsetParent !== null})"""


class AlTerminarDeTranscribirTests(UsuariosBase):
    """Subir un audio y esperar sin tocar nada: al terminar se ve el texto, no las notas vacías."""

    @classmethod
    def preparar(cls, root):
        cls.bases = [reunion(root, "Junta", datetime.now() - timedelta(hours=k + 1), f"Junta {k}", 5) for k in range(4)]

    def transcribiendo(self, pg, k, **mas):
        """La página de la reunión k, con su transcripción en marcha; termina con acabar()."""
        base = self.bases[k]
        rel = rel_de(self.srv.root, base)
        job = {"id": f"t{k}", "path": rel, "name": "a.wav", "preset": "rapido", "engine": "local", "status": "running",
               "progress": 0.4, "stage": "Transcribiendo", "error": None, "kind": "transcribe", "created": 1,
               "elapsed": 3, **mas}
        pg.route("**/api/jobs", lambda r: r.fulfill(json={"jobs": [job], "movimientos": []}))
        self.addCleanup(pg.unroute_all, behavior="ignoreErrors")
        self.abrir(pg, rel)
        pg.wait_for_function("document.querySelector('#aJob')?.innerText.includes('Transcribiendo')", timeout=15000)

        def acabar():
            con_texto(base)
            job.update(status="done", progress=1, stage="Listo")
            pg.wait_for_function("document.querySelector('#aTx').textContent.includes('El proveedor')", timeout=20000)
            pg.wait_for_timeout(5000)  # otra vuelta del sondeo: también repinta las pestañas
        return acabar

    def test_se_ve_el_texto(self):
        pg = self.pagina(1280, 800)
        acabar = self.transcribiendo(pg, 0)
        self.assertEqual(pg.evaluate(VISTA), {"marcada": "notes", "tx": False, "notas": True})
        acabar()
        self.captura(pg, "transcrito")
        self.assertEqual(pg.evaluate(VISTA), {"marcada": "tx", "tx": True, "notas": False})
        self.sin_errores()

    def test_grabacion_recien_parada_sin_texto_todavia(self):
        """Primera grabación: al parar aún se carga el modelo. No se salta a las notas vacías."""
        pg = self.pagina(1280, 800)
        acabar = self.transcribiendo(pg, 3, live=True, recording=False, recorded=84.0, transcribed=0.0, rev=0)
        self.assertEqual(pg.evaluate(VISTA), {"marcada": "tx", "tx": True, "notas": False})
        self.assertIn("El texto aparecerá aquí", pg.inner_text("#aTx"))
        self.captura(pg, "recien_parada")
        acabar()
        self.assertEqual(pg.evaluate(VISTA), {"marcada": "tx", "tx": True, "notas": False})
        self.sin_errores()

    def test_si_se_estan_escribiendo_notas_no_se_quitan(self):
        pg = self.pagina(1280, 800)
        acabar = self.transcribiendo(pg, 1)
        pg.locator("#ned .nt").first.click()
        pg.keyboard.type("Preguntar por la derrama")
        acabar()
        self.assertEqual(pg.evaluate(VISTA), {"marcada": "notes", "tx": False, "notas": True})
        pg.keyboard.type(" del ascensor")  # el cursor sigue en su sitio
        self.assertIn("Preguntar por la derrama del ascensor", pg.inner_text("#ned"))
        pg.click("[data-tab='tx']")
        self.assertEqual(pg.evaluate(VISTA), {"marcada": "tx", "tx": True, "notas": False})

    def test_la_pestana_elegida_se_queda(self):
        pg = self.pagina(1280, 800)
        acabar = self.transcribiendo(pg, 2)
        pg.click("[data-tab='notes']")
        acabar()
        self.assertEqual(pg.evaluate(VISTA), {"marcada": "notes", "tx": False, "notas": True})


class SacarDeUnaCarpetaOcultaTests(UsuariosBase):
    """Mover una reunión de una carpeta oculta a los asistentes de IA a una visible: se pregunta antes y se dice."""
    AJUSTES = {"mcp_activado": True, "mcp_excluidas": ["RRHH"]}

    @classmethod
    def preparar(cls, root):
        now = datetime.now()
        for d in ("Clientes", "Vecinos"):
            os.makedirs(os.path.join(root, d))
        cls.rels = {}
        for k, (carpeta, nombre) in enumerate((("RRHH", "Entrevista"), ("RRHH", "Despido"), ("RRHH", "Sueldos"),
                                               ("Vecinos", "Junta"))):
            base = reunion(root, carpeta, now - timedelta(hours=k + 1), nombre, 5, {"titulo": nombre})
            con_texto(base)
            cls.rels[nombre] = rel_de(root, base)

    def esta_en(self, nombre):
        d = os.path.basename(self.rels[nombre])
        return next(os.path.relpath(r, self.srv.root) for r, _, fs in os.walk(self.srv.root) if d in fs)

    def arrastrar(self, pg, nombre, carpeta):
        for f in {os.path.dirname(self.rels[nombre]), carpeta}:
            pg.locator(f"#tree .trow.folder[data-folder='{f}']").wait_for(timeout=10000)
        fila = pg.locator(f"#tree [data-drag='{self.rels[nombre]}']")
        if not fila.count() or not fila.first.is_visible():
            pg.locator(f"#tree .trow.folder[data-folder='{os.path.dirname(self.rels[nombre])}'] svg").first.click()
        fila.first.drag_to(pg.locator(f"#tree .trow.folder[data-folder='{carpeta}']"))

    def test_arrastrando(self):
        pg = self.pagina(1280, 800)
        self.arrastrar(pg, "Entrevista", "Clientes")
        dlg = pg.locator("#modal .dialog")
        dlg.wait_for(timeout=5000)
        self.captura(pg, "mover_oculta")
        txt = dlg.inner_text()
        for t in ("RRHH", "Clientes", "asistentes de IA", "podrán leerla"):
            self.assertIn(t, txt)
        dlg.get_by_text("Cancelar").click()
        pg.wait_for_timeout(500)
        self.assertEqual(self.esta_en("Entrevista"), "RRHH")
        self.assertEqual(pg.locator("#toasts").inner_text().strip(), "")
        self.arrastrar(pg, "Entrevista", "Clientes")
        pg.locator("#modal [data-m='ok']").click()
        pg.wait_for_function("document.querySelector('#toasts').innerText.includes('Ya no está oculta')", timeout=8000)
        self.assertIn("Movido a Clientes", pg.inner_text("#toasts"))
        self.assertEqual(self.esta_en("Entrevista"), "Clientes")
        self.sin_errores()

    def test_con_el_menu(self):
        pg = self.pagina(1280, 800)
        self.abrir(pg, self.rels["Despido"])
        pg.click("[data-act='mas']")
        pg.click(".pmenu [data-act='move']")
        pg.locator("#mvList >> text=Clientes").click()
        pg.click("#modal [data-m='ok']")
        pg.wait_for_function("document.querySelector('#modal .dialog')?.innerText.includes('Dejará de estar oculta')",
                             timeout=8000)
        self.assertEqual(self.esta_en("Despido"), "RRHH")
        pg.click("#modal [data-m='ok']")
        pg.wait_for_function("document.querySelector('#toasts').innerText.includes('Ya no está oculta')", timeout=8000)
        self.assertEqual(self.esta_en("Despido"), "Clientes")
        self.sin_errores()

    def test_entre_carpetas_visibles_no_pregunta(self):
        pg = self.pagina(1280, 800)
        self.arrastrar(pg, "Junta", "Clientes")
        pg.wait_for_function("document.querySelector('#toasts').innerText.includes('Movido a Clientes')", timeout=8000)
        self.assertNotIn("oculta", pg.inner_text("#toasts"))
        self.assertEqual(self.esta_en("Junta"), "Clientes")


class QuienHablaTests(UsuariosBase):
    """Poner y quitar nombres a quien habla, desde la propia transcripción."""

    @classmethod
    def preparar(cls, root):
        now = datetime.now()
        cls.sin, cls.con = [reunion(root, "Junta", now - timedelta(hours=k + 1), f"Junta {k}", 5) for k in range(2)]
        for b in (cls.sin, cls.con):
            con_texto(b)
        with open(cls.con + ".hablantes.json", "w", encoding="utf-8") as f:
            json.dump({"version": 1, "tu": None, "creado": "2026-12-29T10:00:00", "tramos": [
                {"inicio": 0, "fin": 2, "h": "h1"}, {"inicio": 2, "fin": 5, "h": "h1"}],
                "hablantes": {"h1": {"segundos": 60.0, "persona": None}}}, f)

    def test_con_las_voces_apagadas_la_reunion_dice_como(self):
        pg = self.pagina(1280, 800)
        self.abrir(pg, rel_de(self.srv.root, self.sin))
        pg.click("#aVoz button:has-text('Decir quién habla')")
        pg.wait_for_selector("#modal [data-secc='voces']:not([hidden]) #vzOn", timeout=8000)
        self.sin_errores()

    def test_quitar_un_nombre_avisa_de_que_es_en_toda_la_reunion_y_se_deshace(self):
        pg = self.pagina(1280, 800)
        self.abrir(pg, rel_de(self.srv.root, self.con))
        chip = "#txBody .spk[data-spk='h1']"
        self.assertEqual(pg.locator("#aVoz button:has-text('Decir quién habla')").count(), 0)
        pg.locator(chip).first.click()
        pg.fill("#spName", "Carmen")
        pg.click(".spk-pop [data-sa='name']")
        pg.wait_for_selector(chip + ":has-text('Carmen')", timeout=8000)
        n = pg.locator(chip + ":has-text('Carmen')").count()
        pg.locator(chip).first.click()
        self.captura(pg, "quitar_nombre")
        pg.click(".spk-pop button:has-text('Quitar este nombre en toda la reunión')")
        pg.wait_for_selector("#toasts :text('ya no sale en ninguna frase de esta reunión')", timeout=8000)
        pg.wait_for_function("!document.querySelector('#txBody').innerText.includes('Carmen')", timeout=8000)
        self.captura(pg, "nombre_quitado")
        pg.click("#toasts [data-voz-deshacer]")
        pg.wait_for_selector(chip + ":has-text('Carmen')", timeout=8000)
        self.assertEqual(pg.locator(chip + ":has-text('Carmen')").count(), n)
        self.sin_errores()


class EnMacTests(UsuariosBase):
    """Los textos de Windows que se colaban en Mac: conectar Claude y compartir la app."""

    def en(self, plataforma, permitidas=()):
        pg = self.pagina(1280, 800)

        def config(route):
            r = route.fetch()
            route.fulfill(response=r, json=dict(r.json(), plataforma=plataforma))
        pg.route("**/api/config", config)
        self.addCleanup(pg.unroute_all, behavior="ignoreErrors")
        pg.reload(wait_until="networkidle")
        pg.wait_for_selector("#main h1:has-text('Hoy')", timeout=15000)
        return pg

    def conectar_claude(self, pg):
        """El paso 2 del asistente «Configurar» con Claude Code."""
        pg.click("#btnSettings")
        pg.click(".aj-nav [data-sec='procesado']")
        pg.click("#modal [data-cfg='cambiar']")
        pg.check("#modal input[name='wzModo'][value='agente']")
        pg.click("#modal [data-wz='sig']")
        pg.wait_for_selector("#modal .wz-code", timeout=8000)
        return pg.inner_text("#modal")

    def test_conectar_claude(self):
        for plataforma, linea, ventana, otro in (
                ("mac", "curl -fsSL https://claude.ai/install.sh | bash", "Terminal", ("PowerShell", "winget", "irm")),
                ("windows", "irm https://claude.ai/install.ps1 | iex", "PowerShell", ("Terminal", "Homebrew"))):
            with self.subTest(plataforma):
                pg = self.en(plataforma)
                txt = self.conectar_claude(pg)
                self.captura(pg, "claude_" + plataforma)
                self.assertEqual(pg.inner_text("#modal .wz-code code"), linea)
                self.assertIn(f"Pulsa «Abrir {ventana}» (abajo)", txt)
                self.assertEqual(pg.inner_text("#modal [data-wz='powershell']"), f"Abrir {ventana}")
                for t in otro:
                    self.assertNotIn(t, txt)
                self.sin_errores()

    def test_compartir_la_app(self):
        for plataforma, si, no in (
                ("mac", ("para alguien que use Windows", "Si usa Mac, el zip no le vale", "abra el instalador"),
                 ("INSTALAR.bat", "un la instalación", "su la instalación")),
                ("windows", ("la app completa y un INSTALAR.bat", "que ejecute su INSTALAR.bat"), ("Si usa Mac",))):
            with self.subTest(plataforma):
                pg = self.en(plataforma)
                pg.click("#btnSettings")
                pg.click(".aj-nav [data-sec='ayuda']")
                txt = pg.inner_text("#modal [data-secc='ayuda']")
                self.captura(pg, "compartir_" + plataforma)
                for t in si:
                    self.assertIn(t, txt)
                for t in no:
                    self.assertNotIn(t, txt)


class ConfigurarTests(UsuariosBase):
    """Asistente «Configurar», paso 1."""
    AJUSTES = {"mcp_activado": False}

    def paso1(self, pg):
        pg.evaluate("document.querySelector('#btnSettings').click()")
        pg.click(".aj-nav [data-sec='procesado']")
        pg.click("#modal [data-cfg='cambiar']")
        pg.wait_for_selector("#modal .wz-opts", timeout=8000)

    def test_elegir_no_mueve_nada(self):
        for ancho, alto in ((1280, 800), (900, 600)):
            pg = self.pagina(ancho, alto)
            self.paso1(pg)
            medidas = set()
            for modo, aviso in (("local", ""), ("agente", "se envía a Anthropic"), ("api", "salen del"),
                                ("local", "")):
                pg.check(f"#modal input[name='wzModo'][value='{modo}']")
                pg.wait_for_timeout(100)
                self.captura(pg, f"paso1_{modo}_{ancho}")
                self.assertEqual(aviso in "".join(pg.locator("#modal .wz-aviso:visible").all_inner_texts()), True)
                self.assertEqual(pg.locator("#modal .wz-aviso:visible").count(), 1 if aviso else 0)
                if aviso:  # a dónde va la reunión se ve sin bajar, también en una ventana pequeña
                    self.assertTrue(pg.evaluate("""() => {
                        const r = s => document.querySelector('#modal ' + s).getBoundingClientRect();
                        return r('.wz-aviso:not(.no)').top + 30 < r('.wz-foot').top; }"""))
                medidas.add(pg.evaluate("""() => ['.dialog', "[data-wz='sig']", "input[value='local']",
                    "input[value='agente']", "input[value='api']"].map(s => {
                        const r = document.querySelector('#modal ' + s).getBoundingClientRect();
                        return [s, Math.round(r.top), Math.round(r.height)].join(' '); }).join(' | ')"""))
            self.assertEqual(len(medidas), 1, medidas)
            self.sin_errores()

    def test_dice_cuanto_se_guarda_el_audio(self):
        pg = self.pagina(1280, 800)
        self.paso1(pg)
        pg.click("#modal [data-wz='sig']")
        pg.click("#modal [data-wz='sig']")
        self.captura(pg, "paso3")
        self.assertIn("El audio, 3 días: después va a la", pg.inner_text("#modal .wz-audio"))
        self.assertIn("tu archivo no se toca", pg.inner_text("#modal .wz-audio"))

    def test_con_los_asistentes_encendidos_no_dice_que_nada_sale(self):
        pg = self.pagina(1280, 800)
        try:
            for on in (False, True):
                pg.evaluate("""on => fetch('/api/mcp', {method: 'POST', headers: {'Content-Type': 'application/json',
                    'X-Audios': '1'}, body: JSON.stringify({activado: on})})""", on)
                pg.reload(wait_until="networkidle")
                pg.evaluate("localStorage.removeItem('procElegido')")
                pg.reload(wait_until="networkidle")
                pg.wait_for_selector("#main h1:has-text('Hoy')", timeout=15000)
                self.paso1(pg)
                txt = pg.inner_text("#modal .wz-opts")
                self.assertEqual("nada sale del" in txt, not on)
                self.assertEqual("asistentes de IA que has conectado sí sale" in txt, on)
        finally:
            pg.evaluate("""() => fetch('/api/mcp', {method: 'POST', headers: {'Content-Type': 'application/json',
                'X-Audios': '1'}, body: JSON.stringify({activado: false})})""")


class LaCarpetaOcultaYaNoEstaTests(UsuariosBase):
    """Una carpeta oculta a los asistentes, renombrada fuera de la app: se ve en Hoy, y «Ya está revisado» dice qué
    carpeta van a poder leer antes de abrirla."""
    AJUSTES = {"mcp_activado": True, "mcp_excluidas": []}

    @classmethod
    def preparar(cls, root):
        now = datetime.now()
        con_texto(reunion(root, "Clientes", now - timedelta(hours=2), "Comité", 5))
        con_texto(reunion(root, "Privada", now - timedelta(hours=1), "Despido", 5))

    def api(self, pg, cuerpo=None):
        return pg.evaluate("""async b => (await fetch('/api/mcp', b ? {method: 'POST', body: JSON.stringify(b),
            headers: {'Content-Type': 'application/json', 'X-Audios': '1'}} : {})).json()""", cuerpo)

    def test_se_avisa_y_se_pregunta(self):
        pg = self.pagina(1280, 800)
        self.api(pg, {"excluidas": ["Privada"]})
        self.assertEqual(self.leer_mcp(), ["Comité"])
        self.assertEqual(pg.locator("#avisoOculta").count(), 0)
        os.rename(os.path.join(self.srv.root, "Privada"), os.path.join(self.srv.root, "Personas"))
        self.assertEqual(self.leer_mcp(), ["Comité"])
        pg.reload(wait_until="networkidle")
        pg.wait_for_selector("#avisoOculta", timeout=15000)
        self.assertIn("«Privada», que ocultaste a los asistentes de IA, ya no está en su sitio",
                      pg.inner_text("#avisoOculta"))
        self.captura(pg, "oculta_hoy")
        pg.wait_for_selector("#tree .trow.folder[data-folder='Personas']", timeout=15000)
        pg.click("#avisoOculta a")
        pg.wait_for_selector("#modal [data-mcp-revisado]", timeout=8000)
        pg.click("[data-mcp-revisado]")
        sobre = pg.locator("#modalSobre .dialog")
        sobre.wait_for(timeout=5000)
        self.captura(pg, "oculta_revisar")
        self.assertIn("van a poder leer lo que hay en «Personas»", sobre.inner_text())
        sobre.locator("[data-m='no']").click()
        pg.wait_for_timeout(500)
        self.assertEqual(self.leer_mcp(), ["Comité"])
        self.assertEqual([f["nombre"] for f in self.api(pg)["faltan"]], ["Privada"])
        pg.click("[data-mcp-revisado]")
        pg.click("#modalSobre [data-m='ok']")
        pg.wait_for_selector("[data-mcp-revisado]", state="detached", timeout=8000)
        self.assertEqual(self.leer_mcp(), ["Comité", "Despido"])
        self.sin_errores()

    def leer_mcp(self):
        """Los títulos que ve un asistente ahora mismo, por el servidor MCP de verdad."""
        lineas = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "prueba", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "list_meetings", "arguments": {}}}]
        r = subprocess.run([sys.executable, os.path.join(self.srv.root, "_app", "mcp_tenca.py"), "--datos",
                            self.srv.datos], input="".join(json.dumps(x) + "\n" for x in lineas), timeout=60,
                           capture_output=True, text=True, encoding="utf-8", cwd=self.srv.tmp)
        res = [json.loads(x) for x in r.stdout.splitlines() if x.strip()]
        texto = next(x for x in res if x.get("id") == 2)["result"]["content"][0]["text"]
        return sorted(m["title"] for m in json.loads(texto)["meetings"])


class BuscarYTituloTests(UsuariosBase):
    """El nombre que se le pone es el título, y pulsar una frase encontrada lleva a la frase."""

    @classmethod
    def preparar(cls, root):
        now = datetime.now()
        cls.base = reunion(root, "Vecinos", now - timedelta(hours=1), "Junta de vecinos", 5,
                           resumen="# Resumen\n\nSe habló del ascensor.\n")
        con_texto(cls.base)
        with open(cls.base + ".md", "w", encoding="utf-8") as f:
            f.write("---\nestado: hecho\n---\nLlamar al fontanero.\n")

    def test_el_nombre_es_el_titulo(self):
        pg = self.pagina(1280, 800)
        self.abrir(pg, rel_de(self.srv.root, self.base))
        self.captura(pg, "titulo")
        self.assertEqual(pg.evaluate("document.querySelector('#pTitleTxt').dataset.ph"), "Junta de vecinos")
        self.assertIn(str(datetime.now().year), pg.inner_text(".pmeta"))  # la fecha sigue debajo

    def test_pulsar_una_frase_encontrada(self):
        pg = self.pagina(1280, 800)
        for busca, donde, sel in (("proveedor", "tx", "#txBody .s.cur"), ("ascensor", "sum", "#aSum"),
                                  ("fontanero", "notes", "#aNotes")):
            with self.subTest(busca):
                pg.evaluate("q => location.hash = '#/s/' + encodeURIComponent(q)", busca)
                pg.locator("#sRes .hit").first.click()
                pg.wait_for_selector("#aTabs [data-tab].on", timeout=15000)
                pg.wait_for_function("([s, t]) => document.querySelector(s)?.innerText.includes(t)", arg=[sel, busca],
                                     timeout=8000)
                self.assertEqual(pg.evaluate(VISTA)["marcada"], donde)
        # desde el título del resultado, como siempre: el resumen
        pg.evaluate("location.hash = '#/s/proveedor'")
        pg.locator("#sRes .sres > .h").first.click()
        pg.wait_for_selector("#aTabs [data-tab='sum'].on", timeout=15000)
        self.sin_errores()
