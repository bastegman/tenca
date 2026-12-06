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
from datetime import datetime, timedelta

from support import wav_bytes
from test_ui_hoy import Base, reunion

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

    def test_el_detalle_es_el_de_su_error(self):
        """Dos 500 seguidos: el aviso del primero lleva su «Detalle», no el del último que llegó."""
        pg = self.pagina()
        pg.evaluate("""() => { const uno = errorInterno(500, { error: 'detalle del primero' });
            errorInterno(500, { error: 'detalle del segundo' });
            Promise.reject(uno); }""")  # sin catch: lo cuenta el aviso de unhandledrejection
        f = pg.locator("#toasts .toast.err", has_text="Algo ha fallado dentro de")
        f.wait_for(timeout=5000)
        self.assertIn("detalle del primero", f.locator(".toast-tec").text_content())
        # y quien pasa el error al aviso (toast(err, 'err')), igual
        pg.evaluate("""() => { const suyo = errorInterno(500, { error: 'el suyo' });
            errorInterno(500, { error: 'otro posterior' }); toast(suyo, 'err'); }""")
        self.assertIn("el suyo", pg.locator("#toasts .toast.err").last.locator(".toast-tec").text_content())
        self.errores = [e for e in self.errores if "Algo ha fallado dentro de" not in e]  # (el rechazo sin catch)
        self.sin_errores()

    def test_avisos_de_la_cola_con_el_texto_y_la_hora_de_ahora(self):
        pg = self.pagina()
        pg.evaluate("sessionStorage.removeItem('tenca.avisos')")
        # un aviso que no caduca y vuelve más tarde (el disco en otra grabación): arriba, con la hora nueva, sin sumar
        pg.evaluate("toast('Disco de prueba', 'err', null, true); toast('Otro de prueba', 'err')")
        t1 = pg.evaluate("avisosLista().find(a => a.html === 'Disco de prueba').t")
        pg.locator("#toasts .toast.keep", has_text="Disco de prueba").click()
        time.sleep(1.1)
        pg.evaluate("toast('Disco de prueba', 'err', null, true)")
        lista = pg.evaluate("avisosLista().map(a => [a.html, a.n || 1, a.t])")
        self.assertEqual([x[:2] for x in lista], [["Otro de prueba", 1], ["Disco de prueba", 1]])
        self.assertGreater(lista[-1][2], t1 + 1000)
        # al recargar se vuelve a anunciar, pero es el mismo: ni sube ni cambia de hora
        pg.reload(wait_until="networkidle")
        pg.wait_for_selector("#main h1:has-text('Hoy')", timeout=15000)
        pg.evaluate("toast('Otro más de prueba', 'err'); toast('Disco de prueba', 'err', null, true)")
        lista2 = pg.evaluate("avisosLista().map(a => [a.html, a.t])")
        self.assertEqual(lista2[1], [lista[-1][0], lista[-1][2]])
        # un corte de grabación que cambia («Intentando seguir…» → lo que pasó): en «Avisos», el texto de ahora
        corte = {"id": "c-prueba", "tipo": "cortada", "nombre": "Comité", "a_las": "10:00",
                 "motivo": "el micrófono se ha desconectado", "sigue": True}

        def status(route):
            r = route.fetch()
            j = r.json()
            j["cortes"] = [corte]
            route.fulfill(response=r, body=json.dumps(j))
        pg.route("**/api/rec/status*", status)
        self.addCleanup(pg.unroute_all, behavior="ignoreErrors")
        t = pg.locator("#toasts .toast.keep", has_text="Intentando seguir")
        t.wait_for(timeout=10000)
        corte.update(sigue=False, error="no hay espacio")
        pg.locator("#toasts .toast.keep", has_text="No se siguió grabando").wait_for(timeout=10000)
        textos = [h for h, _ in pg.evaluate("avisosLista().map(a => [a.html, a.t])") if "Comité" in h]
        self.assertEqual(len(textos), 1, textos)
        self.assertIn("No se siguió grabando", textos[0])
        pg.evaluate("localStorage.removeItem('tenca.cortes.vistos')")
        self.sin_errores()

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


