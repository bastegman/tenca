# -*- coding: utf-8 -*-
"""Ventanas pequeñas en un navegador real (Playwright + Chromium), con la app de verdad.

La ventana de Windows ya no abre siempre a 1500×920: abre a una parte del monitor (con un mínimo de 900×600), y en un
portátil con el escalado al 150 % puede quedar en unos 800×560. A 1280×720, 1024×640 (aún con el lateral abierto),
900×600 y 800×560, en Hoy, Reuniones, una reunión (sus tres pestañas y el reproductor abajo), Calendario, la Cola, la
tarjeta de Grabar, el menú de «Subir audio» con su tarjeta y la del móvil, Ajustes (cada sección) y, al final, en una
llamada y grabando (el directo, con la cabecera más llena: «Tomar Notas», «Parar · 0:30:01» y «EN VIVO»):
- la página no tiene scroll horizontal (ni la ventana ni el contenido);
- ningún botón, campo o título visible se sale de la ventana ni queda cortado por su caja (lo que está más abajo en una
  zona con scroll cuenta como alcanzable);
- ningún texto de botón se sale del botón, y nada de la cabecera se parte en dos líneas;
- los diálogos caben en la ventana (lo que no cabe va con scroll dentro).
Capturas en NOTAS_ARTEFACTOS (ui-smoke.yml las sube). Se salta sin Playwright.
"""
import json
import os
import unittest
from datetime import datetime, timedelta

from support import nuevo_contexto
from test_ui_hoy import Servidor, reunion, wav

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - sin Playwright el test se salta
    sync_playwright = None

TAMANOS = ((1280, 720), (1024, 640), (900, 600), (800, 560))
LARGO = "Comité de seguimiento del proyecto con un nombre bastante largo para ver cómo se corta"

