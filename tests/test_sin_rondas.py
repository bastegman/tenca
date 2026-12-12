# -*- coding: utf-8 -*-
"""El código y los tests explican el porqué de cada cosa, no a qué reunión de trabajo responde: ni referencias a
rondas de revisión con su fecha ni a quién revisó qué. Esas referencias no dicen nada a quien lee el repo y envejecen
mal; el comentario tiene que contar qué caso cubre el código o qué fallaba antes.

Busca en los ficheros de texto de _app/, tests/ y .github/workflows/ (no en los binarios de prueba), también las
etiquetas de una lista de revisión: «(punto 17)», «(revisión 2, P2-A)», «revision 1, P3», «review del 14/11»,
«revisión de la integración del…»."""

import os
import re
import unittest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXTENSIONES = {".py", ".js", ".css", ".html", ".ps1", ".bat", ".txt", ".json", ".md", ".svg", ".yml"}
# este test, que lleva las palabras en los patrones
EXCLUIDOS = {os.path.join("tests", "test_sin_rondas.py")}
# «ronda del 29/11/2026», «ronda del 29-nov», también partido entre dos líneas de un comentario
SEP = r"[\s#*/]+"
PATRONES = [
    ("referencia a una ronda con fecha", re.compile(r"ronda" + SEP + r"del" + SEP + r"\d{1,2}\s*[/.-]", re.I)),
    ("jerga de revisión", re.compile("refut" + "ador", re.I)),
]
# etiquetas de una lista de revisión o de un rediseño, en _app/, tests/ y los workflows. Ninguno casa con código:
# «P1-3» y «B2b» van entre separadores (no es «x.P1-3a», «P1-30px», «#B1B1B1» ni «0xB1»), y «punto» solo cuenta junto a
# un paréntesis o al review
PATRONES_APP = [
    ("etiqueta de un rediseño (B1, B2b, rediseño B7)", re.compile(r"(?<![\w$.#-])B\d{1,2}[a-z]?(?![\w-])")),
    # con tilde: «item 1 of argv» es AppleScript
    ("ítem de una lista (ítem 12, ítem 13a)", re.compile(r"\b[íÍ]tem" + SEP + r"\d+[a-z]?\b", re.I)),
    ("etiqueta de revisión (P1-3, P2-A)", re.compile(r"(?<![\w.$])P[0-3]-(?:\d{1,2}[A-Z]?|[A-Z])(?![\w-])")),
    ("revisión numerada", re.compile(r"\brevisi[oó]n(?:es)?" + SEP + r"\d", re.I)),
    ("quién revisó", re.compile(r"\brevisor(?:es|a|as)?\b", re.I)),
    ("revisión de una integración, fusión o fecha",
     re.compile(r"\b(?:re)?(?:revisi[oó]n|verificaci[oó]n)" + SEP + r"de(?:l|" + SEP + r"la)" + SEP
                + r"(?:integraci[oó]n|fusi[oó]n|\d)", re.I)),
    ("punto de una lista de revisión",
     re.compile(r"\(punto" + SEP + r"\d+[),;:]|[,;:]" + SEP + r"punto" + SEP + r"\d+\)"
                + r"|\bpuntos?" + SEP + r"\d+(?:(?:,|" + SEP + r"y)" + SEP + r"\d+)*" + SEP + r"del" + SEP + r"review"
                + r"|\breview" + SEP + r"del" + SEP + r"\d", re.I)),
]


# datos de prueba que imitan a propósito una nota interna (la guarda de notas internas de test_package tiene que
# verla): una línea que lleva este texto literal no cuenta
DATOS_DE_PRUEBA = {os.path.join("tests", "test_package.py"): "# revisión 1 (Fa{''}ble 5.2)"}


def ficheros():
    for base in ("_app", "tests", os.path.join(".github", "workflows")):
        for raiz, dirs, nombres in os.walk(os.path.join(RAIZ, base)):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for n in nombres:
                if os.path.splitext(n)[1].lower() not in EXTENSIONES:
                    continue
                ruta = os.path.join(raiz, n)
                rel = os.path.relpath(ruta, RAIZ)
                if rel not in EXCLUIDOS:
                    yield rel, ruta


