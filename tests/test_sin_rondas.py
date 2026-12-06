# -*- coding: utf-8 -*-
"""El código y los tests explican el porqué de cada cosa, no a qué reunión de trabajo responde: ni referencias a
rondas de revisión con su fecha ni a quién revisó qué. Esas referencias no dicen nada a quien lee el repo y envejecen
mal; el comentario tiene que contar qué caso cubre el código o qué fallaba antes.

Busca en los ficheros de texto de _app/ y tests/ (no en los binarios de prueba)."""

import os
import re
import unittest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXTENSIONES = {".py", ".js", ".css", ".html", ".ps1", ".bat", ".txt", ".json", ".md", ".svg"}
# este test (lleva las palabras en los patrones) y la grabadora, que se limpia aparte
EXCLUIDOS = {os.path.join("tests", "test_sin_rondas.py"), os.path.join("_app", "recorder.py")}
# «ronda del 29/11/2026», «ronda del 29-nov», también partido entre dos líneas de un comentario
SEP = r"[\s#*/]+"
PATRONES = [
    ("referencia a una ronda con fecha", re.compile(r"ronda" + SEP + r"del" + SEP + r"\d{1,2}\s*[/.-]", re.I)),
    ("jerga de revisión", re.compile("refut" + "ador", re.I)),
]


def ficheros():
    for base in ("_app", "tests"):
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
            for que, pat in PATRONES:
                for m in pat.finditer(texto):
                    linea = texto.count("\n", 0, m.start()) + 1
                    hallados.append(f"{rel}:{linea}: {que}")
        self.assertGreater(vistos, 50, "no se han encontrado los ficheros de _app/ y tests/")
        self.assertEqual(hallados, [], "\n".join(hallados))

    def test_el_patron_ve_las_formas_conocidas(self):
        fecha = PATRONES[0][1]
        for s in ("(ronda del 29/11/2026, punto 3)", "punto 7 de la ronda del 29-nov", "Ronda del 29/11/2026:",
                  "punto 3 de la ronda del\n   29/11/2026)", "(ronda\n# del 29/11/2026)"):
            self.assertRegex(s, fecha)
        for s in ("las rondas con y sin «Quién habla»", "test_ui_ronda1129", "una ronda de pruebas del motor"):
            self.assertNotRegex(s, fecha)


if __name__ == "__main__":
    unittest.main()
