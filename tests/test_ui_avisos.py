# -*- coding: utf-8 -*-
"""Avisos, errores, diálogos, atajos y carpetas en un navegador real (Playwright + Chromium), con la app de verdad.

- «Ajustes dañados» se anuncia en cada carga, pero en «Avisos» de la Cola sale una vez (no «2 veces»).
- «Tenca no responde» de una acción con el servidor contestando se va solo; si el servidor dejó de contestar, al
  volver no desaparece antes de poder leerlo; «Tenca sigue sin responder…» (de «Reabrir») se va al volver.
Se salta sin Playwright.
"""
import json
import os
import time
import unittest

from test_ui_hoy import Base

AVISOS = "avisosLista().map(a => [a.html, a.n || 1])"


class AvisosTests(Base):
    @classmethod
    def preparar(cls, root):
        os.makedirs(os.path.join(root, "Proyecto"), exist_ok=True)

    def roto(self, pg):
        """/api/config dice que settings.json estaba dañado (lo que manda el servidor al no poder leerlo)."""
        def config(route):
            r = route.fetch()
            j = r.json()
            j["settings_broken"] = {"copia": "settings.json.roto-prueba", "recuperado": []}
            route.fulfill(response=r, body=json.dumps(j))
        pg.route("**/api/config", config)
        self.addCleanup(pg.unroute_all, behavior="ignoreErrors")

    def test_ajustes_danados_una_vez_en_avisos(self):
        pg = self.pagina()
        self.roto(pg)
        pg.evaluate("sessionStorage.removeItem('tenca.avisos')")
        for _ in range(3):  # cada carga lo vuelve a anunciar
            pg.reload(wait_until="networkidle")
            pg.wait_for_selector("#main h1:has-text('Hoy')", timeout=15000)
            pg.locator("#toasts .toast.err", has_text="settings.json estaba dañado").wait_for(timeout=5000)
        lista = [x for x in pg.evaluate(AVISOS) if "settings.json estaba dañado" in x[0]]
        self.assertEqual([n for _, n in lista], [1], lista)
        self.sin_errores()

    def test_no_responde_de_una_accion_con_el_servidor_contestando_se_va_solo(self):
        pg = self.pagina()
        pg.evaluate("toast(esc(APP_NAME + ' no responde'), 'err')")
        no = pg.locator("#toasts .toast.err", has_text="no responde")
        self.assertEqual(no.count(), 1)
        no.wait_for(state="detached", timeout=12000)  # como un error que se va solo (9 s), no hasta la ✕
        self.sin_errores()

    def test_al_volver_el_servidor_los_de_no_responde(self):
        pg = self.pagina()
        pg.route("**/api/rec/status*", lambda r: r.abort())
        # «Reabrir» con el servidor caído: «sigue sin responder…», que no caduca
        pg.wait_for_selector("[data-franja='latido'] [data-franja-act='reabrir']", timeout=15000)
        pg.click("[data-franja='latido'] [data-franja-act='reabrir']")
        sigue = pg.locator("#toasts .toast", has_text="sigue sin responder")
        sigue.wait_for(timeout=8000)
        # y el «no responde» de una acción, justo antes de volver
        pg.evaluate("toast(esc(APP_NAME + ' no responde'), 'err')")
        no = pg.locator("#toasts .toast.err", has_text="no responde").filter(has_not_text="sigue")
        self.assertEqual(no.count(), 1)
        pg.unroute("**/api/rec/status*")
        pg.wait_for_selector("[data-franja='latido']", state="detached", timeout=10000)
        t0 = time.time()
        self.assertEqual(no.count(), 1)  # recién salido: no se va antes de poder leerlo
        no.wait_for(state="detached", timeout=10000)
        sigue.wait_for(state="detached", timeout=10000)  # el servidor ha vuelto: ya no es verdad
        self.assertLess(time.time() - t0, 9)
        self.sin_errores(permitidas=("/api/rec/status",))


if __name__ == "__main__":
    unittest.main()