class SinRondasTests(unittest.TestCase):
    def test_sin_referencias_internas(self):
        vistos, hallados = 0, []
        for rel, ruta in ficheros():
            vistos += 1
            with open(ruta, encoding="utf-8", errors="replace") as f:
                texto = f.read()
            lineas = texto.split("\n")
            for que, pat in PATRONES + PATRONES_APP:
                for m in pat.finditer(texto):
                    linea = texto.count("\n", 0, m.start()) + 1
                    dato = DATOS_DE_PRUEBA.get(rel)
                    if dato and dato in lineas[linea - 1]:
                        continue
                    hallados.append(f"{rel}:{linea}: {que} ({m.group(0)!r})")
        self.assertGreater(vistos, 50, "no se han encontrado los ficheros de _app/ y tests/")
        self.assertEqual(hallados, [], "\n".join(hallados))

    def test_los_datos_de_prueba_exentos_siguen_ahi(self):
        # si el dato se quita o cambia, la excepción sobra y tiene que irse con él
        for rel, dato in DATOS_DE_PRUEBA.items():
            with open(os.path.join(RAIZ, rel), encoding="utf-8") as f:
                self.assertIn(dato, f.read(), rel)

    def test_el_patron_ve_las_formas_conocidas(self):
        fecha = PATRONES[0][1]
        for s in ("(ronda del 29/11/2026, punto 3)", "punto 7 de la ronda del 29-nov", "Ronda del 29/11/2026:",
                  "punto 3 de la ronda del\n   29/11/2026)", "(ronda\n# del 29/11/2026)"):
            self.assertRegex(s, fecha)
        for s in ("las rondas con y sin «Quién habla»", "test_ui_ronda1129", "una ronda de pruebas del motor"):
            self.assertNotRegex(s, fecha)

    def test_los_patrones_de_app_ven_las_etiquetas(self):
        def casa(s):
            return any(p.search(s) for _, p in PATRONES_APP)
        for s in ("cerrado (punto 14)", "(revisión 2, P2-A)", "# revision 1, P3", "(R3-P2-1)", "# P0-1: un cuerpo",
                  "(fallos.py, punto 33)", "(punto 17, conservar.py)", "(punto 60 del review del 14/11/2026)",
                  "puntos 5, 30, 33 y 32 del review", "(review del 14/11, punto 36)", "a toda la reunion: revision\n"
                  "    1).", "(revisiones 1 y 2, P2-6 y P2-2)", "(revisión de la integración del 08/11/2026)",
                  "(revision del 08/11/2026)", "(revisión de la fusión de ux-grabar)", "(P1-13)",
                  "(revisor del QR)", "(rediseño B1, 07/11/2026)", "(B1b y B2b)", "(B1c, _move_now)", '"""B6, puntos',
                  "- B8/B5: la muestra", "La causa del B2:", "(bloque B4 del rediseño)", "directo, B1c): ruta",
                  "(ítem 13a)", '"""Ítem 12 con', "(ítem 8 del backlog)", "«en» (ítem\n        13a)"):
            self.assertTrue(casa(s), s)
        # código y castellano corriente: nada de esto es una etiqueta
        for s in ("# se migra a $AppName (punto 6 de arriba)", "width: calc(P1-30px)", "x.P1-3", "$P1-2",
                  "padding: 0 P1-2a", "una revisión del código", "las revisiones de seguridad", "punto de partida",
                  "el punto 5 de la lista", "P1 y P2", "MP3-128", "AP1-2", "review de GitHub", "color: #B1B1B1",
                  "0xB1", "AB12", "x.B2", "$B1", "B12-x", "reunion-b5-b8", "B105", "nivel B",
                  "display alert (item 1 of argv)", "set g to (item 6 of argv)", "cada ítem de la lista"):
            self.assertFalse(casa(s), s)


if __name__ == "__main__":
    unittest.main()
