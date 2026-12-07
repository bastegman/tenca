# -*- coding: utf-8 -*-
"""Flecos de «Quién habla» (huellas por rehacer, voces.json y modelos), probados también contra el voces.json que dejaba
el código de antes del cambio de modelo (tests/voces_titanet/voces.json) y contra sidecars de antes del 07/11/2026
(sin «origen» en los hablantes):

- un «rehacer» raro en un voces.json editado a mano no tumba nada;
- una huella por rehacer con unos «segundos» que no son un número no pierde las pendientes de su reunión;
- una persona olvidada a mitad de rehacer no se sigue calculando;
- lo que no se rehace porque el hablante ya no es de esa persona no cuenta como «sin su reunión»;
- un sidecar de antes del 07/11 homónimo en otra carpeta no elige un hablante a ciegas.
"""
import json
import os
import queue
import shutil
import tempfile
import threading
import types
import unittest
import unittest.mock

import numpy as np

from support import HERE, server  # noqa: F401  (pone _app en sys.path)
from test_enganches import RehacerBase
from test_voces_modelo import _Resp
import voices  # noqa: E402

VIEJO = os.path.join(HERE, "voces_titanet", "voces.json")


def vec(seed):
    x = np.random.default_rng(seed).standard_normal(voices.DIM)
    return (x / np.linalg.norm(x)).tolist()


def leer(path):
    with open(path, encoding="utf-8") as f:
        return json.loads(voices.unprotect(f.read().strip()).decode("utf-8"))


def escribir(path, data):
    with open(path, "w", encoding="utf-8") as f:
        f.write(voices.protect(json.dumps(data).encode("utf-8")))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tenca-voces-backlog-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.path = os.path.join(self.tmp, "voces.json")
        shutil.copy(VIEJO, self.path)
        self.antes = leer(VIEJO)
        self.ids = {p["nombre"]: p["id"] for p in self.antes["personas"]}

    def audio(self, rel, hablantes, creado="2026-11-05T10:00:00"):
        full = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        open(full, "wb").close()
        voices.write_sidecar(voices.sidecar_path(full), {"version": 1, "creado": creado, "tramos": [],
                                                         "hablantes": hablantes})
        return full

    def buscar_en(self, *audios):
        return lambda nombre: [a for a in audios if os.path.basename(a) == nombre]


class RehacerRaroTests(Base):
    """Un voces.json editado a mano con un «rehacer» que no es una lista, o con elementos que no son objetos."""

    def raro(self):
        d = leer(self.path)
        yo, alfa, beta, gamma = d["personas"]
        yo["huellas"], alfa["huellas"], beta["huellas"] = [], [], []
        yo["rehacer"] = "2026-11-01 Semanal.wav"
        alfa["rehacer"] = [1, None, "x", ["y"], {"reunion": "2026-11-02 Proyecto.wav", "segundos": 42.5}]
        beta["rehacer"] = {"reunion": "2026-11-03 Cliente.wav"}
        gamma["rehacer"] = None
        escribir(self.path, dict(d, modelo=voices.MODEL_ID))
        return voices.Voices(self.path)

    def test_pendientes_no_lanza_y_solo_da_las_que_son_objetos(self):
        v = self.raro()
        self.assertIsNone(v.error)
        self.assertEqual(v.pendientes(), [(self.ids["Persona Alfa"], {"reunion": "2026-11-02 Proyecto.wav",
                                                                      "segundos": 42.5})])
        self.assertEqual({p["nombre"]: p["por_rehacer"] for p in v.public()},
                         {"Yo": 0, "Persona Alfa": 1, "Persona Beta": 0, "Persona Gamma": 0})

    def test_rehecha_no_lanza(self):
        v = self.raro()
        self.assertEqual(v.rehecha(self.ids["Yo"], "2026-11-01 Semanal.wav", vec(1)), 0)
        self.assertEqual(v.rehecha(self.ids["Persona Beta"], "2026-11-03 Cliente.wav", None), 0)
        self.assertEqual(v.rehecha(self.ids["Persona Alfa"], "2026-11-02 Proyecto.wav", vec(2)), 1)
        self.assertEqual(v.pendientes(), [])
        # los nombres y el consentimiento siguen, en disco
        ahora = {p["id"]: p for p in leer(self.path)["personas"]}
        for p in self.antes["personas"]:
            self.assertEqual((ahora[p["id"]]["nombre"], ahora[p["id"]].get("consentimiento")),
                             (p["nombre"], p.get("consentimiento")))

    def test_rehacer_huellas_sigue_con_las_demas(self):
        v = self.raro()
        manual = {"origen": "manual", "provisional": False}
        alfa = dict(manual, persona=self.ids["Persona Alfa"], segundos=42.5)
        a = self.audio("Proyecto/2026-11-02 Proyecto.wav", {"h2": alfa})
        out = voices.rehacer_huellas(v, self.buscar_en(a), lambda audio, h, side: (vec(3), 40.0))
        self.assertEqual(out["rehechas"], 1)
        self.assertEqual(len(v.find(self.ids["Persona Alfa"])["huellas"]), 1)

    def test_migrar_con_un_rehacer_raro_no_lanza(self):
        # el voces.json de TitaNet (sus huellas aun por migrar) con un «rehacer» que no es una lista
        d = leer(self.path)
        d["personas"][1]["rehacer"] = "basura"
        d["personas"][2]["rehacer"] = {"reunion": "2026-11-09 Otra.wav", "segundos": 5}
        escribir(self.path, d)
        v = voices.Voices(self.path)
        self.assertIsNone(v.error)
        reuniones = sorted(x["reunion"] for _, x in v.pendientes())
        self.assertEqual(reuniones, ["2026-11-01 Semanal.wav", "2026-11-02 Proyecto.wav", "2026-11-03 Cliente.wav",
                                     "2026-11-05 Proyecto.m4a", "2026-11-09 Otra.wav"])
        self.assertEqual([p["nombre"] for p in v.personas()], [p["nombre"] for p in self.antes["personas"]])


