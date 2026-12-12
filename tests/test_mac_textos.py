# -*- coding: utf-8 -*-
"""Los textos de la interfaz en Mac: /api/config dice la plataforma y app.js (txtPlat) cambia los atajos, «este PC»,
la papelera y el Explorador por los del Mac. En Windows todo queda tal cual está escrito en static/.

txtPlat se prueba con node (si está instalado); el observador que lo aplica a lo que se pinta, en Chromium sin
ventana (si está Playwright), con una página de prueba y sin servidor."""
import json
import os
import re
import shutil
import subprocess
import unittest
from unittest import mock

from support import APP, STATIC

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - sin Playwright esa parte se salta
    sync_playwright = None


def bloque_plataforma():
    """De app.js, lo de los textos según el sistema: de `let PLATAFORMA` hasta justo antes de setConfig."""
    with open(os.path.join(STATIC, "app.js"), encoding="utf-8") as f:
        src = f.read()
    m = re.search(r"^let PLATAFORMA = .*?(?=^function setConfig\()", src, re.M | re.S)
    assert m, "app.js: falta el bloque de PLATAFORMA antes de setConfig"
    return m.group(0)


def funcion(fichero, nombre):
    """El código de `function nombre(…) {…}` de static/<fichero>, tal cual (hasta la «}» de principio de línea)."""
    with open(os.path.join(STATIC, fichero), encoding="utf-8") as f:
        src = f.read()
    m = re.search(r"^function " + re.escape(nombre) + r"\(.*?^}\n", src, re.M | re.S)
    assert m, f"{fichero}: falta function {nombre}"
    return m.group(0)


class AvisosDeArranqueTests(unittest.TestCase):
    """Los avisos del arranque (otra copia que no contesta, otra version abierta) salen en Mac con
    display alert (common.alert): con las palabras del Mac (Monitor de Actividad, la barra de menus), no las de
    Windows. En Windows, el texto de siempre."""

    def avisos(self, mac):
        import instancia
        vistos = []

        def fatal(texto):
            vistos.append(texto)
            raise SystemExit(1)
        with mock.patch.object(instancia, "MAC", mac), mock.patch.object(instancia, "log"), \
                mock.patch.object(instancia, "alert", lambda titulo, texto: vistos.append(texto)), \
                mock.patch.object(instancia, "fatal", fatal), mock.patch.object(instancia, "pedir_ventana"), \
                mock.patch.object(instancia, "instance_holder", return_value=(4321, 10_000)):
            instancia.show_running(True, estado="arrancando")
            with mock.patch.object(instancia, "Server", side_effect=OSError("en uso")), \
                    mock.patch.object(instancia, "probe_running", return_value="otra_version"), \
                    self.assertRaises(SystemExit):
                instancia.reserve_port(wait=0)
        self.assertEqual(len(vistos), 2, vistos)
        return vistos

    def test_en_mac_con_sus_palabras(self):
        for texto in self.avisos(True):
            self.assertNotIn("Administrador de tareas", texto)
            self.assertNotIn("pythonw.exe", texto)
            self.assertNotIn("consola", texto)
            self.assertIn("Monitor de Actividad", texto)
        self.assertIn("pid 4321", self.avisos(True)[0])
        self.assertIn("barra de menús", self.avisos(True)[1])

    def test_en_windows_como_siempre(self):
        colgada, otra = self.avisos(False)
        self.assertIn("ciérrala en el Administrador de tareas (pythonw.exe, pid 4321) y vuelve a abrir", colgada)
        self.assertIn("Ciérrala (su ventana de consola o, en el Administrador de tareas, pythonw.exe) y vuelve a "
                      "abrir", otra)