# Lo que se mide en cada vista (JavaScript; `raiz` acota la búsqueda a un selector, o toda la página con null)
MEDIR = r"""
(raiz) => {
  const de = document.documentElement, W = de.clientWidth, H = de.clientHeight;
  const visible = el => {
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    const cs = getComputedStyle(el);
    return cs.visibility !== 'hidden' && +cs.opacity > 0;
  };
  const nombre = el => {
    const c = typeof el.className === 'string' && el.className.trim()
      ? '.' + el.className.trim().split(/\s+/).join('.') : '';
    const t = (el.innerText || el.value || el.getAttribute('aria-label') || el.title || '').trim().replace(/\s+/g, ' ');
    return (el.id ? '#' + el.id : el.tagName.toLowerCase() + c) + ' «' + t.slice(0, 40) + '»';
  };
  const base = raiz ? document.querySelector(raiz) : document;
  const cortados = [], desbordan = [], scrollx = [], dialogos = [];
  if (!base) return { error: 'no está ' + raiz };
  const sel = 'button, a[href], [data-go], [data-act], input:not([type=hidden]), select, textarea, [role=button], ' +
              '[role=menuitem], [role=tab], h1, h2, h3, .btn, .chip';
  for (const el of base.querySelectorAll(sel)) {
    if (!visible(el)) continue;
    const r = el.getBoundingClientRect();
    // [x0, x1] y [y0, y1]: dónde puede llegar a verse (una caja con scroll lo trae a su sitio, si cabe en ella)
    let x0 = r.left, x1 = r.right, y0 = r.top, y1 = r.bottom, motivo = null;
    let fijo = getComputedStyle(el).position === 'fixed';
    for (let p = el.parentElement; p && p !== document.body && p !== de && !fijo && !motivo; p = p.parentElement) {
      const cs = getComputedStyle(p), pr = p.getBoundingClientRect();
      for (const [ov, a0, a1, b0, b1, tam, cli, eje] of [
          [cs.overflowX, x0, x1, pr.left, pr.right, r.width, p.clientWidth, 'x'],
          [cs.overflowY, y0, y1, pr.top, pr.bottom, r.height, p.clientHeight, 'y']]) {
        if (ov === 'visible' || motivo) continue;
        if (ov === 'auto' || ov === 'scroll') {
          if (tam > cli + 2) motivo = 'más grande que su caja con scroll ' + nombre(p) + ' (' + eje + ')';
          else if (eje === 'x') { x0 = b0; x1 = b1; } else { y0 = b0; y1 = b1; }
        } else if (a0 < b0 - 1 || a1 > b1 + 1) motivo = 'cortado por ' + nombre(p) + ' (' + eje + ')';
      }
      if (cs.position === 'fixed') fijo = true;
    }
    if (!motivo && (x0 < -1 || x1 > W + 1))
      motivo = 'fuera de la ventana (x ' + Math.round(x0) + '–' + Math.round(x1) + ' de ' + W + ')';
    if (!motivo && (y0 < -1 || y1 > H + 1))
      motivo = 'fuera de la ventana (y ' + Math.round(y0) + '–' + Math.round(y1) + ' de ' + H + ')';
    if (motivo) cortados.push(nombre(el) + ': ' + motivo);
    if ((el.tagName === 'BUTTON' || el.classList.contains('btn')) && getComputedStyle(el).textOverflow !== 'ellipsis'
        && (el.scrollWidth > el.clientWidth + 2 || el.scrollHeight > el.clientHeight + 2))
      desbordan.push(nombre(el) + ': ' + el.scrollWidth + '×' + el.scrollHeight + ' > ' + el.clientWidth + '×'
                     + el.clientHeight);
  }
  // la cabecera, en una línea: ningún texto suyo (un botón, «EN VIVO», «Ctrl K») partido en dos
  const partidos = [];
  for (const el of document.querySelectorAll('.topbar *')) {
    if (!visible(el)) continue;
    for (const n of el.childNodes) {
      if (n.nodeType !== 3 || !n.textContent.trim()) continue;
      const rg = document.createRange();
      rg.selectNodeContents(n);
      const tops = new Set([...rg.getClientRects()].filter(q => q.width > 0).map(q => Math.round(q.top)));
      if (tops.size > 1) partidos.push(nombre(el) + ': en ' + tops.size + ' líneas');
    }
  }
  const todos = raiz ? [base, ...base.querySelectorAll('*')] : [de, ...document.querySelectorAll('body *')];
  for (const el of todos) {
    if (el === de || !visible(el)) continue;
    const ox = getComputedStyle(el).overflowX;
    if ((ox === 'auto' || ox === 'scroll') && el.scrollWidth > el.clientWidth + 1 && !el.closest('[data-scroll-x]'))
      scrollx.push(nombre(el) + ': ' + el.scrollWidth + ' > ' + el.clientWidth);
  }
  for (const d of document.querySelectorAll('#modal:not(.hidden) .dialog, .sb-menu, .popover:not(.hidden)')) {
    if (!visible(d)) continue;
    const r = d.getBoundingClientRect();
    if (r.top < -1 || r.bottom > H + 1 || r.left < -1 || r.right > W + 1)
      dialogos.push(nombre(d) + ': ' + [r.left, r.top, r.right, r.bottom].map(Math.round).join(',') + ' en ' + W
                    + '×' + H);
  }
  const main = document.querySelector('#main');
  return { sw: de.scrollWidth, cw: W, msw: main ? main.scrollWidth : 0, mcw: main ? main.clientWidth : 0,
           cortados, desbordan, scrollx, dialogos, partidos,
           barra: [...document.querySelectorAll('.topbar > *')].filter(visible).map(e => {
             const q = e.getBoundingClientRect();
             return nombre(e).split(' «')[0] + ' ' + [q.left, q.top, q.width, q.height].map(Math.round).join(',');
           }) };
}
"""


def preparar_datos(root):
    """Unas reuniones de verdad: una con transcripción larga, hablantes y resumen; otras para la lista y Calendario."""
    os.makedirs(os.path.join(root, "Alfa", "Vocabulario"), exist_ok=True)
    with open(os.path.join(root, "Alfa", "Vocabulario", "General.txt"), "w", encoding="utf-8") as f:
        f.write("Alfa, término, otro término\n")
    now = datetime.now().replace(second=0, microsecond=0)
    resumen = ("## Resumen\nSe revisó el avance del proyecto y los riesgos abiertos. Quedó pendiente la migración de "
               "la base de datos, que depende del proveedor.\n## Decisiones\n- Se mantiene la fecha de entrega.\n"
               "- La ruta compartida es \\\\servidor\\proyectos\\alfa\\entregables\\2026\\"
               "informe-de-seguimiento-final\n"
               "## Próximos pasos\n- [ ] Ana: presupuesto revisado\n- [ ] Luis: informe de riesgos\n"
               "- [x] Carmen: reservar la sala\n")
    base = reunion(root, "Alfa", now - timedelta(days=1), LARGO, 52,
                   {"proyecto": "Alfa", "workstream": "General", "titulo": LARGO,
                    "participantes": "Ana, Luis, Carmen, Pedro, Lucía"},
                   resumen=resumen,
                   hablantes={"tramos": [[0, 30, "A"], [30, 60, "B"], [60, 90, "C"]], "tu": "C",
                              "hablantes": {"A": {"nombre": "Ana"}, "B": {"nombre": "Luis"}, "C": {}}})
    with open(base + ".txt", "w", encoding="utf-8") as f:
        for i in range(40):
            f.write(f"Frase número {i} de la transcripción, con algo de texto para que ocupe más de una línea en una "
                    f"ventana estrecha y se vea cómo se parte el párrafo.\n")
    for d, nombre in ((2, "Revisión de presupuesto"), (3, "Entrevista con el equipo"), (5, "Daily")):
        reunion(root, "Alfa", now - timedelta(days=d), nombre, 30, {"proyecto": "Alfa", "workstream": "General",
                                                                    "titulo": nombre}, txt=True)
    reunion(root, "", now - timedelta(hours=2), "", 12, txt=True)