class RehechaOrdenTests(Base):
    """Unos «segundos» que no son un número (voces.json editado a mano) no hacen perder las pendientes."""

    def test_segundos_raros_no_pierden_las_pendientes(self):
        d = leer(self.path)
        alfa = d["personas"][1]
        for h in alfa["huellas"]:
            h["segundos"] = "un rato"
        escribir(self.path, d)
        v = voices.Voices(self.path)
        pid = self.ids["Persona Alfa"]
        n = v.rehecha(pid, "2026-11-02 Proyecto.wav", vec(1))
        self.assertEqual(n, 1)
        p = v.find(pid)
        self.assertEqual(p["huellas"][0]["segundos"], 0.0)
        self.assertEqual([x["reunion"] for x in p["rehacer"]], ["2026-11-05 Proyecto.m4a"])
        self.assertEqual([x["reunion"] for x in leer(self.path)["personas"][1]["rehacer"]],
                         ["2026-11-05 Proyecto.m4a"])

    def test_una_fecha_rara_no_tumba_el_orden(self):
        d = leer(self.path)
        d["personas"][1]["huellas"][0]["fecha"] = 20261102
        escribir(self.path, d)
        v = voices.Voices(self.path)
        pid = self.ids["Persona Alfa"]
        self.assertEqual(v.rehecha(pid, "2026-11-02 Proyecto.wav", vec(1)), 1)
        self.assertEqual(v.rehecha(pid, "2026-11-05 Proyecto.m4a", vec(2)), 2)
        self.assertNotIn("rehacer", v.find(pid))


class OlvidadaAMitadTests(Base):
    """Una persona olvidada mientras se rehacen sus huellas no se sigue calculando en sus otros audios."""

    def test_olvidada_entre_dos_huellas(self):
        v = voices.Voices(self.path)
        manual = {"origen": "manual", "provisional": False}
        alfa = self.ids["Persona Alfa"]
        a1 = self.audio("Proyecto/2026-11-02 Proyecto.wav", {"h2": dict(manual, persona=alfa, segundos=42.5)})
        a2 = self.audio("2026-11-05 Proyecto.m4a", {"h1": dict(manual, persona=alfa, segundos=61.0)})
        calculadas = []

        def calcular(audio, h, side):
            calculadas.append(os.path.basename(audio))
            if len(calculadas) == 1:
                v.forget(alfa)  # «Olvidar» desde la interfaz (el mismo Voices de la app), mientras se calcula
            return vec(len(calculadas)), 40.0
        out = voices.rehacer_huellas(v, self.buscar_en(a1, a2), calcular)
        self.assertEqual(calculadas, ["2026-11-02 Proyecto.wav"])
        self.assertEqual(out["rehechas"], 0)
        self.assertIsNone(voices.Voices(self.path).find(alfa))

    def test_olvidada_mientras_se_busca_el_audio(self):
        v = voices.Voices(self.path)
        manual = {"origen": "manual", "provisional": False}
        yo = self.ids["Yo"]
        a = self.audio("2026-11-01 Semanal.wav", {"h1": dict(manual, persona=yo, segundos=95.0)})
        calculadas = []

        def buscar(nombre):  # en la app, buscar espera a que el PC este tranquilo (puede ser mucho rato)
            if nombre == "2026-11-01 Semanal.wav":
                v.forget(yo)
            return [a] if nombre == "2026-11-01 Semanal.wav" else []
        voices.rehacer_huellas(v, buscar, lambda audio, h, side: calculadas.append(h) or (vec(1), 1.0))
        self.assertEqual(calculadas, [])


