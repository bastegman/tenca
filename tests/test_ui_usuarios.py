# -*- coding: utf-8 -*-
"""Lo que se les atragantó a quienes abrieron Tenca por primera vez (29/12/2026), en un navegador real (Playwright +
Chromium) con la app de verdad. Se salta sin Playwright."""
import json
import os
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
        cls.bases = [reunion(root, "Junta", datetime.now() - timedelta(hours=k + 1), f"Junta {k}", 5) for k in range(3)]

    def transcribiendo(self, pg, k):
        """La página de la reunión k, con su transcripción en marcha; termina con acabar()."""
        base = self.bases[k]
        rel = rel_de(self.srv.root, base)
        job = {"id": f"t{k}", "path": rel, "name": "a.wav", "preset": "rapido", "engine": "local", "status": "running",
               "progress": 0.4, "stage": "Transcribiendo", "error": None, "kind": "transcribe", "created": 1,
               "elapsed": 3}
        pg.route("**/api/jobs", lambda r: r.fulfill(json={"jobs": [job], "movimientos": []}))
        self.addCleanup(pg.unroute_all, behavior="ignoreErrors")
        self.abrir(pg, rel)
        pg.wait_for_function("document.querySelector('#aJob').innerText.includes('Transcribiendo')", timeout=15000)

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
