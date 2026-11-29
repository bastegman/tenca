# -*- coding: utf-8 -*-
"""Todo automático por defecto (ronda del 29/11/2026, puntos 14 y 1):
- Outlook se lee de serie (en este PC); a quien ya tenía Tenca, con Outlook apagado por ser lo de serie, se le
  enciende una vez y la interfaz lo avisa una vez;
- el proyecto de una reunión nueva sale también de un título parecido (las periódicas cambian la fecha) y de quién
  está convocado, antes que de «la última grabación»."""
import os
import types
import unittest
import unittest.mock

from support import TempTree, server  # noqa: F401  (pone _app en sys.path)
import plan  # noqa: E402

LISTAS = [{"id": "A/General.txt", "project": "Alfa", "name": "General", "n": 10},
          {"id": "B/General.txt", "project": "Beta", "name": "General", "n": 10}]


def h(titulo, vocab, fecha, participantes=()):
    return {"titulo": titulo, "vocab": vocab, "fecha": fecha, "proyecto": "", "workstream": "",
            "participantes": plan.personas_de("; ".join(participantes))}


class ParecidaTests(unittest.TestCase):
    HIST = [h("Comité de seguimiento 22/11", "A/General.txt", "2026-11-22T10:00:00"),
            h("Revisión de presupuesto", "B/General.txt", "2026-11-21T10:00:00")]

    def test_la_periodica_con_otra_fecha(self):
        sug = {"name": "Comité de seguimiento 29/11", "source": "outlook"}
        p = plan.resolver({"rec_vocab": "B/General.txt"}, LISTAS, sug=sug, historial=self.HIST)
        self.assertEqual((p["proyecto"]["vocab"], p["proyecto"]["origen"]), ("A/General.txt", "historial"))
        self.assertIn("que se parece", p["proyecto"]["motivo"])

    def test_una_palabra_en_comun_no_basta(self):
        sug = {"name": "Comité de dirección", "source": "outlook"}
        p = plan.resolver({"rec_vocab": "B/General.txt"}, LISTAS, sug=sug, historial=self.HIST)
        self.assertEqual(p["proyecto"]["origen"], "ultima")


class ParticipantesTests(unittest.TestCase):
    YO = "Diego Prueba"
    HIST = [h("Sesión 1", "A/General.txt", "2026-11-20T10:00:00", [YO, "Ana Pérez", "Luis Gómez"]),
            h("Sesión 2", "A/General.txt", "2026-11-21T10:00:00", [YO, "Pérez, Ana", "Eva Ruiz"]),
            h("Otra", "B/General.txt", "2026-11-22T10:00:00", [YO, "Ciro Sanz", "Marta Díaz"]),
            h("Otra 2", "B/General.txt", "2026-11-23T10:00:00", [YO, "Ciro Sanz"])]

    def test_por_quien_esta_convocado(self):
        sug = {"name": "Kick-off", "source": "outlook", "participants": [self.YO, "Gómez, Luis", "Ana Pérez"]}
        p = plan.resolver({"rec_vocab": "B/General.txt"}, LISTAS, sug=sug, historial=self.HIST)
        self.assertEqual((p["proyecto"]["vocab"], p["proyecto"]["origen"]), ("A/General.txt", "participantes"))
        self.assertIn("convocado", p["proyecto"]["motivo"])

    def test_el_que_sale_en_todas_no_decide(self):
        # solo el usuario en común con todo: no dice nada; queda la última grabación, como antes
        sug = {"name": "Kick-off", "source": "outlook", "participants": [self.YO, "Nadie Conocido"]}
        p = plan.resolver({"rec_vocab": "B/General.txt"}, LISTAS, sug=sug, historial=self.HIST)
        self.assertEqual(p["proyecto"]["origen"], "ultima")

    def test_empate_no_decide(self):
        hist = [h("x", "A/General.txt", "2026-11-20T10:00:00", ["Ana Pérez", "Luis Gómez"]),
                h("y", "B/General.txt", "2026-11-21T10:00:00", ["Ana Pérez", "Luis Gómez"])]
        self.assertEqual(plan.por_participantes(["Ana Pérez", "Luis Gómez"], hist, {v["id"]: v for v in LISTAS}),
                         (None, 0))

    def test_lo_elegido_y_el_mismo_titulo_siguen_mandando(self):
        sug = {"name": "Otra", "source": "outlook", "participants": [self.YO, "Gómez, Luis", "Ana Pérez"]}
        p = plan.resolver({}, LISTAS, sug=sug, historial=self.HIST)
        self.assertEqual(p["proyecto"]["vocab"], "B/General.txt")  # la misma «Otra» grabada antes
        p = plan.resolver({}, LISTAS, sug=sug, historial=self.HIST, pedido={"vocab": "A/General.txt"})
        self.assertEqual(p["proyecto"]["origen"], "elegido")

    def test_el_historial_lleva_los_participantes(self):
        flat = [{"props": {"titulo": "Comité", "participantes": "Pérez, Ana; Gómez, Luis"}, "date": "2026-11-20"}]
        self.assertEqual(plan.historial_de(flat)[0]["participantes"], ["ana perez", "gomez luis"])


class OutlookDeSerieTests(TempTree):
    def app(self, guardado):
        a = server.App.__new__(server.App)
        if guardado is not None:
            self.write_json = os.path.join(self.data_dir, "settings.json")
            import json
            with open(self.write_json, "w", encoding="utf-8") as f:
                json.dump(guardado, f)
        a.settings = server.Store(os.path.join(self.data_dir, "settings.json"), server.DEFAULT_SETTINGS)
        return a

    def test_instalacion_nueva(self):
        a = self.app(None)
        with unittest.mock.patch.object(server, "log"):
            a._outlook_de_serie()
        st = a.settings.get()
        self.assertEqual((st["outlook_on"], st["outlook_de_serie"], st["aviso_outlook"]), (True, True, True))

    def test_ajustes_de_antes_con_outlook_apagado(self):
        # el estado de c14d041: settings.json entero, con «outlook_on: false» (lo de serie entonces)
        a = self.app({"outlook_on": False, "meeting_detect": True})
        with unittest.mock.patch.object(server, "log"):
            a._outlook_de_serie()
            st = a.settings.get()
            self.assertTrue(st["outlook_on"])
            self.assertTrue(st["aviso_outlook"])
            # y una sola vez: si lo apaga después, se queda apagado
            a.settings.update(lambda d: d.update(outlook_on=False))
            a._outlook_de_serie()
        self.assertFalse(a.settings.get()["outlook_on"])

    def test_el_aviso_se_cierra(self):
        a = self.app(None)
        a.hotkey, a.meeting = types.SimpleNamespace(ok=True, error=None), None
        with unittest.mock.patch.object(server, "log"):
            a._outlook_de_serie()
            try:
                a.save_settings({"aviso_outlook_visto": True})
            except AttributeError:  # save_settings devuelve /api/config: con esta App a medias puede faltar algo
                pass
        self.assertFalse(a.settings.get()["aviso_outlook"])


if __name__ == "__main__":
    unittest.main()