class CuentaLogTests(Base):
    """Una huella que no se calcula porque el hablante ya no es de esa persona (se corrigió, se volvió a
    identificar o la app solo la propuso) no cuenta como «sin su reunión»."""

    def test_corregida_no_es_sin_audio(self):
        v = voices.Voices(self.path)
        manual = {"origen": "manual", "provisional": False}
        a1 = self.audio("2026-11-01 Semanal.wav", {"h1": dict(manual, persona=self.ids["Yo"], segundos=95.0)})
        alfa = dict(manual, persona=self.ids["Persona Alfa"], segundos=42.5)
        a2 = self.audio("Proyecto/2026-11-02 Proyecto.wav", {"h2": alfa})
        # Beta solo propuesta por la app en la suya (no a mano): no hay hablante de Beta
        a3 = self.audio("2026-11-03 Cliente.wav", {"h1": {"persona": self.ids["Persona Beta"], "origen": "huella",
                                                          "provisional": True, "segundos": 30.0}})

        def calcular(audio, h, side):  # la de Alfa se corrigió mientras se esperaba: (None, None)
            return (None, None) if "Proyecto" in audio else (vec(1), 90.0)
        out = voices.rehacer_huellas(v, self.buscar_en(a1, a2, a3), calcular)
        self.assertEqual(out, {"rehechas": 1, "sin_audio": 1, "fallidas": 0, "corregidas": 2})


class SidecarHomonimoTests(Base):
    """Dos reuniones con el mismo nombre de fichero en dos carpetas, las dos con sidecar de antes del 07/11
    (sin «origen») y la persona en un hablante con los segundos de la huella: no se sabe cuál es; no se elige."""

    def test_dos_homonimos_de_antes_no_se_elige(self):
        v = voices.Voices(self.path)
        yo = self.ids["Yo"]
        a1 = self.audio("A/2026-11-01 Semanal.wav", {"h1": {"persona": yo, "segundos": 95.0}})
        a2 = self.audio("B/2026-11-01 Semanal.wav", {"h3": {"persona": yo, "segundos": 95.2}})
        calculadas = []
        voices.rehacer_huellas(v, self.buscar_en(a1, a2), lambda audio, h, side: calculadas.append(h) or (vec(1), 1.))
        self.assertEqual(calculadas, [])
        self.assertIn("2026-11-01 Semanal.wav", [x["reunion"] for pid, x in v.pendientes() if pid == yo])

    def test_un_homonimo_sin_la_persona_no_estorba(self):
        v = voices.Voices(self.path)
        yo = self.ids["Yo"]
        a1 = self.audio("A/2026-11-01 Semanal.wav", {"h1": {"persona": yo, "segundos": 95.0}})
        a2 = self.audio("B/2026-11-01 Semanal.wav", {"h3": {"persona": None, "segundos": 95.0}})
        calculadas = []
        voices.rehacer_huellas(v, self.buscar_en(a1, a2), lambda audio, h, side: calculadas.append(h) or (vec(1), 1.))
        self.assertEqual(calculadas, ["h1"])

    def test_a_mano_y_de_antes_vale_la_de_a_mano(self):
        v = voices.Voices(self.path)
        yo = self.ids["Yo"]
        a1 = self.audio("A/2026-11-01 Semanal.wav", {"h1": {"persona": yo, "segundos": 95.0}})
        a2 = self.audio("B/2026-11-01 Semanal.wav", {"h3": {"persona": yo, "segundos": 95.0, "origen": "manual"}})
        calculadas = []
        voices.rehacer_huellas(v, self.buscar_en(a1, a2), lambda audio, h, side: calculadas.append(
            (os.path.basename(os.path.dirname(audio)), h)) or (vec(1), 1.))
        self.assertEqual(calculadas, [("B", "h3")])


class RetencionResumenTests(RehacerBase):
    """Rehacer huellas no espera a un resumen (poco: en la nube o el agente del PC), pero sí a lo que encadena una
    transcripción. Las retenciones de la reunión se descuentan por retención de resumen, no por reunión."""

    def correr(self, job, mientras):
        jobs = self.app.jobs
        jobs.queues, jobs.on_idle = {"resumen": queue.Queue()}, None
        vistos, fin = [], threading.Event()

        def resumir(j):
            vistos.extend(mientras(j))
            j.status = "done"
            fin.set()
        jobs._run_summary = resumir
        threading.Thread(target=jobs._worker, args=("resumen",), daemon=True).start()
        jobs.queues["resumen"].put(job)
        self.assertTrue(fin.wait(10))
        for _ in range(200):  # el hilo suelta la reunion justo despues
            if not (getattr(jobs, "held", None) or {}).get(job.path):
                break
            threading.Event().wait(0.01)
        return vistos

    def test_resumen_y_a_la_vez_lo_que_encadena_su_transcripcion(self):
        job = types.SimpleNamespace(path="x.wav", kind="summary", status="queued", live=False, finished=None)
        self.app.jobs.list = [job]

        def mientras(j):
            j.status = "running"
            solo = self.app._rehacer_ocupado()
            self.app.jobs._hold("x.wav")  # p. ej. el directo de esa reunion, hasta encadenar voces y resumen
            otro = self.app._rehacer_ocupado()
            self.app.jobs._release("x.wav")
            return [solo, otro]
        self.assertEqual(self.correr(job, mientras), [None, "transcribiendo"])
        self.assertIsNone(self.app._rehacer_ocupado())

    def test_resumen_terminado_escribiendo_sus_destinos(self):
        job = types.SimpleNamespace(path="x.wav", kind="summary", status="queued", live=False, finished=None)
        self.app.jobs.list = [job]

        def mientras(j):
            j.status = "done"  # ya resumido: escribe los destinos con la reunion aun retenida
            return [self.app._rehacer_ocupado()]
        self.assertEqual(self.correr(job, mientras), [None])
        self.assertEqual(getattr(self.app.jobs, "held_resumen", {}), {})


