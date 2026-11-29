# -*- coding: utf-8 -*-
"""Voces generales y por proyecto, y «Recordar» sin esperar (ronda del 29/11/2026, puntos 4 y 3):
- una persona nombrada en una reunión de un proyecto es de ese proyecto: solo se la reconoce (y propone) en sus
  reuniones; las generales, en todas; si sale en otro proyecto, pasa a general; en Ajustes se cambia;
- voces.json de antes (sin «proyecto»): todas generales, como hasta ahora;
- «Recordar» sin la huella en memoria la calcula en segundo plano: la respuesta no espera al subproceso."""
import threading
import time
import unittest
from unittest import mock

from support import server  # noqa: F401  (pone _app en sys.path)
import test_fix_voces  # noqa: E402  (su reunión de tres hablantes y su App de voces)
import voices  # noqa: E402
from test_fix_voces import unit  # noqa: E402


class DeLaReunionTests(unittest.TestCase):
    def test_filtro(self):
        ps = [{"id": "a", "nombre": "Ana"}, {"id": "b", "nombre": "Bea", "proyecto": "Alfa"},
              {"id": "c", "nombre": "Ciro", "proyecto": "Beta"}, {"id": "u", "nombre": "Yo", "es_usuario": True,
                                                                  "proyecto": "Beta"}]
        ids = lambda xs: [p["id"] for p in xs]  # noqa: E731
        self.assertEqual(ids(voices.de_la_reunion(ps, "Alfa")), ["a", "b", "u"])
        self.assertEqual(ids(voices.de_la_reunion(ps, "Beta")), ["a", "c", "u"])
        self.assertEqual(ids(voices.de_la_reunion(ps, "")), ["a", "b", "c", "u"])  # sin proyecto: todas
        self.assertEqual(ids(voices.de_la_reunion(ps, None)), ["a", "b", "c", "u"])


class Base(test_fix_voces.Reunion):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(server, "log")
        p.start()
        self.addCleanup(p.stop)
        self.app.jobs.proyecto_de = server.Jobs.proyecto_de
        self.app.voices_dl = None

    def proyecto(self, nombre):
        self.write("r.md", server.dump_notes({"proyecto": nombre} if nombre else {}, ""))


class PorProyectoTests(Base):
    def test_nombrar_en_una_reunion_de_un_proyecto(self):
        self.proyecto("Alfa")
        self.identificar(micro_en=None)
        self.app.voices_person({"path": "r.wav", "h": "h1", "nombre": "Bea"})
        bea = self.persona("Bea")
        self.assertEqual(bea.get("proyecto"), "Alfa")
        self.assertEqual(next(p for p in self.v.public() if p["id"] == bea["id"])["proyecto"], "Alfa")
        self.assertEqual(self.app.speakers_get({"path": "r.wav"})["proyecto"], "Alfa")
        # la misma persona en una reunión de otro proyecto: pasa a general
        self.proyecto("Beta")
        self.app.voices_person({"path": "r.wav", "h": "h3", "nombre": "Bea"})
        self.assertIsNone(self.persona("Bea").get("proyecto"))

    def test_sin_proyecto_es_general_y_ajustes_lo_cambia(self):
        self.proyecto("")
        self.identificar(micro_en=None)
        self.app.voices_person({"path": "r.wav", "h": "h1", "nombre": "Ana"})
        ana = self.persona("Ana")
        self.assertIsNone(ana.get("proyecto"))
        self.app.voices_person({"id": ana["id"], "proyecto": "Alfa"})  # Ajustes › Voces
        self.assertEqual(self.persona("Ana")["proyecto"], "Alfa")
        self.app.voices_person({"id": ana["id"], "proyecto": ""})
        self.assertIsNone(self.persona("Ana").get("proyecto"))

    def test_el_usuario_siempre_es_general(self):
        yo = self.usuario()
        self.v.set_proyecto(yo, "Alfa")
        self.assertIsNone(self.v.find(yo).get("proyecto"))
        self.assertIsNone(self.v.create("Otro yo", es_usuario=True, proyecto="Alfa").get("proyecto"))

    def test_solo_se_reconoce_en_su_proyecto(self):
        # Ciro (de Beta) con la huella de h1: en una reunión de Alfa no se le reconoce; en Beta y sin proyecto, sí
        ciro = self.v.create("Ciro", proyecto="Beta", consentimiento=test_fix_voces.RECORDAR)
        self.v.remember(ciro["id"], unit(3), 60, "antes.wav", test_fix_voces.RECORDAR)
        for proyecto, esperado in (("Alfa", None), ("Beta", ciro["id"]), ("", ciro["id"])):
            data = {"tramos": [{"inicio": 0, "fin": 30, "h": "h1"}],
                    "hablantes": {"h1": {"segundos": 30.0, "breve": False}}}
            voices.identify(data, {"h1": list(map(float, unit(3)))}, self.v, proyecto=proyecto)
            self.assertEqual(data["hablantes"]["h1"]["persona"], esperado, proyecto)

    def test_fusionar_dos_de_proyectos_distintos_da_una_general(self):
        a = self.v.create("Ana", proyecto="Alfa")
        b = self.v.create("Ana B", proyecto="Beta")
        self.v.merge(a["id"], b["id"])
        self.assertIsNone(self.v.find(a["id"]).get("proyecto"))
        c = self.v.create("Ciro", proyecto="Alfa")
        d = self.v.create("Ciro B", proyecto="Alfa")
        self.v.merge(c["id"], d["id"])
        self.assertEqual(self.v.find(c["id"]).get("proyecto"), "Alfa")

    def test_voces_de_antes_son_generales(self):
        # el estado que deja c14d041: personas sin «proyecto»; todas siguen reconociéndose en cualquier reunión
        p = self.v.create("Luis")
        self.assertNotIn("proyecto", self.v.find(p["id"]))
        self.assertIsNone(next(x for x in self.v.public() if x["id"] == p["id"])["proyecto"])
        self.assertEqual([x["id"] for x in voices.de_la_reunion(self.v.personas(), "Alfa")], [p["id"]])


