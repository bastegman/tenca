# -*- coding: utf-8 -*-
"""El resumen con las personas bien puestas (ronda del 29/11/2026, punto 12):
- al nombrar o cambiar a alguien, el resumen cambia su etiqueta al momento (sin IA), solo el texto exacto;
- lo que no se puede cambiar así lo deja marcado para «Regenerar»;
- con voces que cuentan sin nombre, el resumen automático espera a que se nombren (como mucho 2 h; «Resumir ya» no).
Y los resúmenes de antes (sin `voces` en la cabecera) no se tocan."""
import json
import os
import time
import types
import unittest
from unittest import mock

from support import TempTree, bare_jobs, server  # noqa: F401  (pone _app en sys.path)
import resumen_voces as rv  # noqa: E402
import test_fix_voces  # noqa: E402  (su reunión de tres hablantes)
import voices  # noqa: E402


class RenombrarTests(unittest.TestCase):
    def test_persona_n_por_su_nombre_y_no_la_21(self):
        t = "Persona 2 propone el plan. persona 2 lo presenta. Persona 21 no está de acuerdo.\n- [ ] Persona 2: acta"
        out, n, desact, hechos = rv.renombrar(t, {"h2": "Persona 2", "h21": "Persona 21"},
                                              {"h2": "Ana", "h21": "Persona 21"})
        self.assertEqual(out, "Ana propone el plan. Ana lo presenta. Persona 21 no está de acuerdo.\n- [ ] Ana: acta")
        self.assertEqual((n, desact, hechos), (3, False, {"h2"}))

    def test_un_nombre_por_otro_y_un_intercambio(self):
        t = "Ana habla con Luis. Luis contesta a Ana. Mariana no está."
        out, n, desact, _ = rv.renombrar(t, {"h1": "Ana", "h2": "Luis"}, {"h1": "Luis", "h2": "Ana"})
        self.assertEqual(out, "Luis habla con Ana. Ana contesta a Luis. Mariana no está.")
        self.assertFalse(desact)

    def test_una_etiqueta_que_es_el_principio_de_otra(self):
        """«Juan» y «Juan Carlos», «Ana» y «Ana María»: nombrar a una no toca a la otra, cambie la corta o la larga
        (revisión de contexto fresco de la integración, P1)."""
        t = "Juan propone el plan. Juan Carlos lo revisa. Luego Juan cierra."
        out, n, desact, hechos = rv.renombrar(t, {"h1": "Juan", "h2": "Juan Carlos"},
                                              {"h1": "Juan Pérez", "h2": "Juan Carlos"})
        self.assertEqual(out, "Juan Pérez propone el plan. Juan Carlos lo revisa. Luego Juan Pérez cierra.")
        self.assertEqual((n, desact, hechos), (2, False, {"h1"}))
        t = "Ana María habla con Ana. ¿Ana? duda."
        out, n, _, hechos = rv.renombrar(t, {"h1": "Ana", "h2": "Ana María"}, {"h1": "Ana", "h2": "María López"})
        self.assertEqual((out, n, hechos), ("María López habla con Ana. ¿Ana? duda.", 1, {"h2"}))
        # y las dos a la vez, con un intercambio de por medio
        t = "José Luis y José; José Luis otra vez."
        out, n, _, _ = rv.renombrar(t, {"h1": "José", "h2": "José Luis"}, {"h1": "José Luis", "h2": "José"})
        self.assertEqual((out, n), ("José y José Luis; José otra vez.", 3))

    def test_una_etiqueta_de_solo_digitos_no_rompe_las_marcas(self):
        """Una voz que se llame «0» o «2» (reverificación de la integración, P3): antes casaba con el número de dentro
        de la marca de la primera fase y dejaba «\\x000\\x00» en el resumen."""
        out, n, desact, _ = rv.renombrar("Ana y 0. Luego 2 y Ana.", {"h1": "Ana", "h2": "0", "h3": "2"},
                                         {"h1": "Bea", "h2": "0", "h3": "2"})
        self.assertEqual((out, n, desact), ("Bea y 0. Luego 2 y Bea.", 2, False))
        self.assertNotIn("\x00", out)

    def test_la_duda_y_la_confirmacion(self):
        t = "¿Ana? propone y Ana lo cierra."
        out, n, desact, _ = rv.renombrar(t, {"h1": "¿Ana?"}, {"h1": "Ana"})
        self.assertEqual(out, "Ana propone y Ana lo cierra.")
        out, n, desact, _ = rv.renombrar(t, {"h1": "¿Ana?"}, {"h1": "Luis"})
        self.assertEqual(out, "Luis propone y Luis lo cierra.")

    def test_lo_que_no_se_adivina_queda_marcado(self):
        # «Yo» es también una palabra: no se cambia
        out, n, desact, hechos = rv.renombrar("Yo creo que Yo debería…", {"h1": "Yo"}, {"h1": "Diego"})
        self.assertEqual((out, n, desact, hechos), ("Yo creo que Yo debería…", 0, True, set()))
        # la misma etiqueta en dos hablantes (una persona partida en dos): cambiar uno no se adivina
        out, n, desact, _ = rv.renombrar("Ana dijo…", {"h1": "Ana", "h3": "Ana"}, {"h1": "Luis", "h3": "Ana"})
        self.assertEqual((out, desact), ("Ana dijo…", True))
        # un hablante más o uno menos (se unieron dos voces): el texto no lo puede decir
        self.assertTrue(rv.renombrar("x", {"h1": "Ana"}, {"h1": "Ana", "h2": "Luis"})[2])
        # dos que pasan a ser la misma persona: Persona 2 → Ana, con h1 ya Ana, sí vale
        out, n, desact, _ = rv.renombrar("Persona 2 y Ana", {"h1": "Ana", "h2": "Persona 2"},
                                         {"h1": "Ana", "h2": "Ana"})
        self.assertEqual((out, desact), ("Ana y Ana", False))