class UnaHuellaPorHablanteTests(Base):
    """Dos «Recordar» de la misma persona en dos hablantes de la misma reunión, o en dos reuniones con el mismo nombre
    de fichero, son dos huellas (antes, una). La misma voz dos veces sigue siendo una, también tras un corte."""

    def dos_de_yo(self, segundos=(95.0, 300.0)):
        d = leer(self.path)
        yo = d["personas"][0]
        yo["huellas"] = [dict(yo["huellas"][0], segundos=s, fecha=f"2026-11-0{i + 1}T10:00:00")
                         for i, s in enumerate(segundos)]
        escribir(self.path, d)
        return voices.Voices(self.path), self.ids["Yo"]

    def test_dos_hablantes_de_la_misma_reunion(self):
        v, yo = self.dos_de_yo()
        m = {"persona": yo, "origen": "manual", "provisional": False}
        a = self.audio("2026-11-01 Semanal.wav", {"h1": dict(m, segundos=95.0), "h3": dict(m, segundos=300.0)})
        calculadas = []
        out = voices.rehacer_huellas(v, self.buscar_en(a), lambda au, h, s: calculadas.append(h) or (vec(len(
            calculadas)), 1.0))
        self.assertEqual(sorted(calculadas), ["h1", "h3"])
        self.assertEqual(out["rehechas"], 2)
        p = v.find(yo)
        self.assertEqual(len(p["huellas"]), 2)
        self.assertNotIn("rehacer", p)

    def test_dos_reuniones_con_el_mismo_nombre(self):
        v, yo = self.dos_de_yo((95.0, 95.0))
        m = {"persona": yo, "origen": "manual", "provisional": False}
        a1 = self.audio("A/2026-11-01 Semanal.wav", {"h1": dict(m, segundos=95.0)})
        a2 = self.audio("B/2026-11-01 Semanal.wav", {"h2": dict(m, segundos=95.0)})
        calculadas = []
        voices.rehacer_huellas(v, self.buscar_en(a1, a2), lambda au, h, s: calculadas.append(
            (os.path.basename(os.path.dirname(au)), h)) or (vec(len(calculadas)), 1.0))
        self.assertEqual(calculadas, [("A", "h1"), ("B", "h2")])
        self.assertEqual(len(v.find(yo)["huellas"]), 2)

    def test_la_misma_voz_dos_veces_es_una(self):
        v, yo = self.dos_de_yo((95.0, 95.0))
        a = self.audio("2026-11-01 Semanal.wav", {"h1": {"persona": yo, "origen": "manual", "segundos": 95.0}})
        calculadas = []
        voices.rehacer_huellas(v, self.buscar_en(a), lambda au, h, s: calculadas.append(h) or (vec(1), 1.0))
        self.assertEqual(calculadas, ["h1"])
        self.assertEqual(len(v.find(yo)["huellas"]), 1)
        self.assertNotIn("rehacer", v.find(yo))

    def test_cortada_la_primera_cada_una_con_su_fecha(self):
        v, yo = self.dos_de_yo()
        m = {"persona": yo, "origen": "manual", "provisional": False}
        a = self.audio("2026-11-01 Semanal.wav", {"h1": dict(m, segundos=95.0), "h3": dict(m, segundos=300.0)})
        n = [0]

        def calcular(au, h, s):
            n[0] += 1
            if n[0] == 1:
                raise MemoryError("cortada")
            return vec(n[0]), {"h1": 90.0, "h3": 290.0}[h]
        voices.rehacer_huellas(v, self.buscar_en(a), calcular)
        voices.rehacer_huellas(v, self.buscar_en(a), calcular)  # la vuelta siguiente
        p = v.find(yo)
        self.assertNotIn("rehacer", p)
        self.assertEqual(sorted((h["fecha"], h["segundos"]) for h in p["huellas"]),
                         [("2026-11-01T10:00:00", 90.0), ("2026-11-02T10:00:00", 290.0)])


