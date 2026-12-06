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

from support import wav_bytes
from test_ui_hoy import Base

AVISOS = "avisosLista().map(a => [a.html, a.n || 1])"
TECNICO = "'NoneType' object has no attribute 'get'"
WAV = wav_bytes(1.0, rate=16000, channels=1)


class AvisosTests(Base):
    ENV = {"CHULETA_PRUEBAS_RED_MOVIL": "127.0.0.1"}  # recibir del móvil sin wifi de verdad (como test_ui_movil)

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

    def quinientos(self, pg, *patrones):
        for p in patrones:
            pg.route(p, lambda r: r.fulfill(status=500, content_type="application/json",
                                            body=json.dumps({"error": TECNICO})))
        self.addCleanup(pg.unroute_all, behavior="ignoreErrors")

    def detalle(self, loc):
        """La frase del 500 y, al desplegar «Detalle», el texto técnico."""
        loc.wait_for(timeout=10000)
        self.assertIn("Algo ha fallado dentro de", loc.inner_text())
        self.assertNotIn("NoneType", loc.inner_text())
        loc.locator("summary:has-text('Detalle')").click()
        self.assertIn(TECNICO, loc.locator(".toast-tec").inner_text())

    def test_un_500_fuera_de_un_aviso_lleva_su_detalle(self):
        # «Ahora» de Hoy
        pg = self.pagina()
        self.quinientos(pg, "**/api/hoy*")
        pg.reload(wait_until="networkidle")
        self.detalle(pg.locator(".hoy-ahora", has_text="Algo ha fallado"))
        # la tarjeta de grabar: el plan, y el aviso de dispositivos (su title)
        pg = self.pagina()
        self.quinientos(pg, "**/api/grabar/plan", "**/api/rec/devices")
        pg.evaluate("openRec()")
        self.detalle(pg.locator("#grFilas .notice"))
        pg.keyboard.press("Escape")
        pg.unroute("**/api/grabar/plan")
        pg.evaluate("openRec()")
        aviso = pg.locator("#modal .gr-aviso", has_text="lista de micrófonos")
        aviso.wait_for(timeout=10000)
        self.assertIn(TECNICO, aviso.get_attribute("title"))
        pg.keyboard.press("Escape")
        # la tarjeta de subir: el audio que no se ha podido subir
        self.quinientos(pg, "**/api/subir*")
        pg.evaluate("b => abrirSubir([new File([new Uint8Array(b)], 'b.wav', { type: 'audio/wav' })])", list(WAV))
        pg.wait_for_selector(".dialog.sb #rGo:not([disabled])", timeout=10000)
        pg.click("#rGo")
        self.detalle(pg.locator("#sbError:not(.hidden)"))
        pg.keyboard.press("Escape")
        # recibir del móvil: el código que no se ha podido abrir
        self.quinientos(pg, "**/api/movil/abrir")
        pg.evaluate("() => abrirSubir(null, {movil: true})")
        pg.wait_for_selector(".dialog.mvd #rGo:not([disabled])", timeout=10000)
        pg.click("#rGo")
        self.detalle(pg.locator(".dialog.mvd #sbError:not(.hidden)"))
        self.sin_errores(permitidas=("/api/hoy", "/api/grabar/plan", "/api/rec/devices", "/api/subir",
                                     "/api/movil/abrir"))


if __name__ == "__main__":
    unittest.main()