class AjustarTests(unittest.TestCase):
    CAB = ('---\nmodelo: m\ngenerado: 2026-11-29 10:00\nvoces: {"h1": "Ana", "h2": "Persona 2"}\n'
           'voces_de: 2026-11-29T09:58:00\n---\n\n')

    def datos(self, **nombres):
        hs = {"h1": {"persona": "p1", "segundos": 300.0}, "h2": {"persona": nombres.get("h2"), "segundos": 200.0}}
        return {"hablantes": hs, "creado": "2026-11-29T09:58:00", "tramos": [[0, 1, "h1"]]}

    def test_cambia_la_etiqueta_y_la_cabecera(self):
        texto = self.CAB + "## Resumen\nAna y Persona 2 acuerdan.\n"
        nuevo, n = rv.ajustar(texto, self.datos(h2="p2"), {"p1": "Ana", "p2": "Luis"})
        self.assertEqual(n, 1)
        cab, cuerpo = rv.partir(nuevo)
        self.assertEqual(cuerpo, "\n## Resumen\nAna y Luis acuerdan.\n")
        meta = rv.leer_meta(cab)
        self.assertEqual(json.loads(meta["voces"]), {"h1": "Ana", "h2": "Luis"})
        self.assertNotIn("voces_desactualizado", meta)
        self.assertEqual(meta["modelo"], "m")
        # otra vez con lo mismo: nada que cambiar
        self.assertEqual(rv.ajustar(nuevo, self.datos(h2="p2"), {"p1": "Ana", "p2": "Luis"}), (None, 0))

    def test_un_resumen_de_antes_no_se_toca(self):
        texto = "---\nmodelo: m\ngenerado: 2026-11-20 10:00\n---\n\nAna y Persona 2.\n"
        self.assertEqual(rv.ajustar(texto, self.datos(h2="p2"), {"p1": "Ana", "p2": "Luis"}), (None, 0))
        self.assertEqual(rv.ajustar("Ana y Persona 2.\n", self.datos(h2="p2"), {"p1": "Ana", "p2": "Luis"}),
                         (None, 0))

    def test_otra_identificacion_marca_y_no_toca_el_texto(self):
        texto = self.CAB + "Ana y Persona 2.\n"
        d = dict(self.datos(h2="p2"), creado="2026-11-29T12:00:00")  # «Volver a identificar»: h1/h2 son otras voces
        nuevo, n = rv.ajustar(texto, d, {"p1": "Ana", "p2": "Luis"})
        cab, cuerpo = rv.partir(nuevo)
        self.assertEqual((n, cuerpo), (0, "\nAna y Persona 2.\n"))
        self.assertEqual(rv.leer_meta(cab)["voces_desactualizado"], "sí")

    def test_lo_que_no_se_pudo_cambiar_se_queda_con_su_etiqueta(self):
        texto = '---\nvoces: {"h1": "Yo", "h2": "Persona 2"}\n---\n\nYo hablo con Persona 2.\n'
        d = {"hablantes": {"h1": {"persona": "u"}, "h2": {"persona": "p2"}}}
        nuevo, n = rv.ajustar(texto, d, {"u": "Diego", "p2": "Luis"}, usuario="u")
        cab, cuerpo = rv.partir(nuevo)
        self.assertEqual(cuerpo, "\nYo hablo con Luis.\n")
        meta = rv.leer_meta(cab)
        self.assertEqual(json.loads(meta["voces"]), {"h1": "Yo", "h2": "Luis"})
        self.assertEqual(meta["voces_desactualizado"], "sí")