class SinSuReunionTests(Base):
    """Una huella por rehacer cuya reunión ya no está en la biblioteca (ni en la nube, ni con el audio en la papelera,
    ni movida a otra carpeta) deja de buscarse pasados SIN_REUNION_DIAS desde que se vio que faltaba. Sin saber si
    está (existe None), nunca."""

    def pasar(self, v, dias, existe, audios=()):
        hoy = voices.time.time() + dias * 86400
        with unittest.mock.patch.object(voices.time, "time", return_value=hoy):
            return voices.rehacer_huellas(v, self.buscar_en(*audios), lambda a, h, s: (vec(1), 1.0), existe=existe)

    def reuniones(self, v, pid):
        return sorted(x["reunion"] for q, x in v.pendientes() if q == pid)

    def test_deja_de_buscarse_pasados_los_dias(self):
        v = voices.Voices(self.path)
        alfa = self.ids["Persona Alfa"]
        en_la_biblioteca = {"2026-11-02 Proyecto.wav"}  # (en la nube: está, aunque no se pueda oír)
        self.pasar(v, 0, en_la_biblioteca.__contains__)
        self.pasar(v, voices.SIN_REUNION_DIAS - 1, en_la_biblioteca.__contains__)
        self.assertEqual(self.reuniones(v, alfa), ["2026-11-02 Proyecto.wav", "2026-11-05 Proyecto.m4a"])
        self.pasar(v, voices.SIN_REUNION_DIAS + 1, en_la_biblioteca.__contains__)
        self.assertEqual(self.reuniones(v, alfa), ["2026-11-02 Proyecto.wav"])
        # nombres, consentimiento y las demas personas, intactos (en disco)
        ahora = {p["id"]: p for p in leer(self.path)["personas"]}
        self.assertEqual({p["nombre"] for p in ahora.values()}, {p["nombre"] for p in self.antes["personas"]})
        self.assertEqual(ahora[alfa].get("consentimiento"), self.antes["personas"][1].get("consentimiento"))

    def test_si_vuelve_la_cuenta_empieza_de_cero(self):
        v = voices.Voices(self.path)
        yo = self.ids["Yo"]
        self.pasar(v, 0, lambda r: False)
        self.pasar(v, 10, lambda r: r == "2026-11-01 Semanal.wav")  # ha vuelto (p. ej. se volvio a conectar su disco)
        self.pasar(v, voices.SIN_REUNION_DIAS + 1, lambda r: False)
        self.assertEqual(self.reuniones(v, yo), ["2026-11-01 Semanal.wav"])

    def test_sin_saber_si_esta_nunca(self):
        v = voices.Voices(self.path)
        self.pasar(v, 0, None)
        self.pasar(v, 10 * voices.SIN_REUNION_DIAS, None)
        self.assertEqual(len(v.pendientes()), 4)

    def test_con_su_audio_no_se_marca(self):
        v = voices.Voices(self.path)
        yo = self.ids["Yo"]
        a = self.audio("2026-11-01 Semanal.wav", {"h1": {"persona": self.ids["Persona Beta"], "origen": "manual"}})
        self.pasar(v, 0, lambda r: False, [a])  # el audio esta (con otro hablante): no es «sin su reunion»
        self.pasar(v, voices.SIN_REUNION_DIAS + 1, lambda r: False, [a])
        self.assertEqual(self.reuniones(v, yo), ["2026-11-01 Semanal.wav"])