class InterfazTests(Base):
    @classmethod
    def preparar(cls, root):
        now = datetime.now().replace(microsecond=0)
        cls.rel = os.path.relpath(reunion(root, "Proyecto", now - timedelta(days=1), "Comité", 1) + ".wav",
                                  root).replace(os.sep, "/")
        reunion(root, os.path.join("Orden", "Alfa"), now - timedelta(days=2), "Dentro", 1)
        os.makedirs(os.path.join(root, "Orden", "Beta"))
        with open(os.path.join(root, "Apuntes sueltos.txt"), "w", encoding="utf-8") as f:
            f.write("Notas.\n")

    def test_espacio_en_un_boton_lo_pulsa(self):
        pg = self.pagina()
        pg.evaluate("p => { location.hash = '#/a/' + encodeURIComponent(p); }", self.rel)
        pg.wait_for_selector("#aHead [data-act='mas']", timeout=15000)
        pg.focus("#btnJobs")
        pg.keyboard.press(" ")
        pg.wait_for_selector("#jobsPanel:not(.hidden)", timeout=3000)  # el botón se pulsa
        self.assertFalse(pg.evaluate("!!S.playing"))  # y la reunión no suena
        # sin el foco en un botón, Espacio sigue poniéndola a sonar
        pg.keyboard.press("Escape")
        pg.evaluate("document.activeElement.blur()")
        pg.keyboard.press(" ")
        pg.wait_for_function("!!S.playing", timeout=5000)

    def test_sin_portapapeles_se_copia_a_mano(self):
        pg = self.pagina()
        ruta = '"C:\\Reuniones\\Comité de prueba.txt"'
        pg.evaluate("""() => { navigator.clipboard.writeText = () => Promise.reject(new Error('sin permiso'));
            document.execCommand = () => false; }""")
        pg.evaluate("t => copy(t, 'Ruta copiada')", ruta)
        pre = pg.locator("#modalSobre:not(.hidden) .copiar-a-mano")
        pre.wait_for(timeout=3000)
        self.assertEqual(pre.inner_text(), ruta)
        self.assertEqual(pg.evaluate("getSelection().toString()"), ruta)  # ya seleccionado: Ctrl+C y listo
        self.assertEqual(pg.evaluate("getComputedStyle(document.querySelector('.copiar-a-mano')).userSelect"), "all")
        self.assertEqual(pg.locator("#toasts .toast", has_text="No se pudo copiar").count(), 0)
        pg.evaluate("document.querySelector('.copiar-a-mano').dispatchEvent(new Event('copy', { bubbles: true }))")
        pg.wait_for_selector("#modalSobre.hidden", state="attached", timeout=3000)
        pg.locator("#toasts .toast", has_text="Ruta copiada").wait_for(timeout=3000)
        # «Cerrar» también la cierra; y con el portapapeles de antes del navegador, sin diálogo
        pg.evaluate("t => copy(t, 'Ruta copiada')", ruta)
        pg.click("#modalSobre [data-m='ok']")
        pg.wait_for_selector("#modalSobre.hidden", state="attached", timeout=3000)
        pg.evaluate("() => { document.execCommand = () => true; }")
        pg.evaluate("t => copy(t, 'Otra copiada')", ruta)
        pg.locator("#toasts .toast", has_text="Otra copiada").wait_for(timeout=3000)
        self.assertTrue(pg.evaluate("document.querySelector('#modalSobre').classList.contains('hidden')"))
        self.sin_errores()

    def test_buscando_documentos_con_la_cabecera_de_carpetas(self):
        pg = self.pagina()
        pg.evaluate("S.arbolDocs = false; renderTree()")
        self.assertEqual(pg.locator("#tree [data-doc]").count(), 0)
        pg.fill("#filter", "Apuntes")
        pg.wait_for_selector("#tree [data-doc]", timeout=3000)
        self.assertEqual(pg.locator("#tree .tsec-carp").count(), 1)
        pg.fill("#filter", "")
        self.sin_errores()

    def test_soltar_detras_de_una_hermana_desplegada(self):
        pg = self.pagina()
        pg.evaluate("S.exp.add('Orden'); S.exp.add('Orden/Alfa'); renderTree()")
        pg.wait_for_selector("#tree .tkids.open [data-audio]", timeout=5000)
        encima = """abierta => {
            if (!abierta) { S.exp.delete('Orden/Alfa'); renderTree(); }
            const dt = new DataTransfer(), q = p => document.querySelector(`#tree [data-folder='${p}']`);
            q('Orden/Beta').dispatchEvent(new DragEvent('dragstart', { bubbles: true, dataTransfer: dt }));
            const a = q('Orden/Alfa'), r = a.getBoundingClientRect();
            a.dispatchEvent(new DragEvent('dragover', { bubbles: true, cancelable: true, dataTransfer: dt,
                clientX: r.left + 20, clientY: r.bottom - 2 }));
            const kids = a.nextElementSibling;
            const out = [a.classList.contains('ins-despues'), kids.classList.contains('ins-despues'),
                Math.round(kids.getBoundingClientRect().bottom)];
            document.dispatchEvent(new DragEvent('dragend', { bubbles: true }));
            return out;
        }"""
        despues_fila, despues_bloque, fondo = pg.evaluate(encima, True)
        # desplegada: la línea al final de su bloque (donde cae), no bajo su fila
        self.assertEqual((despues_fila, despues_bloque), (False, True))
        self.assertGreater(fondo, pg.evaluate("document.querySelector(\"#tree [data-folder='Orden/Alfa']\")"
                                              ".getBoundingClientRect().bottom") + 10)
        # plegada: bajo su fila, como siempre
        self.assertEqual(pg.evaluate(encima, False)[:2], [True, False])
        self.sin_errores()


if __name__ == "__main__":
    unittest.main()
