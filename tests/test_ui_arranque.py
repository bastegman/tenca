# -*- coding: utf-8 -*-
"""Empezar fácil, en un navegador real (Playwright + Chromium) con la app de verdad:

- Instalación nueva: Inicio dice que ya se puede grabar en «Solo en este PC», sin elegir nada, y pregunta antes de
  descargar los modelos de este PC (con su tamaño; con el sí, se ve su %, y al recargar los retoma). Tras la primera
  reunión, una tarjeta que no bloquea propone resumir con IA y dice qué sale del PC; «Seguir solo en este PC» la quita
  para siempre y «Ver las opciones» abre el asistente.
  A quien ya eligió (o tiene otra opción guardada) no le sale nada de esto.
- Proyectos, workstreams y destinos: en una instalación nueva no se ven (tarjeta de grabar, Ajustes) hasta el primer
  proyecto, y desde entonces sí aunque se borre. Ajustes › Proyectos tiene «Mostrar proyectos y destinos»: encendido
  de serie para quien ya los usa y, apagado, los esconde (también en Hoy) sin cambiar lo guardado.
Capturas en NOTAS_ARTEFACTOS (ui-smoke.yml las sube). Se salta sin Playwright.
"""
import json
import os
import re
import sys
import unittest
from datetime import datetime, timedelta

from support import nuevo_contexto
from test_ui_hoy import Base, reunion

PC = re.compile(r"\b(PC|Mac)\b")  # en macOS la interfaz dice «Mac» donde Windows dice «PC» (app.js txtPlat)


def ajustes_de(srv):
    with open(os.path.join(srv.datos, "settings.json"), encoding="utf-8") as f:
        return json.load(f)


class ArranqueBase(Base):
    def pagina_nueva(self, ancho=1280, alto=800):
        return self.pagina(ancho, alto, elegido=False)

    def captura(self, pg, nombre):
        if self.art:
            os.makedirs(self.art, exist_ok=True)
            pg.screenshot(path=os.path.join(self.art, f"arranque_{nombre}.png"), full_page=True)