class SinSuReunionAppTests(RehacerBase):
    """En la app: lo que está en la biblioteca (aunque no se pueda oír) no se marca; lo que no está, sí."""

    def test_al_arrancar(self):
        self.app.rehacer_huellas()
        d = {p["nombre"]: p for p in voices.Voices(self.voces).personas()}
        marcas = {(p["nombre"], x["reunion"]): "sin_reunion_desde" in x
                  for p in d.values() for x in p.get("rehacer") or []}
        # la del 5 (Alfa) ya no esta; la del 3 si (Beta solo propuesta por la app: se queda por rehacer, sin marca)
        self.assertEqual(marcas, {("Persona Alfa", "2026-11-05 Proyecto.m4a"): True,
                                  ("Persona Beta", "2026-11-03 Cliente.wav"): False})
        hoy = voices.time.time() + (voices.SIN_REUNION_DIAS + 1) * 86400
        with unittest.mock.patch.object(voices.time, "time", return_value=hoy):
            self.app.jobs._voices = None
            self.app.rehacer_huellas()
        d = {p["nombre"]: p for p in voices.Voices(self.voces).personas()}
        self.assertNotIn("rehacer", d["Persona Alfa"])
        self.assertEqual(len(d["Persona Alfa"]["huellas"]), 1)
        self.assertEqual([x["reunion"] for x in d["Persona Beta"]["rehacer"]], ["2026-11-03 Cliente.wav"])

    def test_con_una_carpeta_que_no_se_puede_leer_no_cuenta(self):
        """Una carpeta de reuniones conectada que no se puede leer (disco externo, OneDrive sin montar): la reunión que
        no sale puede estar ahí. Mientras dure, ni se marca ni deja de buscarse, aunque pasen SIN_REUNION_DIAS; cuando
        vuelve a leerse, la cuenta empieza entonces."""
        disco = os.path.join(self.tmp, "Disco externo")  # no existe: desconectado
        server.LINKS["x1"] = {"name": "Disco externo", "path": disco}

        def marcas():
            d = {p["nombre"]: p for p in voices.Voices(self.voces).personas()}
            return {(p["nombre"], x["reunion"]): "sin_reunion_desde" in x
                    for p in d.values() for x in p.get("rehacer") or []}
        self.app.rehacer_huellas()
        self.assertEqual(marcas(), {("Persona Alfa", "2026-11-05 Proyecto.m4a"): False,
                                    ("Persona Beta", "2026-11-03 Cliente.wav"): False})
        hoy = voices.time.time() + (voices.SIN_REUNION_DIAS + 1) * 86400
        with unittest.mock.patch.object(voices.time, "time", return_value=hoy):
            self.app.jobs._voices = None
            self.app.rehacer_huellas()
        self.assertIn(("Persona Alfa", "2026-11-05 Proyecto.m4a"), marcas())  # sigue por rehacer
        os.makedirs(disco)  # vuelve (y la reunión tampoco está ahí): ahora sí se apunta
        self.app.jobs._voices = None
        self.app.rehacer_huellas()
        self.assertTrue(marcas()[("Persona Alfa", "2026-11-05 Proyecto.m4a")])

    def test_una_marca_de_antes_no_vence_con_la_carpeta_sin_leer(self):
        """Con la marca ya puesta (la dejaba igual el código anterior con el disco desconectado), mientras la carpeta
        no se puede leer no vence; si la reunión vuelve con ella, la marca se quita."""
        self.app.rehacer_huellas()  # se apunta la del 5 (Alfa)
        disco = os.path.join(self.tmp, "Disco externo")
        server.LINKS["x1"] = {"name": "Disco externo", "path": disco}
        hoy = voices.time.time() + (voices.SIN_REUNION_DIAS + 1) * 86400
        with unittest.mock.patch.object(voices.time, "time", return_value=hoy):
            self.app.jobs._voices = None
            self.app.rehacer_huellas()
        d = {p["nombre"]: p for p in voices.Voices(self.voces).personas()}
        self.assertEqual([x["reunion"] for x in d["Persona Alfa"].get("rehacer") or []], ["2026-11-05 Proyecto.m4a"])
        os.makedirs(disco)  # vuelve el disco, y la reunión con él
        self.wav("Proyecto/2026-11-05 Proyecto.m4a", seconds=0.5)
        self.app.library.at = 0
        self.app.jobs._voices = None
        self.app.rehacer_huellas()
        d = {p["nombre"]: p for p in voices.Voices(self.voces).personas()}
        self.assertFalse(any("sin_reunion_desde" in x for x in d["Persona Alfa"].get("rehacer") or []))


class EsperaPorMemoriaEntreArranquesTests(RehacerBase):
    """Un PC que vive con 0,8-1 GB libres y sesiones cortas: lo esperado por memoria se suma entre arranques (con
    REHACER_MEMORIA_MAX_S sumados, se empieza con REHACER_MIN_LIBRE_TRAS), sin acercar el tope de la tanda."""

    def sesion(self, app, base_gb, cierra_s):
        import app_voces
        import carga
        reloj, vivos, lanzados = [0.0], [0], []

        def dormir(seg):
            reloj[0] += seg
            if reloj[0] >= cierra_s:
                app.jobs.closing = True  # se cierra Tenca

        def memoria():
            return 8 * carga.GB, int((base_gb - 0.26 * vivos[0]) * carga.GB)

        def sv(rel, h, cancel=None, **kw):
            lanzados.append(rel)
            return self.speaker_vector(rel, h)
        app.jobs.speaker_vector, app.jobs.closing = sv, False
        ocupado, poca = self._carga[0], self._carga[1]
        with unittest.mock.patch.object(carga, "ocupado", ocupado), \
                unittest.mock.patch.object(carga, "poca_memoria", poca), \
                unittest.mock.patch.object(carga, "memoria", memoria), \
                unittest.mock.patch.object(carga, "cpu", lambda *a, **k: None), \
                unittest.mock.patch.object(app_voces, "_ahora", lambda: reloj[0]), \
                unittest.mock.patch.object(app_voces, "_dormir", dormir), \
                unittest.mock.patch.object(app_voces, "REHACER_PASO_S", 15.0), \
                unittest.mock.patch.object(app_voces, "log"):
            app.rehacer_huellas()
        return lanzados

    def test_dos_sesiones_cortas_suman(self):
        self.assertEqual(self.sesion(self.app, 0.85, 400), [])  # menos de REHACER_MEMORIA_MAX_S: aun no
        otra = self.nueva_app()  # el siguiente arranque
        otra.jobs.speaker_vector = self.speaker_vector
        self.assertEqual(len(self.sesion(otra, 0.85, 400)), 2)

    def test_con_memoria_de_sobra_no_cambia_nada(self):
        self.assertEqual(len(self.sesion(self.app, 1.2, 400)), 2)
        import app_voces
        self.assertEqual(app_voces.Voces._tanda_nueva()["mem"], 0.0)