class FaltanNombresTests(unittest.TestCase):
    def test_cuentan_las_que_no_hablan_poco(self):
        hs = {"h1": {"segundos": 500.0}, "h2": {"segundos": 400.0}, "h3": {"segundos": 10.0},
              "h4": {"segundos": 5.0, "breve": True}, "h5": {"segundos": 300.0, "persona": "p5"},
              "varios": {"segundos": 50.0}}
        d = {"tu": "h1", "hablantes": hs}
        self.assertEqual(rv.faltan_nombres(d), 1)  # h2; no «Tú» (h1), ni h3 (1 %), ni h4 (breve), ni h5 (nombrada)
        self.assertEqual(rv.faltan_nombres({}), 0)


class EsperasTests(TempTree):
    def test_persistente_y_sigue_a_la_reunion(self):
        p = os.path.join(self.data_dir, "e.json")
        e = rv.Esperas(p)
        e.poner("A/r.wav", 100.0)
        e.poner("A/s.wav", 10 ** 12)
        self.assertEqual(rv.Esperas(p).hasta("A/r.wav"), 100.0)  # releída del disco
        e.moved("A", "B", folder=True)
        self.assertEqual(sorted(rv.Esperas(p).data), ["B/r.wav", "B/s.wav"])
        self.assertEqual(e.vencidas(200.0), ["B/r.wav"])
        self.assertTrue(e.quitar("B/r.wav"))
        self.assertFalse(e.quitar("B/r.wav"))
        self.assertEqual(rv.Esperas(p).data, {"B/s.wav": 10 ** 12})