class NuevaConDescargaTests(ArranqueBase):
    """Instalación nueva con la descarga de serie encendida (la de la app; las pruebas la apagan en support.py). La
    descarga no llega al servidor: /api/modelos y /api/modelos/descargar van simulados."""
    ENV = {"CHULETA_PRUEBAS_SIN_DESCARGA_AUTO": ""}

    def test_lista_para_grabar_sin_elegir_y_pregunta_antes_de_descargar(self):
        pedidas, estado = [], {"bajando": False}

        def modelos(route):
            b = estado["bajando"]
            ms = [{"model": m, "ready": False, "downloading": b, "size_mb": t, "total_mb": t,
                   "done_mb": t * 0.23 if b else 0, "frac": 0.23 if b else None, "eta_s": 150 if b else None}
                  for m, t in (("medium", 1530), ("small", 486))]
            route.fulfill(json={"modelos": ms})

        def descargar(route):
            pedidas.append(json.loads(route.request.post_data or "{}").get("model"))
            estado["bajando"] = True
            modelos(route)

        # las rutas, antes de cargar: Inicio pide el estado de los modelos nada más pintarse
        ctx = nuevo_contexto(self.browser, bypass_csp=True, viewport={"width": 1280, "height": 800})
        self.addCleanup(ctx.close)
        pg = ctx.new_page()
        errores = []
        pg.on("pageerror", lambda e: errores.append(str(e)))
        pg.route("**/api/modelos/descargar", descargar)
        pg.route(re.compile(r".*/api/modelos(\?.*)?$"), modelos)
        pg.goto(f"{self.srv.base}/?t={self.srv.token}", wait_until="load")
        pg.wait_for_selector("#main h1:has-text('Hoy')", timeout=15000)
        card = pg.locator(".arranque[data-arranque='nueva']")
        card.wait_for(timeout=5000)
        txt = card.inner_text()
        self.assertIn("Ya puedes grabar", txt)
        self.assertRegex(txt, r"transcribe en este (PC|Mac) y no sale nada de él")
        # nada que elegir para empezar: ni «Configurar Tenca» como botón principal ni la tarjeta de bienvenida de antes
        self.assertEqual(pg.locator(".welcome:not(.arranque)").count(), 0)
        # 2 GB no se bajan sin preguntar: el tamaño, a la vista, y la opción de elegir otra cosa
        pg.wait_for_selector("[data-arr-pregunta]", timeout=10000)
        pg.wait_for_timeout(800)
        self.assertEqual(pedidas, [])
        self.assertIn("2,0 GB", pg.inner_text("[data-arr-pregunta]"))
        self.assertEqual(card.locator("button:visible").all_inner_texts(), ["Descargar (2,0 GB)", "Elegir otra cosa"])
        self.captura(pg, "nueva_pregunta")
        card.locator("button:has-text('Elegir otra cosa')").click()
        pg.wait_for_selector("#modal:not(.hidden) .dialog.wz", timeout=5000)
        pg.keyboard.press("Escape")
        pg.wait_for_selector("#modal .dialog.wz", state="detached", timeout=5000)
        self.assertEqual(pedidas, [])
        pg.reload(wait_until="load")  # sin contestar, tampoco al volver
        pg.wait_for_selector("[data-arr-pregunta]", timeout=15000)
        pg.wait_for_timeout(800)
        self.assertEqual(pedidas, [])
        # con el sí, los dos modelos de este PC, una vez, con su %
        card.locator("[data-arr='bajar']").click()
        pg.wait_for_function("() => /23 %/.test(document.querySelector('[data-arr-desc]')?.textContent || '')",
                             timeout=10000)
        self.assertEqual(sorted(pedidas), ["medium", "small"])
        desc = pg.inner_text("[data-arr-desc]")
        self.assertIn("descargando el modelo", desc)
        self.assertIn("Puedes grabar ya", desc)
        self.assertEqual(pg.get_attribute("[data-arr-desc] .pbar", "aria-valuenow"), "23")
        self.captura(pg, "nueva_descargando")
        # «Grabar» está a mano y abre la tarjeta (sin pasar por el asistente)
        pg.click(".hoy-vacio [data-act='hoy-tarjeta']")
        pg.wait_for_selector("#modal:not(.hidden) .dialog.gr", timeout=5000)
        pg.keyboard.press("Escape")
        # al repintar Inicio no se vuelve a pedir
        pg.evaluate("async () => { await window.__modulos; refreshView(); }")
        pg.wait_for_timeout(500)
        self.assertEqual(sorted(pedidas), ["medium", "small"])
        # cerrada a medias: al volver sigue bajando sin preguntar otra vez
        estado["bajando"] = False
        del pedidas[:]
        pg.reload(wait_until="load")
        pg.wait_for_function("() => /23 %/.test(document.querySelector('[data-arr-desc]')?.textContent || '')",
                             timeout=15000)
        self.assertEqual(sorted(pedidas), ["medium", "small"])
        self.assertEqual(pg.locator("[data-arr-pregunta]").count(), 0)
        self.assertEqual(errores, [])