class CopiaAntesDeMigrarTests(Base):
    """Al migrar un voces.json de otro modelo, el fichero de antes se guarda aparte (el .bak cambia en cada guardado):
    queda una vuelta atrás a mano. Con huellas dentro: se va con «Olvidar», «Olvidar todo» y «Son la misma persona»."""

    def copia(self):
        return self.path + voices.COPIA_MODELO_ANTERIOR

    def bytes_de(self, p):
        with open(p, "rb") as f:
            return f.read()

    def test_la_copia_es_el_fichero_de_antes_aunque_se_guarde_despues(self):
        v = voices.Voices(self.path)
        v.rehecha(self.ids["Yo"], "2026-11-01 Semanal.wav", vec(1))
        v.rehecha(self.ids["Persona Alfa"], "2026-11-02 Proyecto.wav", vec(2))
        self.assertEqual(self.bytes_de(self.copia()), self.bytes_de(VIEJO))
        self.assertNotEqual(self.bytes_de(self.path + ".bak"), self.bytes_de(VIEJO))  # (lo de siempre)
        voices.Voices(self.path)  # ya migrado: no la toca
        self.assertEqual(self.bytes_de(self.copia()), self.bytes_de(VIEJO))

    def test_recuperado_del_bak(self):
        os.replace(self.path, self.path + ".bak")  # una escritura cortada de antes: solo esta la copia
        voices.Voices(self.path)
        self.assertEqual(self.bytes_de(self.copia()), self.bytes_de(VIEJO))

    def test_sin_modelo_anterior_no_hay_copia(self):
        v = voices.Voices(os.path.join(self.tmp, "nuevo.json"))
        v.create("Alguien")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "nuevo.json") + voices.COPIA_MODELO_ANTERIOR))

    def test_olvidar_se_la_lleva(self):
        for olvidar in (lambda v: v.forget(self.ids["Persona Beta"]), lambda v: v.forget_all(),
                        lambda v: v.merge(self.ids["Persona Alfa"], self.ids["Persona Beta"])):
            shutil.copy(VIEJO, self.path)
            v = voices.Voices(self.path)
            self.assertTrue(os.path.isfile(self.copia()))
            olvidar(v)
            self.assertFalse(os.path.exists(self.copia()))


