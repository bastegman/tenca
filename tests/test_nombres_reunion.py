# -*- coding: utf-8 -*-
"""El panel de carpetas y audios (ronda del 29/11/2026, punto 7, la parte de datos):
- las grabaciones nuevas se llaman «AAAA-MM-DD HH-MM - Nombre», sin segundos; dos en el mismo minuto, «… (2)»; las de
  antes (con segundos) se siguen entendiendo igual;
- «una reunión, una línea»: los documentos que son de una reunión llevan `de` y la reunión, `archivos`; en la carpeta
  de una reunión, todos, y la carpeta se pinta como la reunión aunque los lleve."""
import os
import re
import time
import unittest
from unittest import mock

from support import server  # noqa: F401  (pone _app en sys.path)
import biblioteca  # noqa: E402
from test_motor_lote2b import Base  # noqa: E402


class FechaTests(unittest.TestCase):
    def test_con_y_sin_segundos(self):
        for stem, fecha in (("2026-11-29 10-05 - Comité", "2026-11-29T10:05:00"),
                            ("2026-11-29 10-05-09 - Comité", "2026-11-29T10:05:09"),
                            ("AUDIO_2026-11-29_10-05-09", "2026-11-29T10:05:09"),
                            ("2026-11-29 10-05 - 12 personas", "2026-11-29T10:05:00")):
            m = biblioteca.DATE_RE.search(stem)
            self.assertEqual(biblioteca.fecha_de(m), fecha, stem)
            self.assertEqual(time.strftime("%Y-%m-%dT%H:%M:%S", biblioteca.struct_de(m)), fecha)
        with self.assertRaises(ValueError):
            biblioteca.struct_de(biblioteca.DATE_RE.search("2026-13-45 10-05"))


class GrabarSinSegundosTests(Base):
    def _rec_start(self, body):
        from test_carpetas import FakeRec
        os.makedirs(os.path.join(self.root, "Alfa"), exist_ok=True)
        self.a.jobs.claimed = set()
        self.a._cortes = mock.Mock()
        with mock.patch.object(server, "RecorderProcess", FakeRec), \
                mock.patch.object(self.a, "_reunion_ahora", return_value=({}, None), create=True):
            try:
                return self.a.rec_start(body)
            except Exception as e:  # sin todo lo de la app, rec_start puede quejarse después de escribir el .md
                return {"error": str(e)}

    def test_nombre_sin_segundos_y_el_segundo_del_mismo_minuto(self):
        self.a.settings.update(lambda d: d.update(carpeta_por_reunion=False))
        body = {"mic": "default", "sys": "all", "folder": "Alfa", "live": False, "preset": "medium", "name": "Comité",
                "vocab": "", "conservar": "guardar"}
        fijo = time.localtime()
        with mock.patch.object(server.time, "localtime", return_value=fijo):
            r1 = self._rec_start(body)
            self.a.rec = None
            r2 = self._rec_start(body)
        n1, n2 = (os.path.basename(r.get("path") or "") for r in (r1, r2))
        self.assertRegex(n1, r"^\d{4}-\d{2}-\d{2} \d{2}-\d{2} - Comité\.wav$", r1)
        self.assertEqual(n2, n1[:-4] + " (2).wav", r2)

    def test_la_biblioteca_entiende_los_dos(self):
        rel, _ = self.reunion("Alfa/2026-11-29 10-05 - Comité.wav")
        rel2, _ = self.reunion("Alfa/2026-11-28 09-00-30 - Comité.wav")
        a, b = self.entrada(rel), self.entrada(rel2)
        self.assertEqual((a["date"], a["label"]), ("2026-11-29T10:05:00", "Comité"))
        self.assertEqual((b["date"], b["label"]), ("2026-11-28T09:00:30", "Comité"))


class UnaLineaTests(Base):
    def test_los_documentos_de_la_reunion(self):
        rel, p = self.reunion("Alfa/2026-11-29 10-05 - Comité.wav")
        d = os.path.dirname(p)
        for n in ("2026-11-29 10-05 - Comité (copia).txt", "2026-11-29 10-05 - Comité.en.srt", "Otra cosa.md",
                  "2026-11-29 10-05 - Comitéx.txt"):
            with open(os.path.join(d, n), "w", encoding="utf-8") as f:
                f.write("x")
        self.a.library.at = 0
        self.a.library.refresh(max_age=0)
        node = next(n for n in self.a.library.tree["folders"] if n["name"] == "Alfa")
        de = {doc["name"]: doc.get("de") for doc in node["docs"]}
        self.assertEqual(de, {"2026-11-29 10-05 - Comité (copia).txt": rel, "2026-11-29 10-05 - Comité.en.srt": rel,
                              "Otra cosa.md": None, "2026-11-29 10-05 - Comitéx.txt": None})
        a = self.entrada(rel)
        self.assertEqual(sorted(a["archivos"]), ["Alfa/2026-11-29 10-05 - Comité (copia).txt",
                                                 "Alfa/2026-11-29 10-05 - Comité.en.srt"])

    def test_la_carpeta_de_una_reunion_sigue_siendo_una_linea(self):
        os.makedirs(os.path.join(self.root, "Alfa", "2026-11-29 Comité"))
        rel, p = self.reunion("Alfa/2026-11-29 Comité/2026-11-29 10-05 - Comité.wav")
        server.carpetas_reunion().add("Alfa/2026-11-29 Comité")
        with open(os.path.join(os.path.dirname(p), "acta firmada.md"), "w", encoding="utf-8") as f:
            f.write("x")
        self.a.library.at = 0
        self.a.library.refresh(max_age=0)
        alfa = next(n for n in self.a.library.tree["folders"] if n["name"] == "Alfa")
        node = next(n for n in alfa["folders"] if n["name"] == "2026-11-29 Comité")
        self.assertTrue(node.get("por_reunion"), node)
        self.assertEqual([doc.get("de") for doc in node["docs"]], [rel])
        self.assertTrue(re.search(r"acta firmada\.md$", self.entrada(rel)["archivos"][0]))


if __name__ == "__main__":
    unittest.main()