class RecordarEnFondoTests(Base):
    def test_sin_la_huella_en_memoria_no_espera(self):
        self.identificar(micro_en=None)
        self.app.jobs.voice_vectors.pop("r.wav", None)  # tras reiniciar Tenca: hay que calcularla otra vez
        sigue = threading.Event()

        def lenta(rel, h, **kw):
            sigue.wait(10)
            return list(map(float, unit(3))), 25.0
        with mock.patch.object(self.app.jobs, "speaker_vector", side_effect=lenta, create=True):
            t0 = time.monotonic()
            r = self.app.voices_person({"path": "r.wav", "h": "h1", "nombre": "Bea", "recordar": True,
                                        "consentimiento": True})
            self.assertLess(time.monotonic() - t0, 2)
            self.assertTrue(r["guardando"])
            self.assertEqual(r["huellas"], 0)
            bea = self.persona("Bea")
            self.assertEqual(self.app.voices_state()["huellas_guardando"], [bea["id"]])
            sigue.set()
            for _ in range(100):
                if not self.app.huellas_en_fondo()["guardando"]:
                    break
                time.sleep(0.05)
        self.assertEqual(len(self.persona("Bea")["huellas"]), 1)
        self.assertEqual(self.app.voices_state()["huellas_errores"], [])

    def test_si_falla_se_dice(self):
        self.identificar(micro_en=None)
        self.app.jobs.voice_vectors.pop("r.wav", None)
        with mock.patch.object(self.app.jobs, "speaker_vector", create=True,
                               side_effect=server.ApiError("No se pudo calcular la huella de ese hablante.")):
            self.app.voices_person({"path": "r.wav", "h": "h1", "nombre": "Bea", "recordar": True,
                                    "consentimiento": True})
            for _ in range(100):
                if not self.app.huellas_en_fondo()["guardando"]:
                    break
                time.sleep(0.05)
        err = self.app.voices_state()["huellas_errores"]
        self.assertEqual([(e["nombre"], e["error"]) for e in err],
                         [("Bea", "No se pudo calcular la huella de ese hablante.")])
        self.assertEqual(self.persona("Bea")["huellas"], [])

    def test_con_la_huella_en_memoria_es_al_momento(self):
        self.identificar(micro_en=None)
        r = self.app.voices_person({"path": "r.wav", "h": "h1", "nombre": "Bea", "recordar": True,
                                    "consentimiento": True})
        self.assertEqual((r["guardando"], r["huellas"]), (False, 1))


if __name__ == "__main__":
    unittest.main()