# lo que se ve hoy en Windows (copiado de static/) y lo que debe verse en Mac
CASOS = [
    ("Ctrl K", "⌘K"),
    ("Ctrl P", "⌘P"),
    ("Buscar en esta transcripción  (Ctrl F)", "Buscar en esta transcripción  (⌘F)"),
    ("Mostrar u ocultar el lateral (Ctrl+\\ o Ctrl+º)", "Mostrar u ocultar el lateral (⌘\\ o ⌘º)"),
    ("Parar la grabación (Ctrl+Alt+R)", "Parar la grabación (⌃⌥R)"),
    ("«/marca» o Ctrl+Shift+M: minuto actual", "«/marca» o ⇧⌘M: minuto actual"),
    ("Solo en este PC", "Solo en este Mac"),
    ("Este PC, en directo · Normal", "Este Mac, en directo · Normal"),
    ("Tu micro y el PC", "Tu micro y el Mac"),
    ("El PC ha contestado algo raro.", "El Mac ha contestado algo raro."),
    ("Comprobando en el PC…", "Comprobando en el Mac…"),
    ("No llega al PC.", "No llega al Mac."),
    ("o es de otro PC o de antes de reinstalar", "o es de otro Mac o de antes de reinstalar"),
    ("en el PC de otra persona, en un PC nuevo", "en el Mac de otra persona, en un Mac nuevo"),
    ("Tu PC transcribe las reuniones. No hay resumen con IA y nada sale del PC.",
     "Tu Mac transcribe las reuniones. No hay resumen con IA y nada sale del Mac."),
    # también a principio de frase (explicar.py, el «qué ha pasado» de un fallo)
    ("Al PC le ha faltado memoria para terminar.", "Al Mac le ha faltado memoria para terminar."),
    ("Un PC nuevo. Otro PC. Del PC.", "Un Mac nuevo. Otro Mac. Del Mac."),
    ("A la papelera de Windows", "A la Papelera"),
    ("Se manda a la <b>papelera de Windows</b>. Se puede recuperar desde ahí.",
     "Se manda a la <b>Papelera</b>. Se puede recuperar desde ahí."),
    ("«x» a la papelera (se puede recuperar)", "«x» a la Papelera (se puede recuperar)"),
    ("Abrir en el Explorador", "Abrir en el Finder"),
    ("Elige la carpeta en la ventana de Windows que se acaba de abrir…",
     "Elige la carpeta en la ventana que se acaba de abrir…"),
    ("Micrófono predeterminado de Windows", "Micrófono predeterminado del Mac"),
    ("El de Windows", "El del Mac"),
    ("Predeterminado de Windows (ahora: Altavoces)", "Predeterminado del Mac (ahora: Altavoces)"),
    ("Como Windows", "Como el Mac"),
    # la carpeta de datos y el cifrado de las huellas (voces.js, app.js)
    ("se guardan en %LOCALAPPDATA%\\AudiosApp\\models\\voces",
     "se guardan en ~/Library/Application Support/Tenca/datos/models/voces"),
    ("solo en <code>%LOCALAPPDATA%\\AudiosApp\\voces.json</code>, cifrado con la cuenta de Windows y fuera de "
     "OneDrive.",
     "solo en <code>~/Library/Application Support/Tenca/datos/voces.json</code>, cifrado con una clave del Llavero de "
     "este Mac y fuera de iCloud."),
    ("cifrado con tu cuenta de Windows, fuera de OneDrive,",
     "cifrado con una clave del Llavero de este Mac, fuera de iCloud,"),
]
# verdad también en Mac: no se tocan
IGUALES = ["Solo en Windows", "Lee el título de la ventana de la reunión de Teams en Windows.",
           "el atajo global solo existe en Windows", "Copiar ruta", "un papel PCB", "Nivel PC", "elPC", "los PC",
           "sin señal PC", "PC del portal PC",
           "Ctrl"]