@unittest.skipUnless(sync_playwright, "playwright no instalado")
class TamanosTests(unittest.TestCase):
    """Cada vista a cada tamaño, con su medida (ver MEDIR)."""
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.srv = Servidor(preparar_datos)
        cls.art = os.environ.get("NOTAS_ARTEFACTOS")
        cls.audio = os.path.join(cls.srv.tmp, "nota de voz.wav")
        wav(cls.audio, 1)
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        for cerrar in (lambda: cls.browser.close(), lambda: cls.pw.stop(), lambda: cls.srv.cerrar()):
            try:
                cerrar()
            except Exception:
                pass

    def pagina(self, ancho, alto):
        ctx = nuevo_contexto(self.browser, bypass_csp=True, viewport={"width": ancho, "height": alto})
        ctx.add_init_script("localStorage.setItem('procElegido', '1'); localStorage.setItem('avisoProbar', '1')")
        self.addCleanup(ctx.close)
        pg = ctx.new_page()
        self.errores = []
        pg.on("pageerror", lambda e: self.errores.append(f"pageerror: {e}"))
        pg.goto(f"{self.srv.base}/?t={self.srv.token}", wait_until="networkidle")
        pg.wait_for_selector("#main h1:has-text('Hoy')", timeout=15000)
        return pg

    def captura(self, pg, nombre):
        if self.art:
            os.makedirs(self.art, exist_ok=True)
            pg.screenshot(path=os.path.join(self.art, f"tamanos_{nombre}.png"))

    def cerrar_modal(self, pg):
        pg.keyboard.press("Escape")
        pg.wait_for_selector("#modal.hidden", state="attached", timeout=5000)

    def vistas(self, pg):
        """(nombre, raíz que medir o None, función que la abre y la que la cierra) de cada vista."""
        def ir(js, espera):
            def abrir():
                pg.evaluate(js)
                pg.wait_for_selector(espera, timeout=10000)
                pg.wait_for_timeout(300)
            return abrir

        def ajustes(sec):
            def abrir():
                if not pg.is_visible("#modal:not(.hidden) .aj-nav"):
                    pg.click("#btnSettings")
                    pg.wait_for_selector("#modal:not(.hidden) .aj-nav", timeout=5000)
                pg.click(f"#modal .aj-nav [data-sec='{sec}']")
                pg.wait_for_selector(f"#modal .aj-nav [data-sec='{sec}'].on", timeout=5000)
                pg.wait_for_timeout(400)
            return abrir

        def grabar():
            pg.click("#btnRec")
            pg.wait_for_selector(".dialog.gr [data-fila='carpeta'] .gr-v code", timeout=15000)

        def subir_menu():
            pg.click("#btnSubir")
            pg.wait_for_selector(".sb-menu", timeout=5000)

        def sin_menu():  # Escape (con el foco en el menú) o un clic fuera
            if pg.locator(".sb-menu").count():
                pg.focus(".sb-menu [data-sbm='pc']")
                pg.keyboard.press("Escape")
            pg.wait_for_selector(".sb-menu", state="detached", timeout=5000)

        def subir_pc():
            pg.click("#btnSubir")
            pg.wait_for_selector(".sb-menu [data-sbm='pc']", timeout=5000)
            with pg.expect_file_chooser(timeout=10000) as fc:
                pg.click(".sb-menu [data-sbm='pc']")
            fc.value.set_files([self.audio])
            pg.wait_for_selector("#modal:not(.hidden) .dialog.sb [data-fila='carpeta'] .gr-v code", timeout=10000)

        def subir_movil():
            pg.click("#btnSubir")
            pg.wait_for_selector(".sb-menu [data-sbm='movil']", timeout=5000)
            pg.click(".sb-menu [data-sbm='movil']")
            pg.wait_for_selector("#modal:not(.hidden) .dialog.mvd", timeout=10000)
            pg.wait_for_timeout(500)

        estado = {}

        def status(route):  # /api/rec/status con lo de `estado` encima (en una llamada; grabando)
            r = route.fetch()
            d = r.json()
            d.update(estado)
            route.fulfill(response=r, body=json.dumps(d), content_type="application/json")

        def llamada():
            estado["meeting"] = "Teams"
            pg.route("**/api/rec/status*", status)
            self.addCleanup(pg.unroute_all, behavior="ignoreErrors")
            pg.evaluate("location.hash = '#/'")
            pg.wait_for_selector("#meetChip:not(.hidden)", timeout=10000)

        def directo():
            ruta = pg.evaluate("allAudios().find(a => (a.label || a.path).includes('Daily')).path")

            def marcar(x):
                if isinstance(x, dict):
                    if x.get("path") == ruta:
                        x["recording"] = True
                    for v in x.values():
                        marcar(v)
                elif isinstance(x, list):
                    for v in x:
                        marcar(v)

            def arbol(route):
                # /api/tree como lo da el servidor mientras se graba: el audio que crece lleva `recording`
                # (biblioteca.py). Sin esto, el /api/tree que pide la interfaz al empezar a grabar (onRecChange) trae
                # ese audio sin grabar y, si llega después de abrirlo, quita el directo (06/12/2026: 3 de 12 en la CI
                # de Windows; con 12 ms más de /api/tree, siempre en el Mac)
                r = route.fetch()
                j = r.json()
                marcar(j)
                route.fulfill(response=r, json=j)
            pg.route("**/api/tree*", arbol)
            estado.update(recording=True, path=ruta, t=1801)
            pg.wait_for_function("S.rec.recording", timeout=10000)
            pg.evaluate(directo_js)
            pg.wait_for_selector("#main .live-page", timeout=10000)
            pg.wait_for_selector("#liveChip:not(.hidden)", timeout=10000)
            pg.wait_for_timeout(500)

        def reproductor():  # la barra de abajo (body.playing): el contenido no queda debajo de ella
            pg.click("#main [data-act='play']")
            pg.wait_for_selector("#player:not(.hidden)", timeout=10000)
            pg.wait_for_timeout(400)

        def cola():
            pg.click("#btnJobs")
            pg.wait_for_selector("#jobsPanel:not(.hidden)", timeout=5000)

        def sin_cola():
            pg.click("#btnJobs")
            pg.wait_for_selector("#jobsPanel.hidden", state="attached", timeout=5000)

        reunion_js = f"go('a', allAudios().find(a => (a.label || a.path).includes({LARGO[:20]!r})).path)"
        directo_js = ("(() => { const a = allAudios().find(a => (a.label || a.path).includes('Daily'));"
                      " a.recording = true; go('a', a.path); })()")
        yield "hoy", None, ir("location.hash = '#/'", "#main h1:has-text('Hoy')"), None
        yield "reuniones", None, ir("location.hash = '#/r/'", "#main .page"), None
        yield "reunion", None, ir(reunion_js, "#main .reunion-page #aTabs .ptabs"), None
        for tab, sel in (("tx", "#aTx"), ("notes", "#aNotes"), ("sum", "#aSum")):  # en estrecha, una pestaña cada vez
            yield f"reunion-{tab}", None, ir(f"document.querySelector('#aTabs [data-tab={tab}]').click()",
                                             f"#main {sel}:not(.hidden)"), None
        yield "reproductor", None, reproductor, None
        yield "calendario", None, ir("location.hash = '#/c/'", "#main .page"), None
        yield "cola", None, cola, sin_cola
        yield "grabar", "#modal", grabar, lambda: self.cerrar_modal(pg)
        yield "subir-menu", None, subir_menu, sin_menu
        yield "subir-pc", "#modal", subir_pc, lambda: self.cerrar_modal(pg)
        yield "subir-movil", "#modal", subir_movil, lambda: self.cerrar_modal(pg)
        pg.click("#btnSettings")
        pg.wait_for_selector("#modal:not(.hidden) .aj-nav", timeout=5000)
        secciones = pg.eval_on_selector_all("#modal .aj-nav [data-sec]", "bs => bs.map(b => b.dataset.sec)")
        for sec in secciones:
            yield f"ajustes-{sec}", "#modal", ajustes(sec), None
        self.cerrar_modal(pg)
        # el directo, al final: con una grabación en curso (y en una llamada) la cabecera lleva «Parar · hh:mm:ss»,
        # «EN VIVO» y el aviso de la llamada, y «Grabar» ya no abre la tarjeta sino que para
        yield "llamada", None, llamada, None
        yield "directo", None, directo, None
        yield "directo-cola", None, cola, sin_cola

    def test_un_aviso_no_tapa_los_botones_de_para_revisar(self):
        """Un aviso de error (no se va solo) tapaba «Transcribir» de «Para revisar»."""
        for ancho, alto in (*TAMANOS, (700, 800), (1280, 800), (1379, 800), (1380, 800), (1440, 900), (1920, 1000)):
            with self.subTest(f"{ancho}x{alto}"):
                pg = self.pagina(ancho, alto)
                pg.wait_for_selector(".hoy-revisar", timeout=10000)
                tapados = pg.evaluate("""async () => {
                  await window.__modulos;
                  const lista = document.querySelector('.hoy-revisar .hr-lista'), fila = lista.children[0];
                  for (let i = 0; i < 12; i++) {  // una fila en cada altura; una de cada dos, con dos botones
                    const f = fila.cloneNode(true), b = f.querySelector('button');
                    if (i % 2) {
                      b.textContent = 'Reintentar';
                      const otro = b.cloneNode(true);
                      otro.textContent = i % 4 === 1 ? 'Revisar en Ajustes' : 'Abrir console.example.com';
                      b.before(otro);
                    }
                    lista.append(f);
                  }
                  const t = toast('Un aviso de error con una frase larga, que ocupa varias líneas y se queda a la ' +
                                  'vista hasta que se cierra a mano, como los de una transcripción fallida.', 'err');
                  await new Promise(r => setTimeout(r, 400));
                  const a = t.getBoundingClientRect();
                  const bs = [...lista.querySelectorAll('button')].map(b => b.getBoundingClientRect());
                  return { fuera: a.left < 0 || a.right > innerWidth, botones: bs.length,
                    n: bs.filter(b => b.left < a.right && b.right > a.left && b.top < a.bottom && b.bottom > a.top)
                         .length };
                }""")
                self.assertGreater(tapados["botones"], 12)
                self.assertEqual((tapados["n"], tapados["fuera"]), (0, False))
                self.captura(pg, f"aviso_{ancho}")

    def medir(self, ancho, alto):
        """{vista: medida} a ese tamaño (y las capturas)."""
        pg = self.pagina(ancho, alto)
        out = {}
        for nombre, raiz, abrir, cerrar in self.vistas(pg):
            abrir()
            m = pg.evaluate(MEDIR, raiz)
            if raiz:  # la página de debajo también cuenta (sin scroll horizontal)
                m["sw"], m["cw"] = pg.evaluate(
                    "[document.documentElement.scrollWidth, document.documentElement.clientWidth]")
            out[nombre] = m
            self.captura(pg, f"{nombre}_{ancho}x{alto}")
            if cerrar:
                cerrar()
        self.assertEqual(self.errores, [])
        return out

    def comprobar(self, ancho, alto):
        fallos = []
        for vista, m in self.medir(ancho, alto).items():
            if m.get("error"):
                fallos.append(f"{vista}: {m['error']}")
                continue
            if m["sw"] > m["cw"]:
                fallos.append(f"{vista}: la página tiene scroll horizontal ({m['sw']} > {m['cw']})")
            if m["msw"] > m["mcw"] + 1:
                fallos.append(f"{vista}: el contenido tiene scroll horizontal ({m['msw']} > {m['mcw']})")
            fallos += [f"{vista}: {x}" for x in m["cortados"] + m["desbordan"] + m["scrollx"] + m["dialogos"]
                       + m["partidos"]]
        self.assertEqual(fallos, [], f"a {ancho}×{alto}")

    def test_1280x720(self):
        self.comprobar(1280, 720)

    def test_1024x640(self):  # entre 1.001 y 1.100 px el lateral sigue abierto: lo más justo para el contenido
        self.comprobar(1024, 640)

    def test_900x600(self):
        self.comprobar(900, 600)

    def test_800x560(self):
        self.comprobar(800, 560)


if __name__ == "__main__":
    unittest.main()
