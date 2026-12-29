# -*- coding: utf-8 -*-
"""Lo que se les atragantó a quienes abrieron Tenca por primera vez (29/12/2026), en un navegador real (Playwright +
Chromium) con la app de verdad. Se salta sin Playwright."""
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