class NuevaTests(ArranqueBase):
    """Instalación nueva (descarga de serie apagada, como en todas las pruebas)."""

    def test_sin_descarga_en_las_pruebas_y_sin_proyectos(self):
        pedidas = []
        pg = self.pagina_nueva()
        pg.on("request", lambda r: pedidas.append(r.url) if "/api/modelos/descargar" in r.url else None)
        pg.wait_for_selector(".arranque[data-arranque='nueva'] [data-arr-desc]", timeout=5000)
        pg.wait_for_timeout(800)
        self.assertEqual(pedidas, [])
        self.assertNotIn("Preparando la transcripción en este", pg.inner_text("[data-arr-desc]"))  # ya sabe el estado
        # proyectos escondidos: ni en la tarjeta de grabar ni en Ajustes; el ajuste sigue «automático»
        self.assertTrue(pg.evaluate("document.documentElement.classList.contains('sin-proy')"))
        pg.click("#btnRec")
        pg.wait_for_selector("#modal:not(.hidden) .dialog.gr #grFilas .gr-fila", timeout=10000)
        self.assertFalse(pg.is_visible("label[for='grProy']"))
        self.assertFalse(pg.is_visible("#grProy"))
        self.captura(pg, "nueva_grabar")
        pg.keyboard.press("Escape")
        pg.click("#btnSettings")
        pg.click(".aj-nav [data-sec='proyectos']")
        pg.wait_for_selector("#ajMostrarProy", state="visible", timeout=5000)
        self.assertFalse(pg.is_checked("#ajMostrarProy"))
        self.assertFalse(pg.is_visible("#pjTabla"))
        self.assertFalse(pg.locator("fieldset:has(#pfOuts)").is_visible())
        self.captura(pg, "nueva_ajustes_proyectos")
        self.assertIsNone(self.srv.api("/api/config").get("mostrar_proyectos"))
        self.sin_errores()

    def test_quien_ya_eligio_no_ve_nada_nuevo(self):
        pg = self.pagina(1280, 800, elegido=True)
        pg.wait_for_selector(".hoy-vacio", timeout=5000)
        pg.wait_for_timeout(500)
        self.assertEqual(pg.locator(".arranque").count(), 0)
        self.sin_errores()


class PrimerProyectoTests(ArranqueBase):
    """Instalación nueva (servidor propio: el primer proyecto deja guardado «mostrar»)."""

    def test_el_primer_proyecto_los_ensena_y_se_quedan(self):
        pg = self.pagina_nueva()
        pg.wait_for_selector(".arranque", timeout=5000)
        self.assertTrue(pg.evaluate("document.documentElement.classList.contains('sin-proy')"))
        pg.evaluate("async () => { await window.__modulos;"
                    " await api('/api/vocab/save', { project: 'Cliente Uno', name: 'General', terms: 'Uno, Dos' }); }")
        self.addCleanup(lambda: self.srv.proc.poll() is None and pg.evaluate(
            "() => api('/api/vocab/delete', { id: 'Cliente Uno/Vocabulario/General.txt' }).catch(() => {})"))
        pg.reload(wait_until="load")
        pg.wait_for_selector("#main h1:has-text('Hoy')", timeout=15000)
        pg.wait_for_function("() => !document.documentElement.classList.contains('sin-proy')", timeout=10000)
        self.assertIs(self.srv.api("/api/config").get("mostrar_proyectos"), True)  # guardado al leer las listas
        pg.click("#btnRec")
        pg.wait_for_selector("#grProy", state="visible", timeout=10000)
        self.assertTrue(pg.is_visible("label[for='grProy']"))
        pg.keyboard.press("Escape")
        # borrado el proyecto, se siguen viendo (ya los ha usado)
        pg.evaluate("() => api('/api/vocab/delete', { id: 'Cliente Uno/Vocabulario/General.txt' })")
        pg.reload(wait_until="load")
        pg.wait_for_selector("#main h1:has-text('Hoy')", timeout=15000)
        pg.wait_for_timeout(800)
        self.assertFalse(pg.evaluate("document.documentElement.classList.contains('sin-proy')"))
        self.sin_errores()


class OtraOpcionGuardadaTests(ArranqueBase):
    """Ajustes con «Con tu cuenta de Claude» guardado y sin procElegido (otro navegador o datos borrados): ni la tarjeta
    de instalación nueva ni la de después."""
    AJUSTES = {"procesado": "agente"}

    def test_sin_tarjetas_de_arranque(self):
        pg = self.pagina_nueva()
        pg.wait_for_selector(".hoy-vacio", timeout=5000)
        pg.wait_for_timeout(500)
        self.assertEqual(pg.locator(".arranque").count(), 0)