class JobsTests(TempTree):
    """Con un Jobs de verdad (sin hilos): la cabecera del resumen, el ajuste al nombrar y la espera."""

    RESUMEN = "## Resumen\nAna y Persona 2 acuerdan el plan.\n\n## Próximos pasos\n- [ ] Persona 2: enviar el acta\n"

    def setUp(self):
        super().setUp()
        self.wav("r.wav", seconds=60)
        self.write("r.srt", "1\n00:00:00,000 --> 00:00:30,000\nhola\n\n2\n00:00:30,000 --> 00:00:59,000\nadiós\n")
        self.nombres = {"p1": "Ana"}
        self.side = {"version": 1, "modelo": voices.MODEL_ID, "creado": "2026-11-29T09:58:00",
                     "tramos": [{"inicio": 0.0, "fin": 30.0, "h": "h1"}, {"inicio": 30.0, "fin": 59.0, "h": "h2"}],
                     "hablantes": {"h1": {"persona": "p1", "segundos": 30.0},
                                   "h2": {"persona": None, "segundos": 29.0}}}
        voices.write_sidecar(voices.sidecar_path(os.path.join(self.root, "r.wav")), self.side)
        j = self.j = bare_jobs([])
        j.settings = server.Store(os.path.join(self.data_dir, "settings.json"), server.DEFAULT_SETTINGS)
        j.settings.update(lambda d: d.update(procesado="api", voices_enabled=True))
        j.library = types.SimpleNamespace(at=1, find=lambda rel: {"duration": 60, "date": time.strftime(
            "%Y-%m-%dT%H:%M:%S")}, flat=[], refresh=lambda max_age=0: None)
        j.summary_missing = lambda: None
        j.summary_ready = lambda: True
        j.write_outputs = lambda rel: None
        j._voices = types.SimpleNamespace(names=lambda: dict(self.nombres), user=lambda: None)
        j._summarizer = lambda st: types.SimpleNamespace(summarize=lambda *a: (self.RESUMEN, "modelo-x"))
        j._tx_in_cloud = lambda rel: True
        self.enviados = []
        j.submit_summary = lambda rel, auto=False: self.enviados.append((rel, auto))
        self.esp = rv.esperas(self.data_dir)
        self.addCleanup(lambda: [self.esp.quitar(r) for r in list(self.esp.data)])
        p = mock.patch.object(server, "log")
        p.start()
        self.addCleanup(p.stop)

    def resumir(self):
        job = server.Job("r.wav", "r.wav", "resumen", None)
        server.Jobs._run_summary(self.j, job)
        self.assertEqual(job.status, "done", job.error)
        return server.read_text(os.path.join(self.root, "r.resumen.md"))

    def test_la_cabecera_lleva_las_etiquetas_y_al_nombrar_cambia(self):
        texto = self.resumir()
        meta = rv.leer_meta(rv.partir(texto)[0])
        self.assertEqual(json.loads(meta["voces"]), {"h1": "Ana", "h2": "Persona 2"})
        self.assertEqual(meta["voces_de"], "2026-11-29T09:58:00")
        # nombrar a h2 (lo que hace la etiqueta: el sidecar con su persona) y el ajuste
        self.side["hablantes"]["h2"]["persona"] = "p2"
        self.nombres["p2"] = "Luis"
        voices.write_sidecar(voices.sidecar_path(os.path.join(self.root, "r.wav")), self.side)
        self.assertEqual(self.j.resumen_nombres("r.wav"), 2)
        texto = server.read_text(os.path.join(self.root, "r.resumen.md"))
        self.assertIn("Ana y Luis acuerdan el plan.", texto)
        self.assertIn("- [ ] Luis: enviar el acta", texto)
        self.assertNotIn("Persona 2", texto)
        self.assertIn("modelo: modelo-x", texto)
        # cambiar el nombre de la persona (Ajustes › Voces): también
        self.nombres["p2"] = "Luis Miguel"
        self.j.resumen_nombres("r.wav")
        self.assertIn("Ana y Luis Miguel acuerdan", server.read_text(os.path.join(self.root, "r.resumen.md")))

    def test_espera_a_los_nombres_y_al_nombrar_se_hace(self):
        self.j.auto_summary("r.wav")
        self.assertEqual(self.enviados, [])
        hasta = self.esp.hasta("r.wav")
        self.assertAlmostEqual(hasta, time.time() + rv.ESPERA_S, delta=5)
        self.side["hablantes"]["h2"]["persona"] = "p2"
        self.nombres["p2"] = "Luis"
        voices.write_sidecar(voices.sidecar_path(os.path.join(self.root, "r.wav")), self.side)
        self.j.resumen_nombres("r.wav")
        self.assertEqual(self.enviados, [("r.wav", True)])
        self.assertIsNone(self.esp.hasta("r.wav"))

    def test_pasado_el_tope_se_hace_sin_nombres(self):
        self.j.auto_summary("r.wav")
        self.esp.poner("r.wav", time.time() - 1)
        self.j.resumenes_vencidos()
        self.assertEqual(self.enviados, [("r.wav", True)])

    def test_sin_voces_o_con_todas_nombradas_no_espera(self):
        self.j.settings.update(lambda d: d.update(voices_enabled=False))
        self.j.auto_summary("r.wav")
        self.assertEqual(self.enviados, [("r.wav", True)])
        self.j.settings.update(lambda d: d.update(voices_enabled=True))
        self.side["hablantes"]["h2"]["segundos"] = 0.5  # habla poco (menos del 3 %): no hace falta nombrarla
        voices.write_sidecar(voices.sidecar_path(os.path.join(self.root, "r.wav")), self.side)
        self.j.auto_summary("r.wav")
        self.assertEqual(len(self.enviados), 2)

    def test_resumir_ya_quita_la_espera(self):
        self.j.auto_summary("r.wav")
        self.assertIsNotNone(self.esp.hasta("r.wav"))
        del self.j.submit_summary  # el de verdad (el manual de «Resumir ya»)
        self.j.queues = {"resumen": types.SimpleNamespace(put=lambda job: None)}
        server.Jobs.submit_summary(self.j, "r.wav")
        self.assertIsNone(self.esp.hasta("r.wav"))


class DesdeLaEtiquetaTests(test_fix_voces.Reunion):
    """La ruta de la interfaz: poner un nombre en la etiqueta de un hablante (/api/voces/persona) ajusta el resumen."""

    def setUp(self):
        super().setUp()
        p = mock.patch.object(server, "log")
        p.start()
        self.addCleanup(p.stop)

    def test_nombrar_en_la_etiqueta(self):
        r = self
        data = r.identificar(micro_en=None)
        cab = rv.lineas_de_cabecera(data, r.v.names())
        self.assertEqual(json.loads(cab[0].partition(":")[2]),
                         {"h1": "Persona 1", "h2": "Persona 2", "h3": "Persona 3"})
        resumen = os.path.join(r.root, "r.resumen.md")
        server.save_text(resumen, "---\nmodelo: m\n" + "\n".join(cab) + "\n---\n\nPersona 3 cierra con Persona 1.\n",
                         "utf-8")
        r.app.voices_person({"path": "r.wav", "h": "h3", "nombre": "Luis"})
        self.assertIn("Luis cierra con Persona 1.", server.read_text(resumen))
        # «Es el mismo que…» (dos voces en una): el texto no lo puede decir solo; queda para «Regenerar»
        r.app.speakers_join({"path": "r.wav", "h": "h2", "con": "h1"})
        texto = server.read_text(resumen)
        self.assertIn("voces_desactualizado: sí", texto)
        self.assertIn("Luis cierra con Persona 1.", texto)


if __name__ == "__main__":
    unittest.main()