@unittest.skipUnless(shutil.which("node"), "node no instalado")
class TxtPlatTests(unittest.TestCase):
    def txt(self, plataforma, textos):
        code = (bloque_plataforma() + f"\nPLATAFORMA = {json.dumps(plataforma)};\n"
                "MAC_DATOS = '~/Library/Application Support/Tenca/datos';\n"
                f"console.log(JSON.stringify({json.dumps(textos)}.map(txtPlat)));")
        r = subprocess.run(["node", "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_en_mac_los_textos_del_mac(self):
        antes = [a for a, _ in CASOS]
        self.assertEqual(self.txt("mac", antes), [d for _, d in CASOS])
        self.assertEqual(self.txt("mac", IGUALES[:-1]), IGUALES[:-1])

    def test_en_windows_nada_cambia(self):
        textos = [a for a, _ in CASOS] + IGUALES
        self.assertEqual(self.txt("windows", textos), textos)
        self.assertEqual(self.txt("otro", textos), textos)  # Linux (pruebas): como Windows

    def test_lo_ya_cambiado_no_cambia_mas(self):
        # el observador vuelve a pasar por lo que acaba de cambiar: tiene que quedarse igual
        despues = [d for _, d in CASOS]
        self.assertEqual(self.txt("mac", despues), despues)

    def test_los_textos_de_static_existen(self):
        # si alguien reescribe uno de estos textos en static/, el caso de arriba deja de probar algo real
        todo = ""
        for n in os.listdir(STATIC):
            if n.endswith((".js", ".html")):
                with open(os.path.join(STATIC, n), encoding="utf-8") as f:
                    todo += f.read()
        for antes in ("<kbd>Ctrl K</kbd>", "<kbd>Ctrl P</kbd>", "(Ctrl F)", "(Ctrl+\\ o Ctrl+º)", "(Ctrl+Alt+R)",
                      "Solo en este PC", "Comprobando en el PC…", "No llega al PC.", "'el PC'",
                      "es de otro PC o de antes de reinstalar", "papelera de Windows", "Abrir en el Explorador",
                      "ventana de Windows que se acaba de abrir", "predeterminado de Windows", "'Como Windows'",
                      "%LOCALAPPDATA%\\\\AudiosApp\\\\models\\\\voces",
                      "cifrado con la cuenta de Windows y fuera de OneDrive",
                      "cifrado con tu cuenta de Windows, fuera de OneDrive"):
            self.assertIn(antes, todo)


class PlataformaEnConfigTests(unittest.TestCase):
    def test_config_dice_la_plataforma(self):
        with open(os.path.join(APP, "app_reuniones.py"), encoding="utf-8") as f:
            src = f.read()
        m = re.search(r'"plataforma": (\{[^}]*\}\.get\(sys\.platform, "otro"\))', src)
        self.assertTrue(m, "config() sin plataforma")
        expr = m.group(1).replace("sys.platform", "p")
        for p, esperado in (("darwin", "mac"), ("win32", "windows"), ("linux", "otro")):
            self.assertEqual(eval(expr, {"p": p}), esperado)


class AvisoOutlookTests(unittest.TestCase):
    """El aviso de una vez de Inicio («Tenca lee tu calendario de Outlook…», /api/config → outlook_aviso) solo se
    ofrece donde Outlook se lee: en Windows. En Mac la Agenda dice que el calendario de Outlook solo se lee en Windows,
    así que avisar de que se lee sería contradecirse."""

    # unos ajustes como los deja la versión anterior al arrancar (Outlook de serie): aviso pendiente y Outlook encendido
    GUARDADOS = {"outlook_on": True, "outlook_de_serie": True, "aviso_outlook": True, "outlook_asistentes": "pregunta"}

    def aviso(self, plataforma, st):
        import app_reuniones
        with mock.patch.object(app_reuniones.sys, "platform", plataforma):
            return app_reuniones.outlook_aviso(st)

    def test_en_mac_no_se_ofrece(self):
        self.assertEqual(self.aviso("darwin", dict(self.GUARDADOS)), {"pendiente": False, "asistentes": "pregunta"})
        self.assertFalse(self.aviso("linux", dict(self.GUARDADOS))["pendiente"])

    def test_en_windows_como_siempre(self):
        self.assertEqual(self.aviso("win32", dict(self.GUARDADOS)), {"pendiente": True, "asistentes": "pregunta"})
        for st in ({**self.GUARDADOS, "aviso_outlook": False}, {**self.GUARDADOS, "outlook_on": False}, {}):
            self.assertEqual(self.aviso("win32", st)["pendiente"], False, st)
        self.assertEqual(self.aviso("win32", {})["asistentes"], "")


PAGINA = """<!doctype html><meta charset="utf-8"><body>
<header><kbd id="k">Ctrl K</kbd><button id="lat" title="Mostrar u ocultar el lateral (Ctrl+\\ o Ctrl+º)">x</button>
<input id="tq" placeholder="Buscar en esta transcripción  (Ctrl F)"></header>
<nav id="tree"><a id="arbol">Notas en este PC</a></nav>
<div id="gr"><span id="tr">Este PC, en directo · Normal</span> <span id="au" title="Tu micro y el PC">el PC</span></div>
<main id="main"><div class="tx-body"><p id="dicho">lo tengo en este PC, en la papelera de Windows</p></div>
<div id="nota" contenteditable="true">Ctrl K en este PC</div><textarea id="ta">en este PC</textarea>
<div class="tx-body"><p id="dicho2">Este PC es el PC de otro PC, llévalo al PC</p></div></main>
</body>"""


@unittest.skipUnless(sync_playwright, "playwright no instalado")
class ObservadorEnNavegadorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def pagina(self, plataforma):
        pg = self.browser.new_page()
        self.addCleanup(pg.close)
        pg.set_content(PAGINA)
        # (APP_NAME es de app.js, fuera del bloque: txtPlatVigilar lo usa para la carpeta de datos de Mac)
        pg.add_script_tag(content="let APP_NAME = 'Tenca';\n" + bloque_plataforma()
                          + f"\ntxtPlatVigilar({json.dumps(plataforma)});")
        return pg

    def leer(self, pg):
        return pg.evaluate("""() => ({k: k.textContent, lat: lat.title, tq: tq.placeholder,
            arbol: arbol.textContent, dicho: dicho.textContent, nota: nota.textContent, ta: ta.value,
            tr: tr.textContent, au: au.textContent, aut: au.title, dicho2: dicho2.textContent})""")

    def test_mac_cambia_lo_de_la_app_y_no_lo_del_usuario(self):
        pg = self.pagina("mac")
        self.assertEqual(self.leer(pg), {
            "k": "⌘K", "lat": "Mostrar u ocultar el lateral (⌘\\ o ⌘º)", "tq": "Buscar en esta transcripción  (⌘F)",
            "arbol": "Notas en este PC", "dicho": "lo tengo en este PC, en la papelera de Windows",
            "nota": "Ctrl K en este PC", "ta": "en este PC",
            "tr": "Este Mac, en directo · Normal", "au": "el Mac", "aut": "Tu micro y el Mac",
            "dicho2": "Este PC es el PC de otro PC, llévalo al PC"})
        # lo que se pinta después (una vista, un aviso, un title que cambia) también, antes de verse
        out = pg.evaluate("""() => {
            main.insertAdjacentHTML('beforeend', '<div id="v"><button id="b" title="A la papelera de Windows">'
              + 'Abrir en el Explorador</button><span id="s"></span></div>');
            s.textContent = 'Solo en este PC';
            lat.title = 'Parar la grabación (Ctrl+Alt+R)';
            return new Promise(r => queueMicrotask(() => r({b: b.textContent, bt: b.title, s: s.textContent,
                                                            lat: lat.title})));
        }""")
        self.assertEqual(out, {"b": "Abrir en el Finder", "bt": "A la Papelera", "s": "Solo en este Mac",
                               "lat": "Parar la grabación (⌃⌥R)"})

    def test_mac_no_cambia_lo_que_escribio_el_usuario_fuera_del_arbol(self):
        """Lo que pintan Inicio (Visto recientemente), la tarjeta de Grabar (carpeta y contexto) y el directo (dónde se
        guarda, a dónde se puede mover) con los nombres del usuario: una reunión «Comprar un PC», una carpeta «Este
        PC», sigue igual en Mac, texto y title. Lo de la interfaz de al lado sí cambia. Con las funciones de verdad."""
        pg = self.pagina("mac")
        pg.add_script_tag(content="\n".join([
            "const esc = s => String(s ?? '').replace(/[&<>\"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;',"
            " '\"': '&quot;'})[c]);",
            "const nfc = s => s, I = {folder: '', check: '', ext: '', mic: ''};",
            "const S = {config: {plataforma: 'mac'}, movs: {pendientes: {}}};",
            "const rootName = () => 'Tenca', nodeName = p => p.split('/').pop();",
            "const recents = () => [{k: 'a', p: 'x', item: {}}], href = () => '#';",
            "const itemLabel = () => ({icon: '', text: 'Comprar un PC para Ana', sub: 'Formatear el PC'});",
            funcion("grabar.js", "grValorHtml"), funcion("directo.js", "destinoRel"),
            funcion("directo.js", "destinoPendienteHtml"), funcion("directo.js", "destinoHtml"),
            funcion("notas.js", "recentCards")]))
        out = pg.evaluate("""() => {
            const ruta = 'Tenca/Este PC/2026-12-12 Copia al PC/';
            main.insertAdjacentHTML('beforeend', recentCards()
              + '<div id="gr1">' + grValorHtml({clave: 'carpeta', valor: ruta}) + '</div>'
              + '<div id="gr2">' + grValorHtml({clave: 'contexto', valor: 'Migrar otro PC de la oficina'}) + '</div>'
              + '<div id="d1">' + destinoHtml({path: 'a', folder: 'Este PC/Copia al PC'}) + '</div>'
              + '<span id="ui">Solo en este PC</span>');
            S.movs.pendientes.b = {display: ruta};
            main.insertAdjacentHTML('beforeend', '<div id="d2">' + destinoHtml({path: 'b'}) + '</div>');
            const q = sel => document.querySelector(sel);
            return new Promise(r => queueMicrotask(() => r({
              rt: q('.rcard .rt').textContent, rs: q('.rcard .rs').textContent,
              ruta: q('#gr1 code').textContent, ruta_t: q('#gr1 code').title, ctx: q('#gr2').textContent,
              d1: q('#d1 code').textContent, d2: q('#d2 code').textContent, ui: q('#ui').textContent})));
        }""")
        self.assertEqual(out, {
            "rt": "Comprar un PC para Ana", "rs": "Formatear el PC",
            "ruta": "Tenca/Este PC/2026-12-12 Copia al PC/", "ruta_t": "Tenca/Este PC/2026-12-12 Copia al PC/",
            "ctx": "Migrar otro PC de la oficina", "d1": "Tenca/Este PC/Copia al PC/",
            "d2": "Tenca/Este PC/2026-12-12 Copia al PC/", "ui": "Solo en este Mac"})

    def test_carpetas_de_ajustes_con_la_barra_del_sistema(self):
        """Las carpetas guardadas en Ajustes (la que ya no se encuentra, una de una carpeta vinculada) con la barra de
        cada sistema, la misma que la tarjeta de Grabar: «/» en Mac, «\\» en Windows. Las opciones del desplegable de
        Proyectos siguen con «›». Con las funciones de verdad."""
        js = "\n".join([
            "const esc = s => String(s ?? ''), nfc = s => s, fold = s => s.toLowerCase(), PERFIL_AUTO = '__auto__';",
            "const flatFolders = () => [{name: 'Reuniones', path: 'Alfa/Reuniones'}, {name: 'Vocabulario', "
            "path: 'Alfa/Vocabulario'}, {name: 'Equipo', path: ':l1/Equipo'}];",
            funcion("perfil.js", "perfilCarpetaTxt"), funcion("ajustes.js", "ajCarpetaOpts")])
        out = {}
        for plataforma in ("mac", "windows"):
            pg = self.browser.new_page()
            self.addCleanup(pg.close)
            pg.set_content("<select id='s'></select>")
            pg.add_script_tag(content=js + f"\nconst S = {{config: {{plataforma: {json.dumps(plataforma)}, links: "
                              "[{rel: ':l1', name: 'Compartida'}]}, folders: new Map([['Alfa/Reuniones', {}]])};")
            out[plataforma] = pg.evaluate("""() => {
                s.innerHTML = ajCarpetaOpts('Beta/Actas/2026', 'La del proyecto');
                return {txt: perfilCarpetaTxt('Beta/Actas'), vinc: perfilCarpetaTxt(':l1/Equipo/Q4'),
                        opts: [...s.options].map(o => o.textContent)};
            }""")
        self.assertEqual(out["mac"], {"txt": "Beta/Actas", "vinc": "Compartida/Equipo/Q4", "opts": [
            "La del proyecto", "Beta/Actas/2026 (no se encuentra)", "Alfa › Reuniones", "Compartida › Equipo"]})
        self.assertEqual(out["windows"], {"txt": "Beta\\Actas", "vinc": "Compartida\\Equipo\\Q4", "opts": [
            "La del proyecto", "Beta\\Actas\\2026 (no se encuentra)", "Alfa › Reuniones", "Compartida › Equipo"]})

    def test_windows_no_cambia_nada(self):
        pg = self.pagina("windows")
        antes = {"k": "Ctrl K", "lat": "Mostrar u ocultar el lateral (Ctrl+\\ o Ctrl+º)",
                 "tq": "Buscar en esta transcripción  (Ctrl F)", "arbol": "Notas en este PC",
                 "dicho": "lo tengo en este PC, en la papelera de Windows", "nota": "Ctrl K en este PC",
                 "ta": "en este PC", "tr": "Este PC, en directo · Normal", "au": "el PC", "aut": "Tu micro y el PC",
                 "dicho2": "Este PC es el PC de otro PC, llévalo al PC"}
        self.assertEqual(self.leer(pg), antes)
        out = pg.evaluate("""() => { main.insertAdjacentHTML('beforeend', '<b id="n">Solo en este PC</b>');
            return new Promise(r => queueMicrotask(() => r(n.textContent))); }""")
        self.assertEqual(out, "Solo en este PC")
        self.assertFalse(pg.evaluate("() => !!txtObservador"))


if __name__ == "__main__":
    unittest.main()
