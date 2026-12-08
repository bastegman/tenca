# -*- coding: utf-8 -*-
"""Los nombres de la reunión como vocabulario de Whisper (idea de Yogurt, vocab.ts): los asistentes de la cita y lo
útil de su título van en el prompt detrás del vocabulario del tema y son lo primero que se recorta. A la nube, solo los
participantes confirmados; en local, también los sugeridos por Outlook o Teams (no salen del PC)."""
import os
import shutil
import tempfile
import types
import unittest
from unittest import mock

from support import TempTree, engines, live, server  # noqa: F401  (support prepara sys.path)

import listas  # noqa: E402
import trabajos  # noqa: E402
from test_directo_auditoria import LiveJobs  # noqa: E402
from test_directo import DirectoJob, FakeCloud, FakeRecorder, FakeSummarizer, FakeWorker  # noqa: E402
from test_perfil import energy_vad, synth  # noqa: E402

SEP = engines.NOMBRES_SEP


class GuardaWorker(FakeWorker):
    def __init__(self, rec):
        super().__init__(rec)
        self.reqs = []

    def request(self, req, audio=None, **kw):
        self.reqs.append(dict(req))
        return super().request(req, audio=audio, **kw)


def contar(t):  # ~2,6 bytes por token, como count_tokens sin modelo descargado
    return -(-len(t.encode("utf-8")) * 10 // 26) if t.strip() else 0


class PersonasYTituloTests(unittest.TestCase):
    def test_outlook_apellido_nombre_correos_parentesis_y_repetidos(self):
        self.assertEqual(listas.personas_para_whisper("Pérez García, Ana; Gómez, Luis (Acme); juan@x.com; Gómez, Luis"),
                         ["Ana Pérez García", "Luis Gómez"])
        self.assertEqual(listas.personas_para_whisper("Ana Pérez, Luis Gómez, Marta"),
                         ["Ana Pérez", "Luis Gómez", "Marta"])
        self.assertEqual(listas.personas_para_whisper(""), [])
        self.assertEqual(listas.personas_para_whisper("<ana@acme.com>, 1234"), [])
        muchos = ", ".join(f"Persona{i} Apellido" for i in range(40))
        self.assertEqual(len(listas.personas_para_whisper(muchos)), listas.PERSONAS_MAX)

    def test_lo_util_del_titulo(self):
        titulo = "Weekly sync Proyecto Atlas - Fase 2 con Banco Austral y SAP S/4HANA"
        self.assertEqual(listas.palabras_titulo(titulo), ["Atlas", "Banco Austral", "SAP S/4HANA"])
        self.assertEqual(listas.palabras_titulo("RE: Kickoff Orvalia"), ["Orvalia"])
        self.assertEqual(listas.palabras_titulo("Seguimiento semanal"), [])
        self.assertEqual(listas.palabras_titulo("2026-12-08 10-30-00"), [])  # el nombre por defecto de una grabación
        self.assertEqual(listas.palabras_titulo("reunión con el equipo"), [])  # sin mayúsculas no hay nombres


class MeetingSetupTests(TempTree):
    def setUp(self):
        super().setUp()
        self.write("Alfa/Vocabulario/General.txt", "API, SLA\n")
        self.audio = self.wav("Alfa/Comité Orvalia.wav")

    def test_sugeridos_solo_en_local_y_confirmados_en_los_dos(self):
        st = {"language": "es"}
        self.write("Alfa/Comité Orvalia.md", "---\nproyecto: Alfa\nworkstream: General\nparticipantes: Pérez, Ana; "
                   "Gómez, Luis (sugeridos por Outlook, sin confirmar)\n---\n")
        ms = server.meeting_setup(self.audio, st)
        self.assertEqual(ms["prompt"], "API, SLA")
        self.assertEqual(ms["nombres"], ["Orvalia", "Ana Pérez", "Luis Gómez"])
        self.assertEqual(ms["nombres_nube"], ["Orvalia"])  # los sugeridos no salen del PC hasta confirmarlos
        self.write("Alfa/Comité Orvalia.md", "---\nproyecto: Alfa\nworkstream: General\nparticipantes: Pérez, Ana; "
                   "Gómez, Luis\n---\n")
        ms = server.meeting_setup(self.audio, st)
        self.assertEqual(ms["nombres"], ms["nombres_nube"])
        self.assertEqual(ms["nombres_nube"], ["Orvalia", "Ana Pérez", "Luis Gómez"])

    def test_el_titulo_de_la_cabecera_manda_sobre_el_nombre_del_archivo(self):
        self.write("Alfa/Comité Orvalia.md", "---\ntitulo: Revisión Velarde\n---\n")
        self.assertEqual(server.meeting_setup(self.audio, {})["nombres"], ["Velarde"])


class PromptTests(unittest.TestCase):
    STYLE = engines.STYLE_PROMPT["es"]

    def test_ida_y_vuelta_y_sin_nombres_no_cambia_nada(self):
        v = engines.con_nombres("Atlas, SAP", ["Ana Pérez", "  Luis   Gómez "])
        self.assertEqual(engines.partir_nombres(v), ("Atlas, SAP", ["Ana Pérez", "Luis Gómez"]))
        self.assertEqual(engines.split_terms(v), ["Atlas", "SAP"])  # el vocabulario, sin los nombres
        self.assertIs(engines.con_nombres(None, []), None)
        self.assertEqual(engines.con_nombres("Atlas", None), "Atlas")
        self.assertEqual(engines.con_nombres(engines.con_nombres("A", ["X"]), ["Y"]), "A" + SEP + "Y")  # no se apilan
        self.assertEqual(engines.build_prompt(self.STYLE, "Atlas, SAP", count=contar),
                         engines.build_prompt(self.STYLE, engines.con_nombres("Atlas, SAP", []), count=contar))

    def test_detras_del_vocabulario_sin_repetir_y_antes_del_contexto(self):
        v = engines.con_nombres("Atlas, SAP", ["Ana Pérez", "sap", "Luis Gómez", "Ana Perez"])
        p, caidos = engines.build_prompt(self.STYLE, v, count=contar, about="Migración del cliente")
        self.assertEqual(p, self.STYLE + " Atlas, SAP, Ana Pérez, Luis Gómez Migración del cliente")
        self.assertEqual(caidos, [])

    def test_los_nombres_son_lo_primero_que_se_recorta(self):
        v = engines.con_nombres("Atlas, SAP", ["Ana Pérez", "Luis Gómez"])
        completo = engines.build_prompt("Hola.", v, count=contar, about="Migración del cliente")[0]
        self.assertEqual(completo, "Hola. Atlas, SAP, Ana Pérez, Luis Gómez Migración del cliente")
        lim = contar(completo) - 1
        p = engines.build_prompt("Hola.", v, count=contar, about="Migración del cliente", limit=lim)[0]
        self.assertEqual(p, "Hola. Atlas, SAP, Ana Pérez Migración del cliente")  # el último nombre, fuera
        lim = contar("Hola. Atlas, SAP Migración del cliente")
        p = engines.build_prompt("Hola.", v, count=contar, about="Migración del cliente", limit=lim)[0]
        self.assertEqual(p, "Hola. Atlas, SAP Migración del cliente")  # sin nombres, el contexto entero
        p, caidos = engines.build_prompt("Hola.", v, count=contar, about="Migración del cliente",
                                         limit=contar("Hola. Atlas, SAP Migración"))
        self.assertEqual((p, caidos), ("Hola. Atlas, SAP Migración", []))  # luego cede el contexto
        p, caidos = engines.build_prompt("Hola.", v, count=contar, about="x", limit=contar("Hola. Atlas"))
        self.assertEqual((p, caidos), ("Hola. Atlas", ["SAP"]))  # y al final el vocabulario; la frase, nunca

    def test_tambien_con_tope_de_bytes_de_la_nube(self):
        v = engines.con_nombres("Atlas", ["Ñúñez Peñalver " * 3])
        lang, p = engines.CloudEngine.prompt_for("es", v)
        self.assertLessEqual(len(p.encode("utf-8")), engines.CLOUD_PROMPT_BYTES)
        self.assertNotIn(SEP, p)
        self.assertIn("Ñúñez", p)

    def test_vocabulario_libre_sin_comas(self):
        p = engines.build_prompt("", engines.con_nombres("Atlas Orvalia", ["Ana Pérez"]), count=contar)[0]
        self.assertEqual(p, "Atlas Orvalia, Ana Pérez")


class ColaTests(LiveJobs):
    """_run: el motor local recibe los nombres de la reunión con los sugeridos; la nube, solo los confirmados."""

    def correr(self, preset):
        jobs = self.jobs()
        visto = {}

        def local(path, preset, language, prompt, threads, report, cancelled, start=0.0, about=None):
            visto["prompt"] = prompt
            return [(0.0, 1.0, "hola")], "es", 2.0

        def nube(path, duration, cfg, language, prompt, job_id, report, cancelled, start=0.0, about=None,
                 tramos_idioma=None, ceder=None, cfg_fn=None):
            visto["prompt"] = prompt
            return [(0.0, 1.0, "hola")], "es", 2.0
        jobs.local = types.SimpleNamespace(transcribe=local)
        jobs.cloud.transcribe = nube
        job = server.Job("r.wav", "r.wav", preset, None)
        ms = {"prompt": "API, SLA", "about": "", "language": "es", "nombres": ["Orvalia", "Ana Pérez"],
              "nombres_nube": ["Orvalia"]}
        with mock.patch.object(trabajos, "write_outputs", lambda *a, **k: None), \
                mock.patch.object(trabajos, "meeting_setup", lambda *a, **k: dict(ms)):
            jobs._run(job)
        self.assertEqual(job.status, "done", job.error)
        return visto["prompt"]

    def test_local_con_los_sugeridos(self):
        self.assertEqual(self.correr("rapido"), "API, SLA" + SEP + "Orvalia, Ana Pérez")

    def test_nube_solo_con_los_confirmados(self):
        self.assertEqual(self.correr("nube"), "API, SLA" + SEP + "Orvalia")

    def test_un_meeting_setup_viejo_sin_nombres_no_cambia_nada(self):
        jobs = self.jobs()
        visto = {}
        jobs.local = types.SimpleNamespace(transcribe=lambda path, preset, language, prompt, *a, **k: (
            visto.setdefault("prompt", prompt), ([(0.0, 1.0, "hola")], "es", 2.0))[1])
        job = server.Job("r.wav", "r.wav", "rapido", None)
        with mock.patch.object(trabajos, "write_outputs", lambda *a, **k: None), \
                mock.patch.object(trabajos, "meeting_setup",
                                  lambda *a, **k: {"prompt": None, "about": "", "language": None}):
            jobs._run(job)
        self.assertIsNone(visto["prompt"])


class DirectoTests(unittest.TestCase):
    """live.run: cada trozo en la nube lleva los nombres confirmados; en local, también los sugeridos."""
    spans = [(0.0, 3.4), (4.0, 7.6), (8.2, 11.3), (11.9, 15.0)]
    spans_local = spans + [(20.0, 23.0), (24.0, 27.0), (28.0, 31.0), (32.0, 35.0), (40.0, 43.0)]

    def correr(self, preset):
        tmp = tempfile.mkdtemp(prefix="notas-vocab-cita-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        path = os.path.join(tmp, "reunion.wav")
        local = preset != "nube"
        rec = FakeRecorder(path, synth(self.spans_local if local else self.spans, 46.0 if local else 17.0))
        opts = {"preset": preset, "language": None, "prompt": "API, SLA", "about": None, "threads": 1,
                "nombres": ["Orvalia", "Ana Pérez"], "nombres_nube": ["Orvalia"],
                "cloud_cfg": {"provider": "groq", "api_key": "k1"}, "tmp_dir": tmp, "resume": [],
                "summarizer": FakeSummarizer()}
        cloud, worker = FakeCloud(rec), GuardaWorker(rec)
        opts.update(cloud=cloud, worker=worker)
        job = DirectoJob(preset=preset)
        fake_time = types.SimpleNamespace(time=rec.time, sleep=rec.sleep)
        with mock.patch.object(live, "time", fake_time), mock.patch.object(live, "speech", energy_vad):
            rec.sleep(0.6)
            live.run(job, path, opts, lambda s: None, lambda m: None)
        return cloud, worker

    def test_nube(self):
        cloud, _ = self.correr("nube")
        self.assertTrue(cloud.calls)
        self.assertTrue(all(c["prompt"] == "API, SLA" + SEP + "Orvalia" for c in cloud.calls), cloud.calls)

    def test_local(self):
        _, worker = self.correr("medium")
        self.assertTrue(worker.reqs)
        self.assertTrue(all(r["prompt"] == "API, SLA" + SEP + "Orvalia, Ana Pérez" for r in worker.reqs), worker.reqs)


if __name__ == "__main__":
    unittest.main()