class DescargaModeloTests(unittest.TestCase):
    """La descarga del modelo de huellas: dos procesos (o dos hilos) a la vez no comparten el .part, y un modelo que no
    se puede quitar ni sustituir (en Windows, abierto por «Quién habla en directo») da un error claro sin dejar nada."""

    BUENO = b"modelo de huellas bueno " * 4000

    def setUp(self):
        import hashlib
        self.tmp = tempfile.mkdtemp(prefix="tenca-voces-descarga-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.d = voices.models_dir(self.tmp)
        os.makedirs(self.d)
        seg = dict(voices.MODELS[0])
        self.m = dict(voices.MODELS[1], size=len(self.BUENO), sha256=hashlib.sha256(self.BUENO).hexdigest())
        p = unittest.mock.patch.object(voices, "MODELS", (seg, self.m))
        p.start()
        self.addCleanup(p.stop)
        with open(os.path.join(self.d, seg["name"]), "wb") as f:
            f.write(b"seg")
        self.emb = os.path.join(self.d, self.m["name"])
        self.gets = []

    def restos(self):
        return sorted(n for n in os.listdir(self.d) if n.endswith(".part"))

    def test_dos_descargas_a_la_vez(self):
        juntos = threading.Barrier(2)

        class Lenta(_Resp):
            def iter_content(self, n):
                for i, trozo in enumerate(super().iter_content(n)):
                    if i == 1:
                        juntos.wait(5)  # las dos van por la mitad a la vez
                    yield trozo
        errores = []

        def bajar():
            try:
                voices.ensure_models(self.tmp)
            except Exception as e:
                errores.append(repr(e))
        with unittest.mock.patch("requests.get", lambda url, **kw: self.gets.append(url) or Lenta(self.BUENO)):
            hilos = [threading.Thread(target=bajar) for _ in range(2)]
            for h in hilos:
                h.start()
            for h in hilos:
                h.join(20)
        self.assertEqual(errores, [])
        with open(self.emb, "rb") as f:
            self.assertEqual(f.read(), self.BUENO)
        self.assertEqual(self.restos(), [])

    def test_otro_proceso_lo_instala_mientras(self):
        # el otro ya lo ha puesto y lo tiene abierto: sustituirlo fallaria en Windows; el suyo ya vale
        reales = os.replace

        class Otro(_Resp):
            def iter_content(inner, n):
                for i, trozo in enumerate(_Resp.iter_content(inner, n)):
                    if i == 1:
                        with open(self.emb, "wb") as f:
                            f.write(self.BUENO)
                    yield trozo

        def replace(a, b):
            if os.path.normcase(b) == os.path.normcase(self.emb):
                raise PermissionError(13, "en uso", b)
            return reales(a, b)
        with unittest.mock.patch("requests.get", lambda url, **kw: Otro(self.BUENO)), \
                unittest.mock.patch.object(voices.os, "replace", replace):
            voices.ensure_models(self.tmp)
        self.assertEqual(self.restos(), [])
        self.assertTrue(voices.models_ready(self.tmp))

    def test_abierto_y_estropeado_no_se_baja_en_balde(self):
        malo = bytearray(self.BUENO)
        malo[3] ^= 1
        with open(self.emb, "wb") as f:
            f.write(bytes(malo))
        reales_remove, reales_replace = os.remove, os.replace

        def remove(p):  # Windows: un fichero abierto no se puede borrar
            if os.path.normcase(p) == os.path.normcase(self.emb):
                raise PermissionError(13, "en uso", p)
            return reales_remove(p)

        def replace(a, b):
            if os.path.normcase(b) == os.path.normcase(self.emb):
                raise PermissionError(13, "en uso", b)
            return reales_replace(a, b)
        with unittest.mock.patch("requests.get", lambda url, **kw: self.gets.append(url) or _Resp(self.BUENO)), \
                unittest.mock.patch.object(voices.os, "remove", remove), \
                unittest.mock.patch.object(voices.os, "replace", replace):
            with self.assertRaises(voices.VoicesError) as e:
                voices.ensure_models(self.tmp)
        self.assertIn("en uso", str(e.exception))
        self.assertEqual(self.gets, [])
        self.assertEqual(self.restos(), [])

    def test_no_se_puede_sustituir_error_claro_y_sin_restos(self):
        reales = os.replace

        def replace(a, b):
            if os.path.normcase(b) == os.path.normcase(self.emb):
                raise PermissionError(13, "en uso", b)
            return reales(a, b)
        with unittest.mock.patch("requests.get", lambda url, **kw: _Resp(self.BUENO)), \
                unittest.mock.patch.object(voices.os, "replace", replace):
            with self.assertRaises(voices.VoicesError):
                voices.ensure_models(self.tmp)
        self.assertEqual(self.restos(), [])

    def test_un_part_viejo_se_limpia_y_uno_de_ahora_no(self):
        import time
        viejo = os.path.join(self.d, os.path.basename(self.m["urls"][0]) + ".part")  # el nombre fijo de antes
        otro = os.path.join(self.d, os.path.basename(self.m["urls"][0]) + ".999999.1.part")  # otro proceso, ahora
        seg = os.path.join(self.d, "segmentation.onnx.1234.5.part")  # lo extraido del tarball, de un corte
        for p in (viejo, otro, seg):
            with open(p, "wb") as f:
                f.write(b"a medias")
        hace = time.time() - 2 * 3600
        os.utime(viejo, (hace, hace))
        os.utime(seg, (hace, hace))
        with unittest.mock.patch("requests.get", lambda url, **kw: _Resp(self.BUENO)):
            voices.ensure_models(self.tmp)
        self.assertEqual(self.restos(), [os.path.basename(otro)])

    def test_el_modelo_de_antes_se_quita(self):
        # una instalacion de antes del 15/11/2026: el modelo de huellas de entonces (40 MB) ya no lo usa nada
        with open(self.emb, "wb") as f:
            f.write(self.BUENO)
        viejo = os.path.join(self.d, "nemo_en_titanet_small.onnx")
        for p in (viejo, viejo + ".part", viejo + voices.VERIFICADO_EXT):  # también su sha256 ya comprobado
            with open(p, "wb") as f:
                f.write(b"titanet")
        with unittest.mock.patch("requests.get", lambda url, **kw: self.gets.append(url) or _Resp(self.BUENO)):
            voices.ensure_models(self.tmp)
        self.assertEqual(self.gets, [])
        self.assertFalse(os.path.exists(viejo + voices.VERIFICADO_EXT))
        self.assertEqual(sorted(n for n in os.listdir(self.d) if not n.endswith(voices.VERIFICADO_EXT)),
                         sorted(["segmentation.onnx", self.m["name"]]))


if __name__ == "__main__":
    unittest.main()