class PrimeraReunionTests(ArranqueBase):
    """Instalación nueva con una reunión ya grabada: la propuesta de resumir con IA, que no bloquea."""

    @classmethod
    def preparar(cls, root):
        reunion(root, "", datetime.now().replace(microsecond=0) - timedelta(hours=1), "Mi primera reunión", 12,
                {"titulo": "Mi primera reunión"}, txt=True)

    def test_propone_resumir_y_dice_que_sale_del_pc(self):
        pg = self.pagina_nueva()
        card = pg.locator(".arranque[data-arranque='despues']")
        card.wait_for(timeout=5000)
        txt = card.inner_text()
        self.assertIn("¿Quieres resúmenes con IA?", txt)
        self.assertRegex(txt, r"Hasta ahora todo se ha quedado en este (PC|Mac)")
        self.assertRegex(txt, r"el texto tiene que salir del (PC|Mac)")
        self.assertIn("a Claude solo le llega el texto", txt)
        self.assertIn("el audio y el texto van al servicio que elijas", txt)
        # la tarjeta de bienvenida de antes (welcomeCard, «Antes de tu primera reunión…») no sale encima ni debajo
        self.assertEqual(pg.locator(".welcome:not(.arranque)").count(), 0)
        self.assertNotIn("Antes de tu primera reunión", pg.inner_text("#main"))
        # no bloquea: la reunión se abre y se ve con la tarjeta en Inicio
        self.assertFalse(pg.is_visible("#modal:not(.hidden)"))
        self.captura(pg, "primera_reunion")
        # «Ver las opciones» abre el asistente; cerrarlo deja la tarjeta
        card.locator("[data-act='cfg-abrir']").click()
        pg.wait_for_selector("#modal:not(.hidden) .dialog.wz", timeout=5000)
        pg.keyboard.press("Escape")
        pg.wait_for_selector("#modal .dialog.wz", state="detached", timeout=5000)
        self.assertEqual(card.count(), 1)
        # «Seguir solo en este PC»: se va y no vuelve
        card.locator("[data-arr='seguir']").click()
        pg.wait_for_selector(".arranque", state="detached", timeout=5000)
        self.assertEqual(pg.evaluate("localStorage.getItem('procElegido')"), "1")
        pg.reload(wait_until="load")
        pg.wait_for_selector("#main h1:has-text('Hoy')", timeout=15000)
        pg.wait_for_timeout(500)
        self.assertEqual(pg.locator(".arranque, .welcome").count(), 0)
        self.assertEqual(ajustes_de(self.srv).get("procesado"), "local")  # no cambia nada guardado
        self.sin_errores()


class ConProyectosTests(ArranqueBase):
    """Quien ya usa proyectos (como hasta ahora): se ven, el interruptor sale encendido y, apagado, se esconden."""

    @classmethod
    def preparar(cls, root):
        for proy, ws in (("Alfa", "General"), ("Beta", "General")):
            os.makedirs(os.path.join(root, proy, "Vocabulario"), exist_ok=True)
            with open(os.path.join(root, proy, "Vocabulario", ws + ".txt"), "w", encoding="utf-8") as f:
                f.write(f"{proy} {ws}, término\n")
        now = datetime.now().replace(second=0, microsecond=0)
        reunion(root, "Alfa", now - timedelta(days=1), "Comité", 30,
                {"proyecto": "Alfa", "workstream": "General", "titulo": "Comité"}, txt=True,
                resumen="## Resumen\nOk.\n")

    def test_se_ven_y_el_interruptor_los_esconde(self):
        pg = self.pagina(1280, 800, elegido=True)
        pg.wait_for_function("() => !document.documentElement.classList.contains('sin-proy')", timeout=10000)
        self.assertIs(self.srv.api("/api/config").get("mostrar_proyectos"), True)  # de serie, encendido (y guardado)
        pg.click("#btnRec")
        pg.wait_for_selector("#grProy", state="visible", timeout=10000)
        pg.keyboard.press("Escape")
        pg.click("#btnSettings")
        pg.click(".aj-nav [data-sec='proyectos']")
        pg.wait_for_selector("#ajMostrarProy", state="visible", timeout=5000)
        self.assertTrue(pg.is_checked("#ajMostrarProy"))
        self.assertTrue(pg.is_visible("#pjTabla"))
        self.assertTrue(pg.locator("fieldset:has(#pfOuts)").is_visible())
        self.addCleanup(lambda: self.srv.proc.poll() is None and pg.evaluate(
            "() => api('/api/settings', { mostrar_proyectos: true }).then(setConfig).catch(() => {})"))
        # apagado: se guarda al momento y se esconde todo, también en la tarjeta de grabar
        pg.uncheck("#ajMostrarProy")
        pg.wait_for_function("() => document.documentElement.classList.contains('sin-proy')", timeout=5000)
        pg.wait_for_function("() => S.config.mostrar_proyectos === false", timeout=5000)
        self.assertIs(ajustes_de(self.srv).get("mostrar_proyectos"), False)
        self.assertTrue(pg.is_visible("#ajMostrarProy"))  # el interruptor sigue a la vista para volver a encenderlo
        self.assertFalse(pg.is_visible("#pjTabla"))
        self.assertFalse(pg.locator("fieldset:has(#pfOuts)").is_visible())
        self.captura(pg, "proyectos_apagados_ajustes")
        pg.keyboard.press("Escape")
        pg.wait_for_selector("#modal.hidden", state="attached", timeout=5000)
        pg.click("#btnRec")
        pg.wait_for_selector("#modal:not(.hidden) .dialog.gr", timeout=5000)
        pg.wait_for_timeout(500)
        self.assertFalse(pg.is_visible("#grProy"))
        self.assertFalse(pg.is_visible("label[for='grProy']"))
        pg.keyboard.press("Escape")
        # las listas siguen ahí: solo se esconden
        self.assertEqual(len(self.srv.api("/api/vocab")["items"]), 2)
        # la tabla de Reuniones vuelve a «Carpeta» y la reunión no enseña su proyecto
        pg.goto(f"{self.srv.base}/?t={self.srv.token}#/r/", wait_until="load")
        pg.wait_for_selector(".db-table", timeout=10000)
        self.assertNotIn("Proyecto", pg.inner_text(".db-table thead"))
        # encendido otra vez: como estaba
        pg.evaluate("async () => { await window.__modulos;"
                    " setConfig(await api('/api/settings', { mostrar_proyectos: true })); refreshView(); }")
        pg.wait_for_function("() => !document.documentElement.classList.contains('sin-proy')", timeout=5000)
        pg.wait_for_function("() => /Proyecto/.test(document.querySelector('.db-table thead')?.textContent || '')",
                             timeout=5000)
        self.sin_errores()


class FaltaClaveTests(ArranqueBase):
    """«Con una API externa» guardado y sin clave: Inicio dice que falta la clave y abre el asistente (welcomeCard)."""
    AJUSTES = {"procesado": "api"}

    def test_falta_la_clave(self):
        pg = self.pagina()
        card = pg.locator(".card.welcome:not(.arranque)")
        card.wait_for(timeout=5000)
        txt = card.inner_text()
        self.assertIn("Falta la clave de la API", txt)
        self.assertIn("Elegiste «Con una API externa», pero aún no hay clave", txt)
        self.assertNotIn("Bienvenido", txt)
        self.assertEqual(card.locator("[data-act='cfg-abrir']").count(), 1)
        self.assertEqual(pg.locator(".arranque").count(), 0)
        self.sin_errores()


class AvisoOutlookTests(ArranqueBase):
    """El aviso de una vez «Tenca lee tu calendario de Outlook…», con los ajustes que deja el arranque de la versión
    anterior (Outlook de serie y aviso pendiente): en Windows sale en Inicio; fuera de Windows no, porque allí el
    calendario de Outlook no se lee (la Agenda dice que solo se lee en Windows)."""
    AJUSTES = {"outlook_on": True, "outlook_de_serie": True, "aviso_outlook": True}

    def test_solo_donde_se_lee_outlook(self):
        pg = self.pagina()
        pg.wait_for_selector("#main .page.hoy", timeout=10000)
        pg.wait_for_timeout(500)
        windows = sys.platform == "win32"
        self.assertEqual(pg.locator("#avisoOutlook").count(), 1 if windows else 0)
        self.assertIs(self.srv.api("/api/config")["outlook_aviso"]["pendiente"], windows)
        self.sin_errores()


if __name__ == "__main__":
    unittest.main()
