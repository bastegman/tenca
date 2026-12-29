# -*- coding: utf-8 -*-
"""Qué pasa con el audio de cada reunión (conservar.py, app_conservar.py): «Guardar» (por defecto), «Guardar 15
días» o «Borrar al terminar», por reunión. Borrar quita solo el audio, a la papelera y nunca en firme, y solo cuando la
reunión está transcrita entera y resumida y nada de la app la usa; nunca mientras se graba. Los textos se quedan y la
reunión sigue en la biblioteca con su ruta (la marca <nombre>.audio.json). Con dobles: sin Windows (la papelera es
DATA_DIR/papelera), salvo PapeleraWindowsTests."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unicodedata
import unittest
from datetime import datetime
from unittest import mock

from support import TempTree, bare_jobs, server, srt_text, wav_bytes, FakeJob  # noqa: F401

import app_carpetas  # noqa: E402
import conservar  # noqa: E402
import engines  # noqa: E402
import mcp_tenca  # noqa: E402
import plan as grabar_plan  # noqa: E402

WINDOWS = sys.platform == "win32"


def settings_store(tmp, **extra):
    st = server.Store(os.path.join(tmp, "settings.json"), server.DEFAULT_SETTINGS)
    if extra:
        st.update(lambda d: d.update(extra))
    return st


def make_app(t, **st):
    a = server.App.__new__(server.App)
    a.settings = settings_store(t.tmp, **st)
    a.rec_lock, a.notes_lock, a.rec, a.monitor = threading.Lock(), threading.Lock(), None, None
    a.library = server.Library(server.Durations(os.path.join(t.data_dir, "durations.json")))
    a.transcripts = server.Transcripts()
    a.jobs = bare_jobs([])
    a.jobs.settings, a.jobs.voice_vectors, a.jobs.started = a.settings, {}, []
    a.jobs.refresh_prompt = lambda rel: None
    a.jobs.schedule_outputs = lambda rel, delay=4.0: None
    a.jobs.forget_outputs = lambda rel: 0
    a.jobs.outputs_moved = lambda old, new, folder=False: None
    return a


RESUMEN = ("---\nmodelo: x\ngenerado: 2026-11-15 10:00\n---\n\n## Resumen\nTodo bien.\n## Próximos pasos\n"
           "- [ ] Ana: informe\n")


class Base(TempTree):
    def setUp(self):
        super().setUp()
        self.a = make_app(self)
        self._log = mock.patch.object(server, "log")
        self._log.start()
        self.addCleanup(self._log.stop)

    def reunion(self, rel="Alfa/2026-11-15 10-00-00 - Comité.wav", segundos=120.0, texto=True, resumen=True,
                pol=None, hace_dias=0, notas="Notas mías"):
        p = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(wav_bytes(segundos, rate=8000, channels=1))
        base = os.path.splitext(p)[0]
        if texto:
            self.write(os.path.relpath(base + ".srt", self.root), srt_text([(0, segundos - 1, "Hola a todos.")]))
            self.write(os.path.relpath(base + ".txt", self.root), "Hola a todos.\n")
        if resumen:
            self.write(os.path.relpath(base + ".resumen.md", self.root), RESUMEN)
        props = {"titulo": "Comité"}
        if pol:
            props["audio"] = pol
        self.write(os.path.relpath(base + ".md", self.root), server.dump_notes(props, notas))
        if hace_dias:
            t = time.time() - hace_dias * 86400
            os.utime(p, (t, t))
        self.a.library.at = 0
        return rel, p

    def entrada(self, rel):
        self.a.library.refresh()
        return self.a.library.find(rel)

    def en_papelera(self):
        d = os.path.join(self.data_dir, "papelera")
        return sorted(f for _, _, fs in os.walk(d) for f in fs) if os.path.isdir(d) else []


# ----------------------------------------------------------------------------- lógica pura

class PoliticaTests(unittest.TestCase):
    def test_politica_tal_como_venga(self):
        for v, esperado in (("borrar", "borrar"), ("Borrar al terminar", "borrar"), ("15-dias", "15-dias"),
                            ("15 días", "15-dias"), ("Guardar 15 días", "15-dias"), ("guardar", "guardar"),
                            ("", "guardar"), (None, "guardar"), ("basura", "guardar"), ("30 días", "guardar"),
                            # lo dudoso se guarda
                            ("borrar nunca", "guardar"), ("150 días", "guardar"), ("15 días no", "guardar"),
                            ("15-11-2026 reunion.wav", "guardar"), ("BORRAR", "borrar"), ("15dias", "15-dias")):
            self.assertEqual(conservar.politica(v), esperado, v)

    def test_debe_borrar(self):
        base = {"txt": True, "srt": True, "partial": False, "duration": 600.0, "tx_end": 590.0, "has_summary": True,
                "mtime": time.time(), "cloud": False}
        f = conservar.debe_borrar
        self.assertEqual(f(base, "guardar"), (False, None))
        self.assertEqual(f(base, "borrar"), (True, None))
        self.assertEqual(f(dict(base, sin_audio=True), "borrar"), (False, None))
        self.assertEqual(f(dict(base, recording=True), "borrar"), (False, "grabando"))
        self.assertEqual(f(dict(base, txt=False, srt=False), "borrar"), (False, "sin_texto"))
        self.assertEqual(f(dict(base, partial=True), "borrar"), (False, "a_medias"))
        self.assertEqual(f(dict(base, duration=None), "borrar"), (False, "a_medias"))
        self.assertEqual(f(dict(base, has_summary=False), "borrar"), (False, "sin_resumen"))
        self.assertEqual(f(dict(base, cloud=True), "borrar"), (False, "nube"))
        self.assertEqual(f(base, "15-dias"), (False, "plazo"))
        viejo = dict(base, mtime=time.time() - 16 * 86400)
        self.assertEqual(f(viejo, "15-dias"), (True, None))
        self.assertEqual(f(dict(base, mtime=time.time() - 14 * 86400), "15-dias"), (False, "plazo"))
        # sin resumen no se borra aunque haya pasado el plazo
        self.assertEqual(f(dict(viejo, has_summary=False), "15-dias"), (False, "sin_resumen"))
        # el texto tiene que llegar de verdad al final. Sin saberse completa, a menos de 60 s (la
        # etiqueta «a medias» tolera un 5 %: 6 min en 2 h); con huecos de un directo, nunca
        larga = dict(base, duration=7200.0, tx_end=6850.0)
        self.assertEqual(f(larga, "borrar"), (False, "a_medias"))
        self.assertEqual(f(dict(larga, _completa=True), "borrar"), (True, None))
        self.assertEqual(f(dict(base, _completa=True, _huecos=True), "borrar"), (False, "huecos"))
        self.assertEqual(f(dict(base, srt=False), "borrar"), (False, "a_medias"))  # solo .txt: sin saber hasta dónde
        self.assertEqual(f(dict(base, srt=False, _completa=True), "borrar"), (True, None))
        # «Quién habla» a medias (lo de mientras se grababa) espera a que se identifique entero
        self.assertEqual(f(dict(base, speakers={"n": 2, "parcial": True}), "borrar"), (False, "voces"))
        self.assertEqual(f(dict(base, speakers={"n": 2, "parcial": False}), "borrar"), (True, None))

    def test_plazo_y_publico(self):
        t = datetime(2026, 11, 1, 18, 30).timestamp()
        self.assertEqual(conservar.publico({"mtime": t, "txt": True}, {"audio": "15 días"}),
                         {"audio_pol": "15-dias", "audio_hasta": "2026-11-16T18:30", "audio_espera": "a_medias"})
        self.assertEqual(conservar.publico({"mtime": t}, {}), {"audio_pol": "guardar"})

    def test_el_plan_y_conservar_dicen_lo_mismo(self):
        """plan.CONSERVAR (copiado, plan no importa conservar) tiene las mismas políticas."""
        self.assertEqual(tuple(grabar_plan.CONSERVAR), conservar.POLITICAS)
        # «No borrar» se llama igual en la línea del plan de la tarjeta que en sus opciones (antes,
        # «No se borra» en una y «No borrar» en la otra)
        self.assertEqual(grabar_plan.CONSERVAR["guardar"], conservar.TEXTOS["guardar"])

    def test_safe_reunion(self):
        with self.assertRaises(server.ApiError):
            server.safe("no/existe.wav", "reunion")


# ----------------------------------------------------------------------------- la reunión sin su audio

class SinAudioTests(Base):
    def borrar(self, rel, p, pol="borrar"):
        a = self.entrada(rel)
        return conservar.borrar_audio(p, a, pol, server.to_recycle_bin)

    def test_quita_solo_el_audio_y_la_reunion_sigue(self):
        rel, p = self.reunion()
        marca = self.borrar(rel, p)
        self.assertFalse(os.path.exists(p))
        if not WINDOWS:  # a la papelera: fuera de Windows, DATA_DIR/papelera (en Windows, la de verdad)
            self.assertEqual(self.en_papelera(), [os.path.basename(p)])
        base = os.path.splitext(p)[0]
        for e in (".srt", ".txt", ".md", ".resumen.md", ".audio.json"):
            self.assertTrue(os.path.isfile(base + e), e)
        self.assertEqual((marca["fase"], marca["ext"], marca["duracion_s"]), ("borrado", ".wav", 120.0))
        a = self.entrada(rel)
        self.assertIsNotNone(a, "la reunión sigue en la biblioteca con la misma ruta")
        self.assertTrue(a["sin_audio"])
        self.assertEqual((a["duration"], a["has_summary"], a["srt"], a["partial"]), (120.0, True, True, False))
        self.assertTrue(a["audio_borrado"])
        # sus textos no salen como documentos sueltos
        tree = self.a.tree({})["tree"]
        alfa = next(f for f in tree["folders"] if f["name"] == "Alfa")
        self.assertEqual(alfa["docs"], [])
        self.assertEqual([x["path"] for x in alfa["audios"]], [rel])

    def test_lo_que_lee_textos_funciona_y_lo_que_necesita_el_audio_lo_dice(self):
        rel, p = self.reunion()
        self.borrar(rel, p)
        self.assertEqual(self.a.transcript({"path": rel})["kind"], "srt")
        self.assertTrue(self.a.summary_get({"path": rel})["exists"])
        self.assertEqual(self.a.notes_get({"path": rel})["body"].strip(), "Notas mías")
        self.a.notes_save({"path": rel, "body": "Notas nuevas"})
        self.assertIn("Notas nuevas", server.read_text(os.path.splitext(p)[0] + ".md"))
        self.assertEqual(self.a.speakers_get({"path": rel})["exists"], False)
        jobs = server.Jobs.__new__(server.Jobs)
        jobs.list, jobs.lock, jobs.settings, jobs.library = [], threading.Lock(), self.a.settings, self.a.library
        jobs.voice_vectors = {}
        for llamar in (lambda: jobs.submit([rel], "rapido", None), lambda: jobs.start_live(rel),
                       lambda: jobs.speaker_vector(rel, "h1")):
            with self.assertRaises(server.ApiError) as cm:
                llamar()
            self.assertIn("papelera", cm.exception.msg)
            self.assertEqual(cm.exception.code, 409)
        with mock.patch.object(jobs, "voices_on", return_value=True):
            with self.assertRaises(server.ApiError) as cm:
                jobs.submit_voices(rel)
        self.assertIn("papelera", cm.exception.msg)
        with self.assertRaises(server.ApiError):  # escuchar: no existe el archivo
            server.safe(rel, "file")
        # y no se puede volver a poner una política de borrar en una que ya no tiene audio
        with self.assertRaises(server.ApiError):
            self.a.notes_save({"path": rel, "props": {"audio": "borrar"}})

    def test_mover_y_renombrar_sin_audio(self):
        rel, p = self.reunion()
        self.borrar(rel, p)
        os.makedirs(os.path.join(self.root, "Beta"))
        r = self.a.move({"path": rel, "folder": "Beta", "name": "2026-11-15 10-00-00 - Otro"})
        self.assertEqual(r["path"], "Beta/2026-11-15 10-00-00 - Otro.wav")
        for e in (".srt", ".txt", ".md", ".resumen.md", ".audio.json"):
            self.assertTrue(os.path.isfile(os.path.join(self.root, "Beta", "2026-11-15 10-00-00 - Otro" + e)), e)
        self.assertFalse(os.path.exists(os.path.dirname(p) + "/2026-11-15 10-00-00 - Comité.audio.json"))
        a = self.entrada(r["path"])
        self.assertTrue(a and a["sin_audio"])
        # a una carpeta con un audio de ese nombre, no (la marca acabaría siendo de otro audio)
        otro = os.path.join(self.root, "Alfa", "2026-11-15 10-00-00 - Otro.wav")
        with open(otro, "wb") as f:
            f.write(wav_bytes(1.0, rate=8000, channels=1))
        with self.assertRaises(server.ApiError):
            self.a.move({"path": r["path"], "folder": "Alfa"})

    def test_eliminar_una_sin_audio(self):
        rel, p = self.reunion()
        self.borrar(rel, p)
        out = self.a.delete({"path": rel})
        self.assertEqual(out["count"], 5)  # sus textos y la marca, a la papelera
        self.assertIsNone(self.entrada(rel))

    def test_su_carpeta_de_reunion_sigue_siendo_suya(self):
        rel, p = self.reunion("Alfa/2026-11-15 Comité/2026-11-15 10-00-00 - Comité.wav")
        server.carpetas_reunion().add("Alfa/2026-11-15 Comité")
        self.assertEqual(server.own_meeting_dir(p), os.path.dirname(p))
        self.borrar(rel, p)
        self.assertEqual(server.own_meeting_dir(p), os.path.dirname(p))

    def test_mostrar_en_carpeta_senala_lo_que_queda(self):
        rel, p = self.reunion()
        self.borrar(rel, p)
        import app_carpetas
        with mock.patch.object(server.subprocess, "Popen") as po, mock.patch.object(app_carpetas, "WINDOWS", False), \
                mock.patch.object(app_carpetas, "sys", mock.Mock(platform="darwin")):  # el del Mac: «open -R»
            self.a.reveal({"path": rel})
        self.assertEqual(po.call_args[0][0], ["open", "-R", os.path.normpath(os.path.splitext(p)[0] + ".txt")])

    def test_si_la_papelera_falla_no_queda_marca(self):
        rel, p = self.reunion()
        a = self.entrada(rel)

        def falla(paths, aviso_firme=False):
            raise server.ApiError("No se pudo mandar a la papelera (¿archivo en uso?).")
        with self.assertRaises(server.ApiError):
            conservar.borrar_audio(p, a, "borrar", falla)
        self.assertTrue(os.path.isfile(p))
        self.assertFalse(os.path.exists(conservar.marca_de(p)))

    def test_la_papelera_se_pide_avisando_si_fuera_en_firme(self):
        rel, p = self.reunion()
        pedido = []
        conservar.borrar_audio(p, self.entrada(rel), "borrar",
                               lambda paths, aviso_firme=False: (pedido.append(aviso_firme), os.remove(paths[0])))
        self.assertEqual(pedido, [True])

    def test_una_marca_con_otra_extension_es_un_wav(self):
        rel, p = self.reunion()
        os.remove(p)
        self.write(os.path.relpath(conservar.marca_de(p), self.root), json.dumps({"ext": ".md", "fase": "borrado"}))
        a = self.entrada(rel)
        self.assertEqual((a["ext"], a["path"]), (".wav", rel))
        tree = self.a.tree({})["tree"]
        self.assertEqual(next(f for f in tree["folders"] if f["name"] == "Alfa")["docs"], [])

    def test_rehacer_huellas_no_cuenta_con_una_sin_audio(self):
        """La huella de «Recordar» se rehace oyendo la reunión: una cuyo audio está en la papelera no se busca (la
        persona queda «sin su reunión» y conserva su nombre), en vez de fallar en cada arranque."""
        rel, p = self.reunion()
        voices_ = __import__("voices")
        voices_.write_sidecar(voices_.sidecar_path(p), {"version": 1, "tramos": [{"inicio": 0, "fin": 5, "h": "h1"}],
                                                        "hablantes": {"h1": {"segundos": 5}}})
        self.borrar(rel, p)
        self.a.library.at = 0
        visto = []

        def rehacer(v, buscar, calcular, cancelled, **kw):
            visto.append(buscar(os.path.basename(p)))
            return {"rehechas": 0, "sin_audio": 1, "fallidas": 0}
        self.a.jobs.voices_on = lambda: True
        self.a.jobs._voices = mock.Mock(pendientes=lambda: [{"id": "p1"}])
        self.a.jobs.closing = False
        with mock.patch.object(voices_, "available", return_value=(True, "")), \
                mock.patch.object(voices_, "models_ready", return_value=True), \
                mock.patch.object(voices_, "rehacer_huellas", rehacer), \
                mock.patch.object(self.a, "_rehacer_esperar", lambda c: None, create=True):
            self.a._rehacer_huellas()
        self.assertEqual(visto, [[]])

    def test_scan_no_se_cae_con_una_marca_rota_ni_ajena(self):
        """Una marca rota, o un «.audio.json» de otro programa, no hace una reunión: sus textos salen como
        documentos."""
        rel, p = self.reunion()
        os.remove(p)
        for contenido in ("{esto no es json", json.dumps({"formato": "de otro programa"})):
            self.write(os.path.relpath(conservar.marca_de(p), self.root), contenido)
            self.a.library.at = 0
            self.assertIsNone(self.entrada(rel))
            alfa = next(f for f in self.a.tree({})["tree"]["folders"] if f["name"] == "Alfa")
            self.assertIn(os.path.basename(os.path.splitext(p)[0] + ".txt"), [d["name"] for d in alfa["docs"]])


# ----------------------------------------------------------------------------- el vigilante

class VigiaTests(Base):
    def test_borrar_al_terminar_con_texto_y_resumen(self):
        rel, p = self.reunion(pol="borrar")
        self.assertEqual(self.a.audio_repaso(), 1)
        self.assertFalse(os.path.exists(p))
        self.assertTrue(self.entrada(rel)["sin_audio"])
        self.assertEqual(self.a.audio_repaso(), 0)  # ya no hay nada que hacer

    def test_guardar_no_borra_nunca(self):
        rel, p = self.reunion(hace_dias=40)
        self.assertEqual(self.a.audio_repaso(), 0)
        self.assertTrue(os.path.isfile(p))

    def test_espera_al_resumen(self):
        rel, p = self.reunion(pol="borrar", resumen=False)
        self.assertEqual(self.a.audio_repaso(), 0)
        self.assertTrue(os.path.isfile(p))
        self.write(os.path.relpath(os.path.splitext(p)[0] + ".resumen.md", self.root), RESUMEN)
        self.a.library.at = 0
        self.assertEqual(self.a.audio_repaso(), 1)

    def test_espera_a_la_transcripcion_entera(self):
        rel, p = self.reunion(pol="borrar", segundos=900)
        self.write(os.path.relpath(os.path.splitext(p)[0] + ".srt", self.root), srt_text([(0, 60, "Hola.")]))
        self.a.library.at = 0
        self.assertTrue(self.entrada(rel)["partial"])
        self.assertEqual(self.a.audio_repaso(), 0)
        self.assertTrue(os.path.isfile(p))

    def test_quince_dias(self):
        rel, p = self.reunion("Alfa/a.wav", pol="15-dias", hace_dias=14)
        rel2, p2 = self.reunion("Alfa/b.wav", pol="15-dias", hace_dias=16)
        self.assertEqual(self.a.audio_repaso(), 1)
        self.assertTrue(os.path.isfile(p))
        self.assertFalse(os.path.exists(p2))
        self.assertEqual(json.loads(server.read_text(conservar.marca_de(p2)))["politica"], "15-dias")

    def test_nunca_mientras_se_graba(self):
        rel, p = self.reunion(pol="borrar")
        # la grabadora de la app
        self.a.rec = mock.Mock(alive=lambda: True)
        self.assertEqual(self.a.audio_repaso(), 0)
        self.a.rec = None
        # un directo (también el de OBS)
        self.a.jobs.list.append(FakeJob("otra.wav", status="running", live=True))
        self.assertEqual(self.a.audio_repaso(), 0)
        self.a.jobs.list.clear()
        # OBS grabando otra reunión (sin directo)
        self.wav("obs.wav", 3.0, open_header=True)
        self.a.library.at = 0
        self.assertEqual(self.a.audio_repaso(), 0)
        self.assertTrue(os.path.isfile(p))
        os.remove(os.path.join(self.root, "obs.wav"))
        self.a.library.at = 0
        self.assertEqual(self.a.audio_repaso(), 1)

    def test_no_mientras_la_app_la_usa(self):
        rel, p = self.reunion(pol="borrar")
        j = FakeJob(rel, kind="voces", status="queued")
        self.a.jobs.list.append(j)
        self.assertEqual(self.a.audio_repaso(), 0)
        self.a.jobs.list.clear()
        self.a.jobs._pending().set(rel)  # repaso final pendiente de un cierre
        self.assertEqual(self.a.audio_repaso(), 0)
        self.a.jobs._pending().set(rel, False)
        self.a._movs().set(rel, {"to": "Beta", "next": 0})  # un movimiento pendiente
        self.assertEqual(self.a.audio_repaso(), 0)
        self.a._movs().pop(rel)
        self.assertEqual(self.a.audio_repaso(), 1)

    def test_no_mientras_quien_habla_espera_a_reintentarse(self):
        """«Borrar al terminar» con «Quién habla» fallado por falta de memoria: el audio no se borra mientras espera el
        reintento (sin él ya no se podría); reintentado (un trabajo en marcha), tampoco; si ya no se reintenta,
        sí."""
        rel, p = self.reunion(pol="borrar")
        sm = self.a.jobs._sin_memoria()
        sm["pend"].add(rel)
        self.assertEqual(self.a.audio_repaso(), 0)
        self.assertTrue(os.path.isfile(p))
        self.assertEqual(self.a.audio_estado(self.entrada(rel)), (False, "voces"))
        sm["pend"].discard(rel)  # el reintento: un trabajo de voces en marcha
        self.a.jobs.list.append(FakeJob(rel, kind="voces", status="running"))
        self.assertEqual(self.a.audio_repaso(), 0)
        self.a.jobs.list.clear()
        self.assertEqual(self.a.audio_repaso(), 1)  # sin reintento pendiente: como siempre

    def test_la_espera_del_reintento_sobrevive_a_cerrar_tenca(self):
        """Con la espera guardada en disco, al abrir Tenca otra vez el audio sigue sin borrarse (reverificación)."""
        rel, p = self.reunion(pol="borrar")
        self.a.jobs._sin_memoria()["pend"].add(rel)
        self.a.jobs._sin_memoria_guardar()
        del self.a.jobs.__dict__["_voces_sin_memoria"]  # lo que había en memoria se pierde al cerrar
        self.assertEqual(self.a.audio_repaso(), 0)
        self.assertTrue(os.path.isfile(p))

    def test_sin_papelera_o_no_cabe_se_queda_y_se_dice(self):
        rel, p = self.reunion(pol="borrar")
        with mock.patch.object(conservar, "papelera_motivo", return_value="grande"):
            self.assertEqual(self.a.audio_repaso(), 0)
        self.assertTrue(os.path.isfile(p))
        self.assertFalse(os.path.exists(conservar.marca_de(p)))
        self.assertEqual(self.entrada(rel)["audio_no"], "grande")
        self.assertEqual(self.a.audio_repaso(), 0)  # no se repite en cada repaso…
        self.a.notes_save({"path": rel, "props": {"audio": "borrar"}})  # …hasta que se vuelve a elegir (o se reabre)
        self.assertEqual(self.a.audio_repaso(), 1)  # ya cabe
        self.assertNotIn(rel, self.a.library.audio_no)

    def test_cerrada_a_medio_borrar(self):
        """La app se cerró con la marca «borrando» y el audio aún en su sitio: la marca sobra y se vuelve a mirar."""
        rel, p = self.reunion(pol="borrar")
        with open(conservar.marca_de(p), "w", encoding="utf-8") as f:
            json.dump({"fase": "borrando", "ext": ".wav"}, f)
        self.assertEqual(self.a.audio_repaso(), 0)
        self.assertFalse(os.path.exists(conservar.marca_de(p)))
        self.assertEqual(self.a.audio_repaso(), 1)

    def test_sacado_de_la_papelera_se_guarda(self):
        rel, p = self.reunion(pol="borrar")
        with open(p, "rb") as f:
            audio = f.read()
        self.assertEqual(self.a.audio_repaso(), 1)
        with open(p, "wb") as f:  # «Restaurar» de la papelera: el mismo audio vuelve a su sitio
            f.write(audio)
        self.a.library.at = 0
        self.assertEqual(self.a.audio_repaso(), 0)
        self.assertTrue(os.path.isfile(p))
        self.assertFalse(os.path.exists(conservar.marca_de(p)))
        a = self.entrada(rel)
        self.assertFalse(a.get("sin_audio"))
        self.assertEqual(a["audio_pol"], "guardar")
        self.assertEqual(self.a.audio_repaso(), 0)

    def test_cambiar_la_politica_despierta_al_vigilante(self):
        rel, p = self.reunion()
        self.a.notes_save({"path": rel, "props": {"audio": "Borrar al terminar"}})
        self.assertTrue(self.a._audio_evento().is_set())
        self.assertIn("audio: borrar", server.read_text(os.path.splitext(p)[0] + ".md"))
        self.a.notes_save({"path": rel, "props": {"audio": "guardar"}})
        # desde el 29/11/2026 «No borrar» se escribe (sin la clave, la reunión es de las de antes)
        self.assertIn("audio: guardar", server.read_text(os.path.splitext(p)[0] + ".md"))

    def test_quedar_libre_despierta_al_vigilante(self):
        self.a._al_quedar_libre("x.wav")
        self.assertTrue(self.a._audio_evento().is_set())

    def test_main_arranca_el_vigilante(self):
        with open(os.path.join(os.path.dirname(server.__file__), "server.py"), encoding="utf-8") as f:
            self.assertIn("target=Handler.app.audio_vigia", f.read())

    def test_otra_carpeta_vinculada_de_red_no(self):
        """papelera_motivo fuera de Windows siempre deja (DATA_DIR/papelera); en Windows lo prueba la CI."""
        self.assertIsNone(conservar.papelera_motivo(__file__, 10))


class ReunionExcluidaMovidaTests(Base):
    """Una carpeta de reunión excluida para los asistentes de IA (MCP) que se renombra o se mueve desde Tenca: se crea
    otra carpeta en el disco, pero es la suya y no falta."""

    def test_renombrar_y_mover(self):
        d = "2026-12-02 Comité"
        self.reunion("Alfa/2026-12-01 10-00-00 - Alfa.wav", 2.0)
        rel, _ = self.reunion(f"{d}/2026-12-02 10-00-00 - Comité.wav", 2.0)
        server.carpetas_reunion().add(d)
        self.assertEqual(self.a.mcp_ajuste({"excluidas": [d]})["faltan"], [])
        for b, queda in (({"folder": "", "name": "2026-12-02 10-00-00 - Dirección"}, "2026-12-02 Dirección"),
                         ({"folder": "Alfa"}, "Alfa/2026-12-02 Dirección")):
            with self.subTest(queda):
                rel = self.a.move(dict(b, path=rel))["path"]
                st = self.a.mcp_ajuste(None)
                self.assertEqual((st["excluidas"], st["faltan"]), ([queda], []))
        # y si ya faltaba antes de moverla, sigue faltando
        st = os.path.join(self.root, "Alfa", "2026-12-02 Dirección")
        os.rename(st, st + " vieja")
        shutil.copytree(st + " vieja", st)
        self.assertTrue(self.a.mcp_ajuste(None)["faltan"])
        self.a.move({"path": rel, "folder": ""})
        self.assertEqual([f["path"] for f in self.a.mcp_ajuste(None)["faltan"]], ["2026-12-02 Dirección"])


class RelojDelDirectoTests(Base):
    """Primera grabación, con el modelo aún cargando: el directo no mira lo grabado hasta que termina su trozo."""

    def test_el_reloj_y_en_vivo_los_dice_la_grabadora(self):
        rel, p = self.reunion("2026-12-05 10-00-00.wav", 2.0)
        otra, _ = self.reunion("2026-12-05 11-00-00.wav", 2.0)
        viva = [True]
        self.a.rec = types.SimpleNamespace(path=p, status={"t": 82.04}, alive=lambda: viva[0])

        def trabajos():
            base = {"live": True, "recording": True, "recorded": 28.0, "status": "running"}
            jobs = [dict(base, path=rel), dict(base, path=otra), {"path": rel, "status": "running"}]
            with mock.patch.object(self.a.jobs, "snapshot", return_value=jobs):
                return [(j.get("recording"), j.get("recorded")) for j in self.a.jobs_list({})["jobs"]]
        self.assertEqual(trabajos(), [(True, 82.0), (True, 28.0), (None, None)])
        viva[0] = False  # se cortó sola
        self.assertEqual(trabajos(), [(False, 82.0), (True, 28.0), (None, None)])
        viva[0] = True  # «Parar»: la grabadora desaparece
        self.a.rec.stop, self.a.rec.timeline = lambda: 84.31, lambda: None
        self.a.rec_stop({})
        self.assertIsNone(self.a.rec)
        self.assertEqual(trabajos(), [(False, 84.3), (True, 28.0), (None, None)])


class SaleDeUnaOcultaTests(Base):
    """Sacar una reunión de una carpeta oculta a los asistentes de IA (MCP) la deja a su vista: el servidor no la mueve
    sin que se confirme, venga de donde venga la petición (arrastrar, «Mover», «Cambiar» en pleno directo)."""

    def setUp(self):
        super().setUp()
        for d in ("RRHH/2025", "Clientes"):
            os.makedirs(os.path.join(self.root, d))
        self.rel, self.p = self.reunion("RRHH/2026-12-01 10-00-00 - Entrevista.wav", 2.0)
        self.a.mcp_ajuste({"activado": True, "excluidas": ["RRHH"]})

    def las_ve(self):
        """Lo que ve de verdad un asistente: las reuniones de la biblioteca del MCP."""
        with mock.patch.object(mcp_tenca, "datos_dir", return_value=self.data_dir):
            return sorted(r["id"] for r in mcp_tenca.Biblioteca().reuniones(self.a.settings.get()))

    def test_pregunta_antes_y_solo_se_mueve_con_el_si(self):
        for f, b in ((self.a.move, {"path": self.rel, "folder": "Clientes"}),
                     (self.a.move, {"path": self.rel, "folder": ""}),
                     (self.a.move, {"path": self.rel, "folder": "Clientes", "visible": "false"}),
                     (self.a.destino, {"path": self.rel, "folder": "Clientes"}),
                     (self.a.destino, {"path": self.rel, "folder_abs": os.path.join(self.root, "Clientes")})):
            with self.subTest(b=b):
                r = f(b)
                self.assertEqual(r["path"], self.rel)
                self.assertEqual((r["confirmar"]["de"], r["confirmar"]["activado"]), ("RRHH", True))
                self.assertTrue(os.path.isfile(self.p))
                self.assertEqual(self.las_ve(), [])
        self.assertEqual(r["confirmar"]["a"], "Clientes")
        r = self.a.move({"path": self.rel, "folder": "Clientes", "visible": True})
        self.assertTrue(r["a_la_vista"])
        self.assertEqual(self.las_ve(), [r["path"]])

    def test_no_pregunta_si_sigue_igual(self):
        otra, _ = self.reunion("Clientes/2026-12-02 10-00-00 - Comité.wav", 2.0)
        r = {}
        for rel, b in ((self.rel, {"folder": "RRHH", "name": "2026-12-01 10-00-00 - Otra"}),  # renombrar
                       (None, {"folder": "RRHH/2025"}),  # a otra oculta
                       (otra, {"folder": ""}),  # nunca estuvo oculta
                       (None, {"folder": "rrhh"} if os.path.isdir(os.path.join(self.root, "rrhh"))
                        else {"folder": "RRHH"})):  # de visible a oculta
            rel = rel or r["path"]
            with self.subTest(b=b, rel=rel):
                r = self.a.move(dict(b, path=rel))
                self.assertNotIn("confirmar", r)
                self.assertNotIn("a_la_vista", r)
        self.a.mcp_ajuste({"excluidas": []})
        self.assertNotIn("confirmar", self.a.move({"path": r["path"], "folder": "Clientes"}))

    def test_la_oculta_renombrada_fuera_de_la_app(self):
        """RRHH pasa a llamarse Personas en el Finder: hasta que se revise, sacar algo de ahí también pregunta."""
        vista, _ = self.reunion("Clientes/2026-12-02 10-00-00 - Comité.wav", 2.0)
        self.assertEqual(self.las_ve(), [vista])
        os.rename(os.path.join(self.root, "RRHH"), os.path.join(self.root, "Personas"))
        rel = "Personas/" + os.path.basename(self.rel)
        for f in (self.a.move, self.a.destino):
            self.assertEqual(f({"path": rel, "folder": "Clientes"})["confirmar"]["de"], "Personas")
        r = self.a.move({"path": rel, "folder": "Personas", "name": "2026-12-01 10-00-00 - Otra"})  # en su sitio, no
        self.assertNotIn("confirmar", r)
        self.assertNotIn("confirmar", self.a.move({"path": vista, "folder": ""}))  # ya se veía
        os.rename(os.path.join(self.root, "Personas"), os.path.join(self.root, "RRHH"))
        self.assertEqual(self.las_ve(), [os.path.basename(vista)])

    def test_un_enlace_dentro_de_la_oculta_que_lleva_a_una_visible(self):
        try:
            os.symlink(os.path.join(self.root, "Clientes"), os.path.join(self.root, "RRHH", "Fuera"))
        except OSError:
            self.skipTest("sin permiso para crear enlaces")
        self.assertIn("confirmar", self.a.move({"path": self.rel, "folder": "RRHH/Fuera"}))
        self.assertEqual(self.las_ve(), [])

    def test_la_exclusion_sigue_al_renombrar_con_tildes_de_otra_forma(self):
        nfc, nfd = "Dirección", unicodedata.normalize("NFD", "Dirección")
        for disco, ajuste, nuevo in ((nfd, nfc, "Uno"), (nfc, nfd, "Dos")):
            with self.subTest(disco=ascii(disco)):
                rel, _ = self.reunion(f"{disco}/2026-12-05 10-00-00 - Sueldos.wav", 2.0)
                self.a.mcp_ajuste({"excluidas": [ajuste, ajuste + "/2025"]})
                self.a.rename_folder({"path": disco, "name": nuevo})
                self.assertEqual(sorted(self.a.settings.get()["mcp_excluidas"]), [nuevo, nuevo + "/2025"])
                self.assertIn("confirmar", self.a.move({"path": f"{nuevo}/{os.path.basename(rel)}", "folder": ""}))

    def test_la_carpeta_de_la_reunion(self):
        """Con su propia carpeta: si está dentro de una oculta, se pregunta. Si la oculta es la suya, la exclusión va
        con ella, menos al sacarla de ahí."""
        d = "RRHH/2026-12-03 Despido"
        rel, _ = self.reunion(f"{d}/2026-12-03 10-00-00 - Despido.wav", 2.0)
        server.carpetas_reunion().add(d)
        self.assertEqual(self.a.move({"path": rel, "folder": "Clientes"})["confirmar"]["de"], "RRHH")
        self.assertNotIn("confirmar", self.a.move({"path": rel, "folder": "RRHH/2025"}))
        d = "2026-12-04 Sueldos"
        rel, _ = self.reunion(f"{d}/2026-12-04 10-00-00 - Sueldos.wav", 2.0)
        server.carpetas_reunion().add(d)
        self.a.mcp_ajuste({"excluidas": ["RRHH", d]})
        rel = self.a.move({"path": rel, "folder": "Clientes"})["path"]
        self.assertEqual((rel.split("/")[0], self.las_ve()), ("Clientes", []))
        self.write("Clientes/2026-12-04 Sueldos/tabla.txt", "algo más")
        r = self.a.move({"path": rel, "folder": "Clientes"})
        self.assertIn("confirmar", r)

    def test_por_un_enlace_a_la_oculta(self):
        try:
            os.symlink(os.path.join(self.root, "RRHH"), os.path.join(self.root, "Atajo"))
        except OSError:
            self.skipTest("sin permiso para crear enlaces")
        self.assertIn("confirmar", self.a.move({"path": "Atajo/" + os.path.basename(self.rel), "folder": "Clientes"}))

    def test_pendiente_se_pregunta_al_apuntarlo_y_si_se_oculta_despues_no_se_mueve(self):
        with mock.patch.object(self.a, "_ocupada", return_value="Se está transcribiendo"):
            self.assertIn("confirmar", self.a.move({"path": self.rel, "folder": "Clientes"}))
            self.assertIn("confirmar", self.a.destino({"path": self.rel, "folder": "Clientes"}))
            self.assertEqual(self.a.movimientos_publicos()["pendientes"], {})
            otra, p = self.reunion("Clientes/2026-12-02 10-00-00 - Comité.wav", 2.0)
            self.assertTrue(self.a.destino({"path": otra, "folder": ""})["pendiente"])  # nada que preguntar
            self.assertTrue(self.a.destino({"path": self.rel, "folder": "Clientes/", "visible": True})["pendiente"])
        self.a.mcp_ajuste({"excluidas": ["RRHH", "Clientes"]})  # a mitad, se oculta la carpeta de la otra
        with mock.patch.object(app_carpetas, "notify"):
            self.assertEqual(self.a._aplicar_movimientos(), 1)  # RRHH -> Clientes: ahora de oculta a oculta
            self.assertTrue(os.path.isfile(p))
        hechos = {h["de"]: h for h in self.a.movimientos_publicos()["hechos"]}
        self.assertIn("oculta a los asistentes", hechos[otra]["error"])
        self.assertIsNone(hechos[self.rel]["error"])
        self.assertFalse(hechos[self.rel]["a_la_vista"])
        self.assertEqual(self.las_ve(), [])

    def test_pendiente_con_el_si_se_mueve_y_se_dice(self):
        with mock.patch.object(self.a, "_ocupada", return_value="Se está transcribiendo"):
            self.a.move({"path": self.rel, "folder": "Clientes", "visible": True})
        with mock.patch.object(app_carpetas, "notify"):
            self.assertEqual(self.a._aplicar_movimientos(), 1)
        h = self.a.movimientos_publicos()["hechos"][-1]
        self.assertTrue(h["a_la_vista"])
        self.assertEqual(self.las_ve(), [h["a"]])


class Revision1ConservarTests(Base):
    """Casos límite del audio de cada reunión (primera tanda)."""

    def test_un_directo_con_huecos_no_se_borra_hasta_transcribirse_entero(self):
        """El directo en la nube se saltó trozos y el repaso final falló: la reunión se da por completa, pero su
        audio no va a la papelera hasta que una transcripción entera termine bien."""
        rel, p = self.reunion(pol="borrar")
        server.COMPLETE.set(rel)
        jobs = server.Jobs.__new__(server.Jobs)
        jobs.list, jobs.lock, jobs.settings, jobs.library = [], threading.Lock(), self.a.settings, self.a.library
        job = server.Job(rel, os.path.basename(rel), "nube", None)
        job.live, job.recording, job.edits = True, False, {}

        def run(job_, path, opts, write, log):
            job_.live_error = "HTTP 500 de la nube"  # un trozo saltado
            return [(0.0, 5.0, "Hola.")], "es"
        with mock.patch.object(server.live, "run", run), mock.patch.object(jobs, "_final_pass", return_value=True), \
                mock.patch("trabajos.meeting_setup", return_value={"language": None, "prompt": None, "about": ""},
                           create=True):
            jobs.live_worker = jobs.cloud = jobs.summarizer = None
            jobs._run_live(job, p, self.a.settings.get())
        self.assertIn(rel, conservar.huecos())
        self.a.library.at = 0
        self.assertEqual(self.entrada(rel)["audio_espera"], "huecos")
        self.assertEqual(self.a.audio_repaso(), 0)
        self.assertTrue(os.path.isfile(p))
        # «Volver a transcribir» (o el repaso final) que termina bien: ya no hay huecos
        conservar.huecos().set(rel, False)
        self.a.library.at = 0
        self.assertEqual(self.a.audio_repaso(), 1)

    def test_los_huecos_siguen_a_la_reunion(self):
        rel, p = self.reunion()
        conservar.huecos().set(rel)
        os.makedirs(os.path.join(self.root, "Beta"))
        r = self.a.move({"path": rel, "folder": "Beta"})
        self.assertIn(r["path"], conservar.huecos())
        self.assertNotIn(rel, conservar.huecos())
        self.a.delete({"path": r["path"]})
        self.assertNotIn(r["path"], conservar.huecos())

    def test_el_repaso_final_que_falla_encadena_las_voces(self):
        """Si el repaso final falla, el texto del directo sigue con todo lo que encadena, también las voces (antes
        se resumía sin ellas y lo parcial de las voces se quedaba a medias)."""
        src = open(os.path.join(os.path.dirname(server.__file__), "trabajos.py"), encoding="utf-8").read()
        i = src.index("if job.final_pass:  # se queda el texto del directo y, con el, lo que encadena")
        self.assertIn("self._final_pass_over(job.path, keep_live_text=True)", src[i:i + 500])

    def test_todos_sus_audios_a_la_vez(self):
        """Dos audios con el mismo nombre (OBS: .mkv y .mp4) comparten textos y marca: van los dos a la papelera
        (antes, uno; y el otro se tomaba por «vuelto de la papelera» y pasaba a «Guardar»)."""
        rel, p = self.reunion(pol="borrar")
        otro = os.path.splitext(p)[0] + ".m4a"
        with open(otro, "wb") as f:
            f.write(b"\0" * 100)
        self.a.library.at = 0
        self.assertEqual(self.a.audio_repaso(), 1)
        self.assertFalse(os.path.exists(p) or os.path.exists(otro))
        if not WINDOWS:  # (en Windows, la papelera de verdad)
            self.assertEqual(sorted(self.en_papelera()), sorted([os.path.basename(p), os.path.basename(otro)]))
        m = conservar.leer_marca(conservar.marca_de(p))
        self.assertEqual(sorted(m["archivos"]), sorted([os.path.basename(p), os.path.basename(otro)]))
        self.assertEqual(self.a.audio_repaso(), 0)
        self.assertIn("audio: borrar", server.read_text(os.path.splitext(p)[0] + ".md"))

    def test_devuelto_de_la_papelera_con_el_md_bloqueado(self):
        """Si no se puede apuntar «Guardar», la marca se queda y el audio no vuelve a la papelera."""
        rel, p = self.reunion(pol="borrar")
        with open(p, "rb") as f:
            audio = f.read()
        self.assertEqual(self.a.audio_repaso(), 1)
        with open(p, "wb") as f:
            f.write(audio)
        self.a.library.at = 0
        with mock.patch.object(self.a, "notes_save", side_effect=OSError("bloqueado")):
            self.assertEqual(self.a.audio_repaso(), 0)
        self.assertTrue(os.path.isfile(conservar.marca_de(p)))
        self.assertTrue(os.path.isfile(p))
        self.assertEqual(self.a.audio_repaso(), 0)  # ahora sí se apunta y se quita la marca
        self.assertFalse(os.path.exists(conservar.marca_de(p)))
        self.assertTrue(os.path.isfile(p))
        self.assertIn("audio: guardar", server.read_text(os.path.splitext(p)[0] + ".md"))  # escrito

    def test_lo_que_decide_se_relee_del_disco(self):
        """El .md editado a mano a «guardar» justo antes (la carpeta no cambia de fecha) manda."""
        rel, p = self.reunion(pol="borrar")
        self.a.library.refresh()
        md = os.path.splitext(p)[0] + ".md"
        texto = server.read_text(md).replace("audio: borrar", "audio: guardar")
        st = os.stat(md)
        with open(md, "w", encoding="utf-8") as f:
            f.write(texto)
        os.utime(md, (st.st_atime, st.st_mtime))
        self.assertEqual(self.a._audio_borrar(rel), 0)
        self.assertTrue(os.path.isfile(p))

    def test_si_sigue_en_uso_se_dice(self):
        rel, p = self.reunion(pol="borrar")
        en_uso = mock.Mock(side_effect=server.ApiError("No se pudo mandar a la papelera (¿archivo en uso?)."))
        with mock.patch("app_conservar.to_recycle_bin", en_uso):
            for _ in range(3):
                self.assertEqual(self.a.audio_repaso(), 0)
        self.assertEqual(self.entrada(rel)["audio_no"], "en_uso")
        self.assertEqual(self.a.audio_repaso(), 1)  # se sigue intentando: ya no está en uso
        self.assertNotIn(rel, self.a.library.audio_no)

    def test_cambiar_de_carpeta_una_sin_audio(self):
        """«Cambiar» la carpeta (POST /api/reunion/destino) también en una sin audio."""
        rel, p = self.reunion()
        conservar.borrar_audio(p, self.entrada(rel), "borrar", server.to_recycle_bin)
        os.makedirs(os.path.join(self.root, "Beta"))
        r = self.a.destino({"path": rel, "folder": "Beta"})
        self.assertTrue(os.path.isfile(os.path.join(self.root, "Beta", os.path.basename(os.path.splitext(p)[0])
                                                    + ".audio.json")), r)


class Revision2ConservarTests(Base):
    """Casos límite del audio de cada reunión (segunda tanda)."""

    def _directo(self, rel, p, run, final_pass=False):
        jobs = server.Jobs.__new__(server.Jobs)
        jobs.list, jobs.lock, jobs.settings, jobs.library = [], threading.Lock(), self.a.settings, self.a.library
        jobs.live_worker = jobs.cloud = jobs.summarizer = None
        job = server.Job(rel, os.path.basename(rel), "nube", None)
        job.live, job.recording, job.edits = True, False, {}
        with mock.patch.object(server.live, "run", run), \
                mock.patch.object(jobs, "_final_pass", return_value=final_pass), \
                mock.patch.object(jobs, "_after_transcribe"), \
                mock.patch("trabajos.meeting_setup", return_value={"language": None, "prompt": None, "about": ""},
                           create=True):
            jobs._run_live(job, p, self.a.settings.get())
        return job

    def test_un_directo_cortado_o_que_falla_tambien_apunta_los_huecos(self):
        """Los huecos se apuntan acabe como acabe el directo (parado, con error) y un directo reanudado sin
        errores no los quita."""
        rel, p = self.reunion(pol="borrar")

        def cortado(job, path, opts, write, log):
            job.live_error = "HTTP 500"
            raise server.engines.Cancelled()
        self.assertEqual(self._directo(rel, p, cortado).status, "cancelled")
        self.assertIn(rel, conservar.huecos())

        def limpio(job, path, opts, write, log):
            job.live_error = None
            return [(0.0, 5.0, "Hola.")], "es"
        self._directo(rel, p, limpio)
        self.assertIn(rel, conservar.huecos())  # la segunda sesión, sin errores, no los quita
        conservar.huecos().set(rel, False)

        def con_error(job, path, opts, write, log):
            job.live_error = "HTTP 500"
            raise RuntimeError("se cayó")
        with mock.patch.object(server, "log_exc"), mock.patch("trabajos.log_exc"):
            self.assertEqual(self._directo(rel, p, con_error).status, "error")
        self.assertIn(rel, conservar.huecos())

    def test_continuar_no_quita_los_huecos(self):
        """«Continuar» (transcribir desde donde se cortó) no recupera los trozos saltados: solo una transcripción
        desde el principio los quita."""
        src = open(os.path.join(os.path.dirname(server.__file__), "trabajos.py"), encoding="utf-8").read()
        i = src.index("conservar.huecos().set(job.path, False)")
        self.assertIn("if not start:", src[i - 200:i])

    def test_un_audio_json_ajeno_no_se_borra(self):
        """Un «<nombre>.audio.json» de otro programa junto a un audio no es nuestra marca: no se toca (se borraba
        en firme) y ese audio no se manda a la papelera mientras esté."""
        rel, p = self.reunion(pol="borrar")
        ajena = conservar.marca_de(p)
        with open(ajena, "w", encoding="utf-8") as f:
            json.dump({"formato": "de otro programa"}, f)
        self.assertEqual(self.a.audio_repaso(), 0)
        self.assertTrue(os.path.isfile(ajena))
        self.assertTrue(os.path.isfile(p))

    def test_un_audio_json_ajeno_se_dice_en_su_pagina(self):
        """Ese audio se quedaba sin borrar para siempre sin decir por qué: ahora su página lo dice (audio_no
        «marca_ajena»), y al quitar el fichero ajeno se borra como cualquier otro. Con «No borrar» no se dice nada."""
        rel, p = self.reunion("Alfa/a.wav", pol="borrar")
        rel2, p2 = self.reunion("Alfa/b.wav", pol="guardar")
        for x in (p, p2):
            with open(conservar.marca_de(x), "w", encoding="utf-8") as f:
                json.dump({"formato": "de otro programa"}, f)
        self.assertFalse(conservar.marca_ajena(os.path.join(self.root, "Alfa", "c.wav")))  # sin fichero
        self.assertTrue(conservar.marca_ajena(p))
        self.assertEqual(self.a.audio_repaso(), 0)
        self.assertEqual(self.entrada(rel).get("audio_no"), "marca_ajena")
        self.assertIsNone(self.entrada(rel2).get("audio_no"))
        os.remove(conservar.marca_de(p))  # el usuario lo quita: se borra como cualquier otro
        self.a.library.at = 0
        self.assertEqual(self.a.audio_repaso(), 1)
        self.assertFalse(os.path.exists(p))
        self.assertIsNone(self.entrada(rel).get("audio_no"))
        self.assertTrue(os.path.isfile(p2))

    def test_una_marca_de_la_app_no_es_ajena(self):
        rel, p = self.reunion(pol="borrar")
        with open(conservar.marca_de(p), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "fase": "borrando"}, f)
        self.assertFalse(conservar.marca_ajena(p))

    def test_un_no_de_windows_no_se_vuelve_a_preguntar(self):
        """Sin papelera (o Windows preguntó por borrar en firme y se le dijo que no): no se repite en cada repaso;
        cambiar la política lo vuelve a mirar."""
        rel, p = self.reunion(pol="borrar")
        llamadas = []

        def no(paths, aviso_firme=False):
            llamadas.append(paths)
            raise server.ApiError("sin_papelera")
        with mock.patch("app_conservar.to_recycle_bin", no):
            for _ in range(3):
                self.assertEqual(self.a.audio_repaso(), 0)
        self.assertEqual(len(llamadas), 1)
        self.a.notes_save({"path": rel, "props": {"audio": "borrar"}})
        self.assertEqual(self.a.audio_repaso(), 1)

    def test_una_marca_que_no_se_puede_leer_sigue_siendo_la_reunion(self):
        """Una marca que no se puede leer ahora (OneDrive sin conexión) no hace desaparecer la reunión."""
        rel, p = self.reunion()
        conservar.borrar_audio(p, self.entrada(rel), "borrar", server.to_recycle_bin)
        real = conservar.read_text

        def leer(path, *a, **k):
            if path.endswith(".audio.json"):
                raise OSError("sin conexión")
            return real(path, *a, **k)
        with mock.patch.object(conservar, "read_text", leer):
            self.a.library.at = 0
            a = self.entrada(rel)
        self.assertTrue(a and a["sin_audio"])


class Revision3ConservarTests(Base):
    """Casos límite del audio de cada reunión (tercera tanda)."""

    _directo = Revision2ConservarTests._directo

    def test_el_hueco_se_apunta_al_saltarse_el_trozo(self):
        """El trozo saltado se apunta en ese momento (live.run llama a opts["hueco"]), no al salir del directo."""
        import test_directo_auditoria as da
        visto = []
        r = da.run_session([(0.0, 3.4), (4.0, 7.6), (8.2, 13.0)], 13.0, fail_on=(1,),
                           opts_extra={"hueco": lambda: visto.append(True)})
        self.assertIn("HTTP 500", r.job.live_error)
        self.assertEqual(visto, [True])  # una vez, y dentro de live.run (run_session no lo llama)
        r = da.run_session([(0.0, 3.4), (4.0, 7.6), (8.2, 13.0)], 13.0, opts_extra={"hueco": lambda: visto.append(1)})
        self.assertEqual(visto, [True])  # sin trozos saltados, nada

    def test_si_la_app_muere_a_mitad_del_directo_el_hueco_ya_esta_apuntado(self):
        """La app se cierra o se cae con el directo en marcha (no pasa por sus except): el hueco ya está en
        texto_con_huecos.json y el audio no va a la papelera."""
        rel, p = self.reunion(pol="borrar")

        class Muere(BaseException):
            pass

        def salta_y_muere(job, path, opts, write, log):
            job.live_error = "HTTP 500"
            opts["hueco"]()
            raise Muere()
        with self.assertRaises(Muere):
            self._directo(rel, p, salta_y_muere)
        self.assertIn(rel, conservar.Huecos(conservar.huecos().path))  # releído del disco (al volver a abrir)
        self.assertEqual(self.a.audio_repaso(), 0)
        self.assertTrue(os.path.isfile(p))


class RehacerDesdeElPrincipioTests(Base):
    """«Rehacer desde el principio» en pleno directo transcribe la grabación otra vez desde el segundo 0: los trozos
    saltados antes ya no cuentan (live_error) y, si llega al final sin saltarse ninguno, la reunión no tiene huecos
    (antes se quedaban: su audio no iba a la papelera hasta «Volver a transcribir», que tira las correcciones)."""

    _directo = Revision2ConservarTests._directo

    def test_en_live_run_el_reinicio_olvida_los_trozos_saltados(self):
        import test_directo_auditoria as da
        creados, visto = [], []

        class Job(da.DirectoJob):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                creados.append(self)

        def hueco():  # el primer trozo saltado: el usuario pulsa «Rehacer desde el principio»
            if not visto:
                creados[0].restart = True
            visto.append(1)
        with mock.patch.object(da, "DirectoJob", Job):
            r = da.run_session([(0.0, 3.4), (4.0, 7.6), (8.2, 13.0)], 13.0, fail_on=(1,), opts_extra={"hueco": hueco})
        self.assertEqual(visto, [1])
        self.assertTrue(any("rehaciendo desde el principio" in x for x in r.logs), r.logs)
        self.assertIsNone(r.job.live_error)
        self.assertTrue(r.job.desde_cero)
        # sin reiniciar, el trozo saltado sigue contando
        r = da.run_session([(0.0, 3.4), (4.0, 7.6), (8.2, 13.0)], 13.0, fail_on=(1,), opts_extra={"hueco": lambda: 0})
        self.assertTrue(r.job.live_error)
        self.assertFalse(getattr(r.job, "desde_cero", False))

    def test_en_live_run_en_local_un_trozo_saltado_tras_reiniciar_ya_no_es_desde_cero(self):
        # Whisper en local no deja live_error: si tras «Rehacer desde el principio» se salta un trozo (los 2 intentos
        # se cuelgan), live.run pone desde_cero = False y _run_live no quita los huecos (el audio no va a la papelera)
        import test_directo_auditoria as da
        from test_directo import FakeWorker
        creados = []

        class Job(da.DirectoJob):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                self.preset = "medium"  # Whisper en local
                creados.append(self)

        class Colgado(FakeWorker):
            def request(self, req, audio=None, **kw):
                n = len(self.calls)
                if n == 0:  # el primer trozo: el usuario pulsa «Rehacer desde el principio»
                    creados[0].restart = True
                elif n in (1, 2):  # el primero tras reiniciar: los 2 intentos se cuelgan y se salta
                    self.calls.append(None)
                    self.rec.sleep(1.0)
                    raise da.engines.WorkerTimeout("Whisper no responde")
                return super().request(req, audio=audio, **kw)

        spans = [(0.0, 3.4), (4.0, 7.6), (8.2, 11.3), (11.9, 15.0)]
        with mock.patch.object(da, "DirectoJob", Job), \
                mock.patch.object(da, "FakeWorker", Colgado):
            r = da.run_session(spans, 16.0)
        self.assertTrue(any("rehaciendo desde el principio" in x for x in r.logs), r.logs)
        self.assertTrue(any("se salta un trozo" in x for x in r.logs), r.logs)
        self.assertIsNone(r.job.live_error)
        self.assertFalse(r.job.desde_cero)

    def test_entero_desde_cero_quita_los_huecos(self):
        # el estado que dejó el directo antes de reiniciar (texto_con_huecos.json, apuntado al saltarse el trozo)
        rel, p = self.reunion(pol="borrar")
        conservar.huecos().set(rel, True)

        def rehecho(job, path, opts, write, log):
            job.live_error, job.desde_cero = None, True
            return [(0.0, 5.0, "Hola.")], "es"
        self._directo(rel, p, rehecho)
        self.assertNotIn(rel, conservar.Huecos(conservar.huecos().path))

    def test_si_tras_reiniciar_se_salta_otro_los_huecos_se_quedan(self):
        rel, p = self.reunion(pol="borrar")
        conservar.huecos().set(rel, True)

        def salta(job, path, opts, write, log):
            job.desde_cero, job.live_error = True, "HTTP 500"
            return [(0.0, 5.0, "Hola.")], "es"

        def local_saltado(job, path, opts, write, log):
            job.desde_cero, job.live_error = False, None  # Whisper en local se saltó uno (live.run)
            return [(0.0, 5.0, "Hola.")], "es"
        for run in (salta, local_saltado):
            self._directo(rel, p, run)
            self.assertIn(rel, conservar.Huecos(conservar.huecos().path), run.__name__)
        self.assertEqual(self.a.audio_repaso(), 0)
        self.assertTrue(os.path.isfile(p))


class GrabarTests(Base):
    def test_la_tarjeta_y_rec_start(self):
        p = grabar_plan.resolver({}, [], pedido={"cambios": {"conservar": "borrar"}})
        linea = next(l for l in p["lineas"] if l["clave"] == "conservar")
        self.assertEqual((linea["politica"], linea["origen"]), ("borrar", "reunion"))
        self.assertEqual(p["rec"]["conservar"], "borrar")
        # sin cambiarlo, el de Ajustes (de serie, a los 3 días)
        p = grabar_plan.resolver({}, [])
        linea = next(l for l in p["lineas"] if l["clave"] == "conservar")
        self.assertEqual((linea["politica"], linea["origen"], p["rec"]["conservar"]), ("3-dias", "ajustes", "3-dias"))
        p = grabar_plan.resolver({"audio_defecto": "60-dias"}, [])
        self.assertEqual(p["rec"]["conservar"], "60-dias")
        p = grabar_plan.resolver({"audio_defecto": "60-dias"}, [], pedido={"cambios": {"conservar": "guardar"}})
        linea = next(l for l in p["lineas"] if l["clave"] == "conservar")
        self.assertEqual((linea["politica"], linea["origen"]), ("guardar", "reunion"))
        self.assertEqual(grabar_plan.resolver({}, [], pedido={"cambios": {"conservar": "x"}})["rec"]["conservar"],
                         "guardar")  # lo que no se entiende, no borra
        self.assertEqual(grabar_plan.CONSERVAR_DE_SERIE, conservar.AJUSTE_DE_SERIE)
        self.assertEqual(server.DEFAULT_SETTINGS["audio_defecto"], conservar.AJUSTE_DE_SERIE)

    def _rec_start(self, body):
        from test_carpetas import FakeRec
        os.makedirs(os.path.join(self.root, "Alfa"), exist_ok=True)
        self.a.jobs.claimed = set()
        self.a._cortes = mock.Mock()
        with mock.patch.object(server, "RecorderProcess", FakeRec), \
                mock.patch.object(self.a, "_reunion_ahora", return_value=({}, None), create=True):
            try:
                r = self.a.rec_start(body)
            except Exception as e:
                r = {"error": str(e)}
        mds = [os.path.join(d, f) for d, _, fs in os.walk(os.path.join(self.root, "Alfa")) for f in fs
               if f.endswith(".md")]
        return r, mds

    def test_sin_tarjeta_se_sella_con_el_de_ajustes(self):
        # Ctrl+Alt+R o el aviso flotante (sin «conservar»): el de Ajustes en su cabecera
        body = {"mic": "default", "sys": "all", "folder": "Alfa", "live": False, "preset": "medium", "name": "Comité",
                "vocab": ""}
        r, mds = self._rec_start(body)
        self.assertEqual(len(mds), 1, r)
        self.assertIn("audio: 3-dias", server.read_text(mds[0]))

    def test_no_borrar_tambien_se_sella_y_no_cuenta_como_de_antes(self):
        # antes, una nueva con «No borrar» sin clave contaba como «de antes» y
        # «Aplicar a las anteriores» le habría puesto el borrado
        self.a.settings.update(lambda d: d.update(audio_defecto="guardar"))
        body = {"mic": "default", "sys": "all", "folder": "Alfa", "live": False, "preset": "medium", "name": "Comité",
                "vocab": "", "contexto": "Algo"}
        r, mds = self._rec_start(body)
        self.assertEqual(len(mds), 1, r)
        self.assertIn("audio: guardar", server.read_text(mds[0]))
        self.a.rec = None
        self.a.library.at = 0
        self.assertEqual(self.a.audio_anteriores({"pol": "3-dias"})["n"], 0)

    def test_rec_start_lo_escribe_en_el_md(self):
        from test_carpetas import FakeRec
        os.makedirs(os.path.join(self.root, "Alfa"), exist_ok=True)
        body = {"mic": "default", "sys": "all", "folder": "Alfa", "live": False, "preset": "medium", "name": "Comité",
                "vocab": "", "conservar": "15-dias"}
        self.a.jobs.claimed = set()
        self.a._cortes = mock.Mock()
        with mock.patch.object(server, "RecorderProcess", FakeRec), \
                mock.patch.object(self.a, "_reunion_ahora", return_value=({}, None), create=True):
            try:
                r = self.a.rec_start(body)
            except Exception as e:  # sin todo lo de la app, rec_start puede quejarse después de escribir el .md
                r = {"error": str(e)}
        mds = [os.path.join(d, f) for d, _, fs in os.walk(os.path.join(self.root, "Alfa")) for f in fs
               if f.endswith(".md")]
        self.assertEqual(len(mds), 1, r)
        self.assertIn("audio: 15-dias", server.read_text(mds[0]))


class AjusteDeAudioTests(Base):
    """El audio de las reuniones nuevas: borrar al terminar, a los 3, 15 o 60 días o no borrar, desde Ajustes."""

    def test_politicas_nuevas(self):
        for v, esperado in (("3-dias", "3-dias"), ("3 días", "3-dias"), ("Borrar a los 3 días", "3-dias"),
                            ("60-dias", "60-dias"), ("60dias", "60-dias"), ("No borrar", "guardar"),
                            ("Borrar a los 15 días", "15-dias"), ("30-dias", "guardar")):
            self.assertEqual(conservar.politica(v), esperado, v)
        self.assertEqual(conservar.de_ajustes({}), "3-dias")
        self.assertEqual(conservar.de_ajustes({"audio_defecto": "60-dias"}), "60-dias")
        self.assertEqual(conservar.de_ajustes({"audio_defecto": "raro"}), "guardar")

    def test_plazos(self):
        base = {"txt": True, "srt": True, "partial": False, "duration": 600.0, "tx_end": 590.0, "has_summary": True,
                "cloud": False}
        f = conservar.debe_borrar
        for pol, dias in (("3-dias", 3), ("15-dias", 15), ("60-dias", 60)):
            self.assertEqual(f(dict(base, mtime=time.time() - (dias - 0.5) * 86400), pol), (False, "plazo"), pol)
            self.assertEqual(f(dict(base, mtime=time.time() - (dias + 0.5) * 86400), pol), (True, None), pol)
        t = datetime(2026, 11, 1, 18, 30).timestamp()
        self.assertEqual(conservar.publico({"mtime": t, "txt": True}, {"audio": "3-dias"})["audio_hasta"],
                         "2026-11-04T18:30")
        self.assertEqual(conservar.publico({"mtime": t, "txt": True}, {"audio": "60-dias"})["audio_hasta"],
                         "2026-12-31T18:30")

    def test_al_terminar_espera_a_los_nombres_como_mucho_2_h(self):
        base = {"txt": True, "srt": True, "partial": False, "duration": 600.0, "tx_end": 590.0, "has_summary": True,
                "cloud": False, "mtime": time.time() - 600}
        f = conservar.debe_borrar
        sin = dict(base, speakers={"n": 3, "sin_nombre": 2, "sin_nombre_relevantes": 1})
        self.assertEqual(f(sin, "borrar"), (False, "nombres"))
        # solo voces que hablan poco sin nombre: no espera
        self.assertEqual(f(dict(base, speakers={"n": 3, "sin_nombre": 1, "sin_nombre_relevantes": 0}), "borrar"),
                         (True, None))
        self.assertEqual(f(dict(base, speakers=None), "borrar"), (True, None))  # sin «Quién habla»
        self.assertEqual(f(dict(sin, mtime=time.time() - 2 * 3600 - 60), "borrar"), (True, None))  # pasado el tope
        p = conservar.publico(dict(sin, mtime=datetime(2026, 11, 1, 18, 30).timestamp(), duration=600.0),
                              {"audio": "borrar"})
        if p.get("audio_espera") == "nombres":
            self.assertEqual(p["audio_hasta"], "2026-11-01T20:30")
        # los días no esperan nombres: ya pasan de las 2 h
        self.assertEqual(f(dict(sin, mtime=time.time() - 4 * 86400), "3-dias"), (True, None))

    def test_pocas(self):
        import voices
        hs = {"A": {"segundos": 1000.0}, "B": {"segundos": 900.0}, "C": {"segundos": 40.0},
              "D": {"segundos": 8.0, "breve": True}, "varios": {"segundos": 300.0}}
        self.assertEqual(voices.pocas(hs), {"C", "D"})  # 40 s de 1948: 2 %; D, breve
        self.assertEqual(voices.pocas({}), set())
        self.assertEqual(voices.pocas({"A": {}}), set())

    def test_las_de_antes_no_se_tocan_solas(self):
        # el estado que deja c14d041: reuniones sin «audio:» (Guardar), viejas, transcritas y resumidas. Con el valor de
        # Ajustes nuevo (3 días), ninguna va a la papelera hasta que se pida aparte
        rel, p = self.reunion("Alfa/a.wav", hace_dias=40)
        rel2, p2 = self.reunion("Alfa/b.wav", hace_dias=1)
        rel3, p3 = self.reunion("Alfa/c.wav", pol="15-dias", hace_dias=20)  # con la suya: esa sí
        self.assertEqual(self.a.audio_repaso(), 1)
        self.assertTrue(os.path.isfile(p) and os.path.isfile(p2))
        self.assertFalse(os.path.exists(p3))
        ant = self.a.audio_anteriores({"pol": "3-dias"})
        self.assertEqual((ant["n"], ant["ya"]), (2, 1))
        self.assertEqual(ant["bytes"], os.path.getsize(p) + os.path.getsize(p2))
        self.assertEqual(ant["ya_bytes"], os.path.getsize(p))
        # la confirmación con otro número: no se toca nada
        with self.assertRaises(server.ApiError) as e:
            self.a.audio_aplicar({"pol": "3-dias", "n": 5})
        self.assertEqual(e.exception.code, 409)
        self.assertEqual(self.a.audio_repaso(), 0)
        # con el suyo: se apunta y el vigilante manda a la papelera la que ya toca
        self.assertEqual(self.a.audio_aplicar({"pol": "3-dias", "n": 2})["n"], 2)
        self.assertIn("audio: 3-dias", server.read_text(os.path.splitext(p2)[0] + ".md"))
        self.assertEqual(self.a.audio_repaso(), 1)
        self.assertFalse(os.path.exists(p))
        self.assertTrue(os.path.isfile(p2))
        if not WINDOWS:  # en Windows va a la papelera de verdad (la prueba PapeleraWindowsTests)
            self.assertIn("a.wav", " ".join(self.en_papelera()))
        self.assertEqual(self.a.audio_anteriores({"pol": "3-dias"})["n"], 0)

    def test_aplicar_solo_toca_las_de_antes_de_confirmar(self):
        # ni una nueva con «No borrar» (escrito) ni una que llega después
        # de la confirmación (sin clave: copiada a mano)
        rel, p = self.reunion("Alfa/a.wav", hace_dias=40)
        rel2, p2 = self.reunion("Alfa/b.wav", pol="guardar", hace_dias=40)  # «No borrar» elegido: escrito
        ant = self.a.audio_anteriores({"pol": "3-dias"})
        self.assertEqual(ant["n"], 1)
        rel3, p3 = self.reunion("Alfa/c.wav")  # llega después (sin clave)
        t = ant["corte"] + 5
        os.utime(p3, (t, t))
        self.a.library.at = 0
        self.assertEqual(self.a.audio_aplicar({"pol": "3-dias", "n": 1, "corte": ant["corte"]})["n"], 1)
        self.assertIn("audio: 3-dias", server.read_text(os.path.splitext(p)[0] + ".md"))
        self.assertIn("audio: guardar", server.read_text(os.path.splitext(p2)[0] + ".md"))
        self.assertNotIn("audio:", server.read_text(os.path.splitext(p3)[0] + ".md"))

    def test_hoy_no_pide_nombre_para_las_que_hablan_poco(self):
        # «N voces sin nombre» de Hoy (speakers.sin_nombre): la misma regla que el desplegable (voices.pocas)
        rel, p = self.reunion("Alfa/a.wav")
        side = {"version": 1, "tramos": [{"inicio": 0, "fin": 1, "h": "h1"}],
                "hablantes": {"h1": {"segundos": 600.0}, "h2": {"segundos": 500.0}, "h3": {"segundos": 20.0},
                              "h4": {"segundos": 5.0, "breve": True}}}
        server.voices.write_sidecar(server.voices.sidecar_path(p), side)
        self.a.library.at = 0
        sp = self.entrada(rel)["speakers"]
        self.assertEqual((sp["sin_nombre"], sp["sin_nombre_relevantes"]), (2, 2))  # h3 (1,8 %) y h4, no

    def test_aplicar_no_borrar_no_escribe_nada(self):
        rel, p = self.reunion("Alfa/a.wav", hace_dias=40)
        self.assertEqual(self.a.audio_aplicar({"pol": "guardar", "n": 1})["n"], 0)
        self.assertNotIn("audio:", server.read_text(os.path.splitext(p)[0] + ".md"))

    def test_una_guardar_de_antes_se_deja_fuera_con_no_borrar_en_su_pagina(self):
        # «Guardar» elegido en una versión anterior quitaba la clave: esa reunión cuenta como «de antes» (no se
        # distingue; la confirmación lo dice). Lo que la confirmación propone, «No borrar» en su página, la saca: queda
        # escrito, ya no cuenta y «Aplicarles también» no la toca
        rel, p = self.reunion("Alfa/a.wav", hace_dias=40)  # el .md que dejaba el «Guardar» de entonces: sin «audio:»
        rel2, p2 = self.reunion("Alfa/b.wav", hace_dias=40)
        self.assertEqual(self.a.audio_anteriores({"pol": "3-dias"})["n"], 2)
        self.a.notes_save({"path": rel, "props": {"audio": "No borrar"}})
        self.assertIn("audio: guardar", server.read_text(os.path.splitext(p)[0] + ".md"))
        self.a.library.at = 0
        ant = self.a.audio_anteriores({"pol": "3-dias"})
        self.assertEqual(ant["n"], 1)
        self.assertEqual(self.a.audio_aplicar({"pol": "3-dias", "n": 1, "corte": ant["corte"]})["n"], 1)
        self.assertEqual(self.a.audio_repaso(), 1)
        self.assertTrue(os.path.isfile(p))  # la que se dejó fuera conserva su audio
        self.assertFalse(os.path.exists(p2))

    def test_ajustes_y_config(self):
        # save_settings devuelve /api/config: con la App a medias de estos tests, lo que falte se pone de mentira
        self.a.hotkey, self.a.meeting = mock.Mock(ok=True, error=None), None
        try:
            c = self.a.save_settings({"audio_defecto": "15-dias"})
        except AttributeError as e:
            c = None
            self.assertNotIn("audio", str(e))
        self.assertEqual(self.a.settings.get()["audio_defecto"], "15-dias")
        try:
            self.a.save_settings({"audio_defecto": "basura"})
        except AttributeError:
            pass
        self.assertEqual(self.a.settings.get()["audio_defecto"], "15-dias")
        if c is not None:
            self.assertEqual(c["audio_defecto"], "15-dias")
            self.assertEqual(c["audio_politicas"], list(conservar.POLITICAS))


@unittest.skipUnless(WINDOWS, "la papelera de Windows solo existe en Windows")
class PapeleraWindowsTests(unittest.TestCase):
    """De verdad, en la CI de Windows: un disco del PC tiene papelera y el audio acaba en ella (no borrado en firme)."""

    def test_un_archivo_del_disco_va_a_la_papelera(self):
        import tempfile
        import uuid
        d = tempfile.mkdtemp(prefix="tenca-papelera-")
        p = os.path.join(d, f"tenca-prueba-{uuid.uuid4().hex[:8]}.wav")
        with open(p, "wb") as f:
            f.write(wav_bytes(1.0, rate=8000, channels=1))
        self.assertIsNone(conservar.papelera_motivo(p, os.path.getsize(p)))
        server.to_recycle_bin([p], aviso_firme=True)
        self.assertFalse(os.path.exists(p))
        ps = ("$n = (New-Object -ComObject Shell.Application).NameSpace(10).Items() | "
              f"Where-Object {{ $_.Name -like '{os.path.splitext(os.path.basename(p))[0]}*' }}; "
              "if ($n) { 'SI' } else { 'NO' }")
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                             timeout=60).stdout
        self.assertIn("SI", out, "el archivo no está en la papelera de Windows")

    def test_una_ruta_de_red_no_tiene_papelera(self):
        self.assertEqual(conservar.papelera_motivo(r"\\127.0.0.1\c$\no-existe.wav", 10), "sin_papelera")

    def test_lo_que_no_cabe(self):
        import tempfile
        p = os.path.join(tempfile.gettempdir(), "x.wav")
        self.assertEqual(conservar.papelera_motivo(p, 10 ** 15), "grande")


# ----------------------------------------------------------------------------- quién habla mientras se graba

import numpy as np  # noqa: E402

import voces_directo  # noqa: E402
import voices  # noqa: E402

VOCES_DATA = os.environ.get("NOTAS_VOCES_DATA", "")
HAVE_SHERPA = voices.available()[0] if VOCES_DATA else False
HAVE_SAY = bool(shutil.which("say") and shutil.which("afconvert"))


class BloquesFalsos:
    """voices.diarize sin sherpa-onnx: cada bloque da dos grupos que dependen solo de sus muestras (como la
    diarizacion de verdad, que es determinista), con huellas de una «persona» por signo de la media."""

    def __init__(self):
        self.llamadas = []

    def __call__(self, so, paths, threads, shift, umbral, part, t_off, samples16, cb, cancelled):
        self.llamadas.append(round(t_off, 1))
        n = len(part) / voices.SR
        rng = np.random.default_rng(int(abs(int(np.asarray(part[:1000], np.int64).sum())) % 2 ** 31))
        base = rng.standard_normal(voices.DIM).astype(np.float32)
        a = base / np.linalg.norm(base)
        b = -a
        mitad = round(n / 2, 3)
        return [([(t_off, t_off + mitad)], a, mitad), ([(t_off + mitad, t_off + n)], b, n - mitad)]


class DiarizeBloquesTests(TempTree):
    def setUp(self):
        super().setUp()
        self.falsos = BloquesFalsos()
        for p in (mock.patch.object(voices, "_bloque", self.falsos), mock.patch.object(voices, "_sherpa"),
                  mock.patch.object(voices, "models_ready", return_value=True),
                  mock.patch.object(voices, "BLOQUE_S", 10.0), mock.patch.object(voices, "COLA_MIN_S", 3.0)):
            p.start()
            self.addCleanup(p.stop)
        self.cache = os.path.join(self.data_dir, voices.BLOQUES_DIR)
        rng = np.random.default_rng(3)
        self.audio = (rng.standard_normal(int(35 * voices.SR)) * 3000).astype(np.int16)  # 35 s: 3 bloques y medio

    def diar(self, x, **kw):
        return voices.diarize(x, self.data_dir, consolidar=False, **kw)

    def test_sin_rejilla_ni_cache_como_siempre(self):
        self.diar(self.audio)
        self.assertEqual(self.falsos.llamadas, [0.0, 8.8, 17.5, 26.2])  # 4 bloques iguales (35/4), como antes
        self.assertFalse(os.path.isdir(self.cache))

    def test_rejilla_fija(self):
        self.diar(self.audio, rejilla=True)
        self.assertEqual(self.falsos.llamadas, [0.0, 10.0, 20.0, 30.0])

    def test_lo_hecho_mientras_se_graba_no_se_repite_y_da_lo_mismo(self):
        sr = voices.SR
        self.diar(self.audio[:10 * sr], rejilla=True, cache=self.cache)  # min 10 (aqui, s): el primer bloque
        self.diar(self.audio[:20 * sr], rejilla=True, cache=self.cache)  # el segundo, y el primero de la cache
        self.assertEqual(self.falsos.llamadas, [0.0, 10.0])
        final = self.diar(self.audio, rejilla=True, cache=self.cache)  # al terminar: solo lo que faltaba
        self.assertEqual(self.falsos.llamadas, [0.0, 10.0, 20.0, 30.0])
        self.falsos.llamadas.clear()
        entera = self.diar(self.audio, rejilla=True)  # sin cache: todos, y el mismo resultado
        self.assertEqual(self.falsos.llamadas, [0.0, 10.0, 20.0, 30.0])
        self.assertEqual(final["tramos"], entera["tramos"])
        self.assertEqual(final["hablantes"], entera["hablantes"])
        for h in entera["huellas"]:
            np.testing.assert_allclose(final["huellas"][h], entera["huellas"][h], atol=1e-5)

    def test_una_cola_corta_va_con_el_bloque_anterior(self):
        """Una grabación que acaba poco después de un bloque no deja un bloque de pocos segundos (su
        huella no se parecía a nadie y salía una persona de más): va con el anterior."""
        sr = voices.SR
        with mock.patch.object(voices, "COLA_MIN_S", 6.0):
            self.diar(self.audio, rejilla=True)  # 35 s: la cola de 5 s, con el bloque de 20 a 30
        self.assertEqual(self.falsos.llamadas, [0.0, 10.0, 20.0])
        self.falsos.llamadas.clear()
        with mock.patch.object(voices, "COLA_MIN_S", 6.0):
            self.diar(self.audio[:21 * sr], rejilla=True)  # 21 s: dos bloques, el segundo de 11 s
        self.assertEqual(self.falsos.llamadas, [0.0, 10.0])

    def test_otro_audio_no_usa_la_cache(self):
        self.diar(self.audio[:10 * voices.SR], rejilla=True, cache=self.cache)
        otro = self.audio.copy()
        otro[5] += 1  # una muestra distinta en el primer bloque
        self.diar(otro[:10 * voices.SR], rejilla=True, cache=self.cache)
        self.assertEqual(self.falsos.llamadas, [0.0, 0.0])

    def test_cache_rota_o_de_otro_modelo_se_recalcula(self):
        self.diar(self.audio[:10 * voices.SR], rejilla=True, cache=self.cache)
        (f,) = os.listdir(self.cache)
        with open(os.path.join(self.cache, f), "w", encoding="utf-8") as fh:
            fh.write("{roto")
        self.diar(self.audio[:10 * voices.SR], rejilla=True, cache=self.cache)
        with open(os.path.join(self.cache, f), encoding="utf-8") as fh:
            d = json.load(fh)
        d["modelo"] = "otro"
        with open(os.path.join(self.cache, f), "w", encoding="utf-8") as fh:
            json.dump(d, fh)
        self.diar(self.audio[:10 * voices.SR], rejilla=True, cache=self.cache)
        self.assertEqual(self.falsos.llamadas, [0.0, 0.0, 0.0])

    def test_lo_viejo_de_la_cache_se_borra(self):
        os.makedirs(self.cache)
        viejo = os.path.join(self.cache, "x" * 40 + ".json")
        with open(viejo, "w") as fh:
            fh.write("{}")
        t = time.time() - voices.BLOQUES_VIEJO_S - 60
        os.utime(viejo, (t, t))
        self.diar(self.audio[:10 * voices.SR], rejilla=True, cache=self.cache)
        self.assertFalse(os.path.exists(viejo))

    def test_main_hasta_y_rejilla(self):
        """voices.py --hasta: solo lo ya grabado entero, y --rejilla/--cache llegan a diarize."""
        wav = os.path.join(self.tmp, "g.wav")
        with open(wav, "wb") as fh:
            fh.write(wav_bytes(data=self.audio.tobytes(), rate=voices.SR, channels=1))
        out = os.path.join(self.tmp, "p.json")
        visto = {}

        def diar(samples, data, threads, progress, participantes=None, rejilla=False, cache=None):
            visto.update(n=len(samples), rejilla=rejilla, cache=cache)
            return {"tramos": [{"inicio": 0, "fin": 1, "h": "h1"}], "hablantes": {"h1": {"segundos": 1.0}},
                    "huellas": {}, "duracion_s": len(samples) / voices.SR}
        # main() llama siempre a ensure_models: sin parchearlo, cada vuelta bajaba ~35 MB de GitHub y Hugging Face
        with mock.patch.object(voices, "diarize", diar), mock.patch.object(voices, "models_ready", return_value=True), \
                mock.patch.object(voices, "ensure_models"), mock.patch("sys.stdout"):
            rc = voices.main(["--diarize", wav, "--out", out, "--data", self.data_dir, "--rejilla", "--cache",
                              self.cache, "--hasta", "20"])
        self.assertEqual(rc, 0)
        self.assertEqual(visto, {"n": 20 * voices.SR, "rejilla": True, "cache": self.cache})


class VocesDirectoTests(Base):
    def setUp(self):
        super().setUp()
        jobs = self.a.jobs
        jobs.voice_vectors, jobs.library = {}, self.a.library
        jobs.closing = False
        jobs.voices_on = lambda: True
        jobs._voices = mock.Mock(user=lambda: {"id": "p-yo"}, names=lambda: {"p-yo": "Yo", "p-ana": "Ana"},
                                 personas=lambda: [])
        self.vd = voces_directo.VocesDirecto(jobs)
        for p in (mock.patch.object(voices, "available", return_value=(True, "")),
                  mock.patch.object(voices, "models_ready", return_value=True)):
            p.start()
            self.addCleanup(p.stop)
        self.rel = "Alfa/2026-11-16 10-00-00 - Comité.wav"
        self.wav(self.rel, 2.0, open_header=True)
        self.job = FakeJob(self.rel, status="running", live=True, preset="nube")
        self.job.recording, self.job.recorded = True, 0.0
        jobs.list.append(self.job)
        self.llamadas = []

    def subproceso(self, job, args, idle_timeout=1800, cancel=None, reposo=False, hilos=None):
        self.llamadas.append({"args": args, "reposo": reposo, "hilos": hilos, "cancel": cancel})
        out = args[args.index("--out") + 1]
        hasta = float(args[args.index("--hasta") + 1])
        voices.write_sidecar(out, {"version": 1, "tramos": [{"inicio": 0.0, "fin": hasta, "h": "h1"}],
                                   "hablantes": {"h1": {"segundos": hasta, "breve": False}}, "creado": "x"})
        return {"huellas": {"h1": [0.1] * voices.DIM}}

    def con_bloque(self, job, args, **kw):
        """El subproceso de un bloque, que deja su fichero en la caché como el de verdad."""
        voices.bloque_guardar(args[args.index("--cache") + 1], "k", [([(0.0, 5.0)], [0.1] * voices.DIM, 5.0)], 0.0)
        return self.subproceso(job, args, **kw)

    def quedan(self):
        """(ficheros de bloques en el disco, reuniones con huellas en memoria)"""
        base = os.path.join(self.data_dir, voices.BLOQUES_DIR)
        return sum(len(fs) for _, _, fs in os.walk(base)), sorted(self.vd.huellas)

    def un_bloque(self, sub=None):
        self.a.jobs.voces_directo = self.vd
        self.job.recorded = voices.BLOQUE_S + 30
        with mock.patch.object(self.a.jobs, "_voices_subprocess", sub or self.con_bloque, create=True):
            self.vd.paso()

    def test_los_bloques_se_borran_aunque_falle_o_se_cancele(self):
        jobs = self.a.jobs
        jobs.settings, jobs.schedule_outputs = self.a.settings, lambda rel, delay=4.0: None
        for error, estado in ((engines.Cancelled(), "cancelled"), (engines.EngineError("no"), "error")):
            with self.subTest(estado):
                self.vd.hechos.clear()
                self.vd.finales.clear()
                self.un_bloque()
                self.assertEqual(self.quedan(), (1, [self.rel]))
                j = FakeJob(self.rel, kind="voces")
                j.then_summary, j.started, j.name, j.error = False, 0, "x", None
                with mock.patch.object(jobs, "_voices_subprocess", mock.Mock(side_effect=error), create=True):
                    jobs._run_voices(j)
                self.assertEqual((j.status, self.quedan()), (estado, (0, [])))

    def test_los_bloques_se_borran_al_cancelar_en_la_cola(self):
        self.un_bloque()
        j = FakeJob(self.rel, status="queued", kind="voces")
        j.id = "voces1"
        self.a.jobs.list.append(j)
        sm = {"pend": {self.rel}, "reintentando": set(), "intentos": {}}
        with mock.patch.object(self.a.jobs, "_sin_memoria", lambda: sm):  # el reintento por memoria los necesita
            self.assertTrue(self.a.jobs.cancel(j.id))
            self.assertEqual(self.quedan(), (1, [self.rel]))
            j.status = "queued"
            sm["pend"].clear()
            self.assertTrue(self.a.jobs.cancel(j.id))
        self.assertEqual(self.quedan(), (0, []))

    def test_los_bloques_se_borran_si_ya_no_se_reintenta(self):
        self.un_bloque()
        sm = {"pend": {self.rel}, "reintentando": set(), "intentos": {}}
        with mock.patch.multiple(self.a.jobs, _sin_memoria=lambda: sm, _sin_memoria_guardar=lambda: None,
                                 voices_on=lambda: True, active_for=lambda *a, **k: None, create=True,
                                 submit_voices=mock.Mock(side_effect=server.ApiError("sin audio"))), \
                mock.patch("trabajos.carga.poca_memoria", return_value=False):
            self.assertEqual(self.a.jobs.reintentar_sin_memoria(), 0)
        self.assertEqual(self.quedan(), (0, []))

    def test_borrar_la_reunion_borra_sus_bloques(self):
        self.un_bloque()
        self.job.status, self.job.recording = "done", False
        p = os.path.join(self.root, self.rel)
        self.wav(self.rel, 2.0)
        os.utime(p, (1e9, 1e9))
        self.a.library.at = 0
        self.a.library.refresh()
        self.a.jobs._cloud_text, self.a.jobs.forget_outputs = mock.Mock(), lambda rel: 0
        with mock.patch("app_carpetas.to_recycle_bin", lambda g, **k: [os.remove(f) for f in g]), \
                mock.patch.object(type(self.a), "_movs", lambda s: mock.Mock()):
            self.assertTrue(self.a._delete({"path": self.rel})["ok"])
        self.assertFalse(os.path.exists(p))
        self.assertEqual(self.quedan(), (0, []))

    def test_mover_la_reunion_lleva_sus_bloques(self):
        self.un_bloque()
        otra = "Alfa/2026-11-16 10-00-00 - Otro.wav"
        voces_directo.movida(self.a.jobs, self.rel, otra)
        self.assertEqual(self.quedan(), (1, [otra]))
        self.assertTrue(os.path.isdir(voces_directo.cache_dir(os.path.join(self.root, otra))))
        with open(os.path.join(os.path.dirname(voces_directo.__file__), "app_carpetas.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("voces_directo.movida(self.jobs, old, new)", src)

    def test_renombrar_la_carpeta_lleva_sus_bloques(self):
        """También sin huellas en memoria (la app se reinició con la identificación a medias)."""
        for con_huellas in (True, False):
            with self.subTest(con_huellas=con_huellas):
                self.vd.hechos.clear()
                self.vd.finales.clear()
                self.un_bloque()
                if not con_huellas:
                    self.vd.huellas.clear()
                de, a = os.path.dirname(self.rel), os.path.dirname(self.rel) + " 2"
                self.wav(self.rel, 2.0)
                os.rename(os.path.join(self.root, de), os.path.join(self.root, a))
                otra = a + self.rel[len(de):]
                with mock.patch.object(self.a.jobs, "outputs_moved", lambda *x, **k: None, create=True):
                    self.a._folder_moved(de, a)
                self.assertEqual(self.quedan(), (1, [otra] if con_huellas else []))
                self.assertTrue(os.path.isdir(voces_directo.cache_dir(os.path.join(self.root, otra))))
                self.vd.huellas.clear()
                voces_directo.purgar(todo=True)
                os.rename(os.path.join(self.root, a), os.path.join(self.root, de))

    def test_voces_apagado_con_un_bloque_en_marcha(self):
        cortado = []

        def sub(job, args, **kw):
            r = self.con_bloque(job, args, **kw)
            self.a.jobs.voices_on = lambda: False  # se apaga (y se purga) antes de que el subproceso escriba lo suyo
            cortado.append(kw["cancel"]())
            return r
        self.un_bloque(sub)
        self.assertEqual(cortado, [True])
        self.assertEqual(self.quedan(), (0, []))
        self.assertFalse(os.path.exists(voices.sidecar_path(os.path.join(self.root, self.rel))))

    def test_solo_con_el_directo_en_la_nube_y_al_completar_un_bloque(self):
        self.job.recorded = voices.BLOQUE_S + 5  # bloque completo, sin el margen aún
        self.assertEqual(self.vd.candidatos(), [])
        self.job.recorded = voices.BLOQUE_S + voces_directo.MARGEN_S
        self.assertEqual(self.vd.candidatos(), [(self.job, voices.BLOQUE_S)])
        self.job.preset = "medium"  # el directo en este PC: nada
        self.assertEqual(self.vd.candidatos(), [])
        self.job.preset = "nube"
        self.a.jobs.voices_on = lambda: False  # «Voces» apagado: nada
        self.assertEqual(self.vd.candidatos(), [])
        self.a.jobs.voices_on = lambda: True
        self.job.recording = False  # ya no se graba: lo hace la identificación de siempre
        self.assertEqual(self.vd.candidatos(), [])

    def test_identifica_el_bloque_y_lo_deja_parcial(self):
        side = voices.sidecar_path(os.path.join(self.root, self.rel))
        voices.write_micro(side, {"paso": 0.25, "activo": "0101"})  # (la linea del micro, si ya estuviera)
        self.job.recorded = voices.BLOQUE_S + 30
        self.a.jobs.voice_vectors[self.rel] = {"h1": [0.2] * voices.DIM}  # de antes: con el parcial no valen
        with mock.patch.object(self.a.jobs, "_voices_subprocess", self.subproceso, create=True):
            self.vd.paso()
            self.vd.paso()  # el mismo bloque no se repite
        self.assertEqual(len(self.llamadas), 1)
        c = self.llamadas[0]
        self.assertEqual((c["reposo"], c["hilos"]), (True, 1))
        for x in ("--rejilla", "--cache", "--hasta"):
            self.assertIn(x, c["args"])
        self.assertEqual(c["args"][c["args"].index("--hasta") + 1], str(voices.BLOQUE_S))
        d = voices.read_sidecar(side)
        self.assertEqual(d["parcial"], {"hasta": voices.BLOQUE_S})
        self.assertEqual(d["rejilla"], voices.BLOQUE_S)
        self.assertEqual(d["micro"], {"paso": 0.25, "activo": "0101"})
        # las huellas del parcial no quedan en memoria: con el bloque siguiente «h1» puede ser otra voz
        self.assertNotIn(self.rel, self.a.jobs.voice_vectors)
        self.assertIn(voces_directo.cache_dir(os.path.join(self.root, self.rel)), c["args"])
        # lo que pide la interfaz
        r = self.a.speakers_get({"path": self.rel})
        self.assertEqual((r["exists"], r["parcial"]), (True, voices.BLOQUE_S))
        self.a.library.at = 0
        self.a.library.refresh()
        self.assertTrue(self.a.library.find(self.rel)["speakers"]["parcial"])
        # y el siguiente bloque
        self.job.recorded = 2 * voices.BLOQUE_S + 30
        with mock.patch.object(self.a.jobs, "_voices_subprocess", self.subproceso, create=True):
            self.vd.paso()
        self.assertEqual(voices.read_sidecar(side)["parcial"], {"hasta": 2 * voices.BLOQUE_S})
        self.assertNotIn("--niveles", c["args"])  # una linea que no es de la grabadora: la suma, como siempre

    def test_en_dos_pistas_el_bloque_lleva_la_linea_de_la_grabadora(self):
        """Con la línea de la grabadora (la que se guarda cada 30 s mientras graba), el bloque se identifica por
        pistas, como al terminar: así lo de sus bloques sirve también entonces."""
        side = voices.sidecar_path(os.path.join(self.root, self.rel))
        mic = {"paso": 0.25, "activo": "0110", "desfase": 0.0, "fuente": "grabadora"}
        voices.write_micro(side, mic)
        self.job.recorded = voices.BLOQUE_S + 30
        vistos = []

        def sub(job, args, **kw):
            ruta = args[args.index("--niveles") + 1]
            with open(ruta, encoding="utf-8") as f:
                vistos.append((ruta, json.load(f)))
            return self.subproceso(job, args, **kw)
        with mock.patch.object(self.a.jobs, "_voices_subprocess", sub, create=True):
            self.vd.paso()
        self.assertEqual([m for _, m in vistos], [mic])
        self.assertFalse(os.path.exists(vistos[0][0]))  # el temporal no se queda
        self.assertEqual(voices.read_sidecar(side)["micro"], mic)

    def test_se_corta_si_la_grabacion_termina_o_pasa_a_este_pc(self):
        self.job.recorded = voices.BLOQUE_S + 30
        with mock.patch.object(self.a.jobs, "_voices_subprocess", self.subproceso, create=True):
            self.vd.paso()
        cancel = self.llamadas[0]["cancel"]
        self.assertFalse(cancel())
        self.job.preset = "medium"
        self.assertTrue(cancel())
        self.job.preset, self.job.recording = "nube", False
        self.assertTrue(cancel())
        self.job.recording = True
        self.vd.final(self.rel, os.path.join(self.root, self.rel))
        self.assertTrue(cancel())

    def test_nada_parcial_despues_de_la_identificacion_final(self):
        side = voices.sidecar_path(os.path.join(self.root, self.rel))
        self.job.recorded = voices.BLOQUE_S + 30
        lento = threading.Event()

        def sub(job, args, **kw):
            r = self.subproceso(job, args, **kw)
            lento.wait(5)  # mientras corre el bloque, empieza la identificacion de siempre
            return r
        with mock.patch.object(self.a.jobs, "_voices_subprocess", sub, create=True):
            t = threading.Thread(target=self.vd.paso)
            t.start()
            time.sleep(0.2)
            self.vd.final(self.rel, os.path.join(self.root, self.rel))
            lento.set()
            t.join(10)
        self.assertIsNone(voices.read_sidecar(side))

    def test_un_fallo_no_para_nada_y_no_se_reintenta(self):
        self.job.recorded = voices.BLOQUE_S + 30

        def falla(*a, **k):
            raise engines_error("el subproceso de voces se cerró de golpe")
        with mock.patch.object(self.a.jobs, "_voices_subprocess", falla, create=True):
            self.vd.paso()
            self.vd.paso()
        self.assertEqual(self.vd.hechos[self.rel], voices.BLOQUE_S)

    def test_al_terminar_usa_los_mismos_bloques(self):
        """_run_voices: con un sidecar parcial («rejilla»), voices.py va con --rejilla y la cache; sin el, como
        siempre. Y la pista de participantes no se pierde por haber tramos parciales."""
        jobs = server.Jobs.__new__(server.Jobs)
        jobs.list, jobs.lock, jobs.settings, jobs.library = [], threading.Lock(), self.a.settings, self.a.library
        jobs.voice_vectors, jobs._voices = {}, self.a.jobs._voices
        jobs.voces_directo = self.vd
        jobs.schedule_outputs = lambda rel, delay=4.0: None
        jobs.auto_summary = lambda rel: None
        abs_path = os.path.join(self.root, self.rel)
        side = voices.sidecar_path(abs_path)
        visto = []

        def sub(job, args, **kw):
            visto.append(list(args))
            voices.write_sidecar(side, {"version": 1, "tramos": [{"inicio": 0.0, "fin": 5.0, "h": "h1"}],
                                        "hablantes": {"h1": {"segundos": 5.0, "breve": False}}, "creado": "y"})
            return {"huellas": {}}
        jobs._voices_subprocess = sub
        os.makedirs(voces_directo.cache_dir(abs_path))
        with mock.patch.object(voices, "models_ready", return_value=True):
            j = FakeJob(self.rel, kind="voces")
            j.then_summary, j.started, j.name, j.error = False, 0, "Comité", None
            jobs._run_voices(j)
            self.assertNotIn("--rejilla", visto[0])
            # la grabación terminó antes de acabar el primer bloque: lo que dejó en su carpeta, fuera también
            self.assertFalse(os.path.exists(voces_directo.cache_dir(abs_path)))
            os.makedirs(voces_directo.cache_dir(abs_path))
            voices.write_sidecar(side, {"version": 1, "tramos": [{"inicio": 0.0, "fin": 5.0, "h": "h1"}],
                                        "hablantes": {"h1": {"segundos": 5.0}}, "parcial": {"hasta": 1800},
                                        "rejilla": 1800, "creado": "x"})
            jobs._run_voices(j)
        self.assertIn("--rejilla", visto[1])
        cache = voces_directo.cache_dir(abs_path)
        self.assertIn(cache, visto[1])
        self.assertIn(self.rel, self.vd.finales)
        d = voices.read_sidecar(side)
        self.assertNotIn("parcial", d)
        self.assertNotIn("rejilla", d)  # volver a identificar, como siempre (sin la cola de la rejilla)
        self.assertFalse(os.path.exists(cache))  # sus bloques (con huellas de voz) fuera al terminar bien
        self.write(os.path.relpath(os.path.splitext(abs_path)[0] + ".md", self.root),
                   server.dump_notes({"participantes": "Ana, Luis, Marta"}, ""))
        self.assertEqual(jobs._participant_hint(abs_path, {"tramos": [1], "parcial": {"hasta": 1800}}), 3)

    def test_write_micro_y_el_parcial_no_se_pisan(self):
        """Los dos escriben el sidecar con el mismo candado; lo del uno sigue tras escribir el otro."""
        side = voices.sidecar_path(os.path.join(self.root, self.rel))
        self.job.recorded = voices.BLOQUE_S + 30
        with mock.patch.object(self.a.jobs, "_voices_subprocess", self.subproceso, create=True):
            self.vd.paso()
        voices.write_micro(side, {"paso": 0.25, "activo": "1"})
        d = voices.read_sidecar(side)
        self.assertEqual((bool(d["tramos"]), d["micro"]["activo"]), (True, "1"))
        self.assertIs(type(voices.SIDECAR_LOCK), type(threading.RLock()))

    def test_jobs_arranca_el_hilo(self):
        src = open(os.path.join(os.path.dirname(server.__file__), "trabajos.py"), encoding="utf-8").read()
        self.assertIn("target=self.voces_directo.bucle", src)


class Revision1VocesTests(VocesDirectoTests):
    """Casos límite de las voces de lo grabado en directo (primera tanda)."""

    def _sidecar(self, hablantes, tramos, **extra):
        return dict({"version": 1, "creado": "x", "hablantes": hablantes, "tramos": tramos}, **extra)

    def test_los_nombres_de_mientras_se_graba_se_quedan(self):
        """Quien siguió hablando después del bloque no pierde el nombre que le pusiste (carry_manual mide la mitad
        solo hasta donde llegaba lo parcial)."""
        old = self._sidecar({"h1": {"persona": "p-ana", "origen": "manual", "segundos": 600},
                             "h2": {"persona": "p-luis", "origen": "manual", "segundos": 1200}},
                            [{"inicio": 0, "fin": 600, "h": "h1"}, {"inicio": 600, "fin": 1800, "h": "h2"}],
                            parcial={"hasta": 1800})
        # con el bloque siguiente, cada uno habla mucho más después del min 30 que antes
        nuevo = self._sidecar({"h1": {"segundos": 3400}, "h2": {"segundos": 2600}},
                              [{"inicio": 600, "fin": 1800, "h": "h1"}, {"inicio": 1800, "fin": 4000, "h": "h1"},
                               {"inicio": 0, "fin": 600, "h": "h2"}, {"inicio": 4000, "fin": 6000, "h": "h2"}])
        sin = json.loads(json.dumps(nuevo))
        voices.carry_manual(old, sin, known={"p-ana": "Ana", "p-luis": "Luis"})
        self.assertEqual((sin["hablantes"]["h1"].get("persona"), sin["hablantes"]["h2"].get("persona")),
                         (None, None))  # lo de antes: perdía los dos
        ana, luis = eje(0), eje(1)
        voices.carry_manual(old, nuevo, known={"p-ana": "Ana", "p-luis": "Luis"}, hasta=1800,
                            huellas_antes={"h1": ana, "h2": luis}, huellas={"h1": luis, "h2": ana})
        self.assertEqual((nuevo["hablantes"]["h1"]["persona"], nuevo["hablantes"]["h2"]["persona"]),
                         ("p-luis", "p-ana"))

    def test_sin_la_misma_voz_no_se_hereda_el_nombre(self):
        """Coincidir en el tiempo no basta: un trozo de la voz de otro que caía dentro de Ana se quedaba con su
        nombre. Sin huella de alguno de los dos, o con otra voz, sigue siendo «Persona 2»."""
        known = {"p-ana": "Ana"}

        def heredado(antes, ahora, persona="p-ana"):
            old = self._sidecar({"h1": {"persona": persona, "origen": "manual", "segundos": 1800}},
                                [{"inicio": 0, "fin": 1800, "h": "h1"}], parcial={"hasta": 1800})
            nuevo = self._sidecar({"h1": {"segundos": 1700}, "h2": {"segundos": 1300}},
                                  [{"inicio": 0, "fin": 1700, "h": "h1"}, {"inicio": 1700, "fin": 3000, "h": "h2"}])
            voices.carry_manual(old, nuevo, known=known, hasta=1800, huellas_antes=antes, huellas=ahora)
            return [(i.get("persona"), i.get("origen")) for i in nuevo["hablantes"].values()]
        ana, otra, nada = eje(0), eje(1), (None, None)
        self.assertEqual(heredado({"h1": ana}, {"h1": ana, "h2": otra}), [("p-ana", "manual"), nada])
        for antes, ahora in ((None, None), ({}, {"h1": ana}), ({"h1": ana}, {}), ({"h1": ana}, {"h1": otra})):
            self.assertEqual(heredado(antes, ahora), [nada, nada])
        # «No es nadie» puesto a mano no es un nombre: se conserva
        self.assertEqual(heredado(None, None, persona=None)[0], (None, "manual"))
        # parecida pero no lo bastante para que la app las juntara (dos grupos de mas de 30 s: 0,70)
        casi = [0.65, (1 - 0.65 ** 2) ** 0.5] + [0.0] * (voices.DIM - 2)
        self.assertEqual(heredado({"h1": ana}, {"h1": casi}), [nada, nada])
        self.assertTrue(voices.misma_voz(ana, casi, 20, 20))

    def test_el_nombre_puesto_mientras_se_graba_llega_al_final(self):
        """De punta a punta: nombre puesto con el primer bloque, segundo bloque y la identificación final, con las
        huellas que devuelve el subproceso; tras el final no queda ninguna en memoria."""
        side = voices.sidecar_path(os.path.join(self.root, self.rel))

        def bloque(n):
            self.job.recorded = n * voices.BLOQUE_S + 30
            with mock.patch.object(self.a.jobs, "_voices_subprocess", self.subproceso, create=True):
                self.vd.paso()
        bloque(1)
        voices.write_sidecar(side, voices.assign(voices.read_sidecar(side), "h1", "p-ana"))
        bloque(2)
        self.assertEqual(voices.read_sidecar(side)["hablantes"]["h1"]["persona"], "p-ana")
        self.assertNotIn("vector", json.dumps(voices.read_sidecar(side)))
        jobs = self.a.jobs
        jobs.voces_directo, jobs.settings = self.vd, self.a.settings
        jobs.schedule_outputs = lambda rel, delay=4.0: None

        def final(job, args, **kw):
            voices.write_sidecar(side, {"version": 1, "tramos": [{"inicio": 0.0, "fin": 4000.0, "h": "h1"}],
                                        "hablantes": {"h1": {"segundos": 4000.0, "breve": False}}, "creado": "y"})
            return {"huellas": {"h1": [0.1] * voices.DIM}}
        j = FakeJob(self.rel, kind="voces")
        j.then_summary, j.started, j.name, j.error = False, 0, "Comité", None
        with mock.patch.object(jobs, "_voices_subprocess", final, create=True):
            jobs._run_voices(j)
        self.assertEqual((j.status, j.error), ("done", None))
        self.assertEqual(voices.read_sidecar(side)["hablantes"]["h1"]["persona"], "p-ana")
        self.assertEqual(self.vd.huellas, {})

    def test_una_correccion_y_el_parcial_no_se_pisan(self):
        """Corregir un hablante coge el candado del sidecar; el parcial espera a que se escriba la corrección."""
        orden = []
        with self.a._voices_lock():
            t = threading.Thread(target=lambda: (voices.SIDECAR_LOCK.acquire(), orden.append("parcial"),
                                                 voices.SIDECAR_LOCK.release()))
            t.start()
            time.sleep(0.2)
            orden.append("correccion")
        t.join(5)
        self.assertEqual(orden, ["correccion", "parcial"])

    def test_recordar_espera_al_final(self):
        """Con lo parcial, «Recordar» no calcula la huella (h2 puede ser otra voz con el bloque siguiente)."""
        abs_path = os.path.join(self.root, self.rel)
        voices.write_sidecar(voices.sidecar_path(abs_path), self._sidecar(
            {"h1": {"segundos": 30}}, [{"inicio": 0, "fin": 30, "h": "h1"}], parcial={"hasta": 1800}))
        jobs = server.Jobs.__new__(server.Jobs)
        jobs.voice_vectors = {}
        with self.assertRaises(server.ApiError) as cm:
            jobs.speaker_vector(self.rel, "h1")
        self.assertIn("solo en parte", cm.exception.msg)

    def test_la_cache_de_bloques_se_purga(self):
        """La carpeta de bloques (con huellas de voz) de una reunión se borra al terminar (otro test), al arrancar
        si es vieja y al apagar «Voces»."""
        vieja = voces_directo.cache_dir(os.path.join(self.root, "a.wav"))
        nueva = voces_directo.cache_dir(os.path.join(self.root, "b.wav"))
        for d in (vieja, nueva):
            os.makedirs(d)
            with open(os.path.join(d, "x.json"), "w") as f:
                f.write("{}")
        t = time.time() - voces_directo.VIEJO_S - 60
        os.utime(vieja, (t, t))
        self.assertEqual(voces_directo.purgar(), 1)
        self.assertEqual((os.path.isdir(vieja), os.path.isdir(nueva)), (False, True))
        with mock.patch.object(self.a, "_download_models", create=True), \
                mock.patch.object(self.a, "voices_state", return_value={}, create=True):
            self.a.jobs.voces_directo = self.vd
            self.vd.huellas["b.wav"] = {"h1": eje(0)}
            self.a.voices_toggle({"on": False})
        self.assertFalse(os.path.isdir(nueva))
        self.assertEqual(self.vd.huellas, {})

    def test_los_bloques_fuera_de_time_machine(self):
        """En Mac, la carpeta de los bloques se excluye al crearla, una vez por arranque; un fallo se registra y no
        para nada; fuera de Mac, no se llama a nada."""
        base = os.path.join(self.data_dir, voices.BLOQUES_DIR)
        hecho = {"rc": 0}

        def tmutil(args, **kw):
            hecho.setdefault("args", []).append((args, os.path.isdir(base)))
            if isinstance(hecho["rc"], Exception):
                raise hecho["rc"]
            return mock.Mock(returncode=hecho["rc"])
        self.job.recorded = voices.BLOQUE_S + 30
        with mock.patch.object(voces_directo, "MAC", True), mock.patch.object(voces_directo, "_EXCLUIDAS", set()), \
                mock.patch.object(voces_directo.subprocess, "run", tmutil), \
                mock.patch.object(self.a.jobs, "_voices_subprocess", self.subproceso, create=True):
            self.vd.paso()
            self.assertEqual(hecho["args"], [(["/usr/bin/tmutil", "addexclusion", base], True)])
            self.job.recorded = 2 * voices.BLOQUE_S + 30
            self.vd.paso()
            self.assertEqual((len(hecho["args"]), len(self.llamadas)), (1, 2))
        for rc in (80, OSError("no está"), voces_directo.subprocess.TimeoutExpired("tmutil", 10)):
            hecho["rc"] = rc
            with mock.patch.object(voces_directo, "MAC", True), mock.patch.object(voces_directo, "_EXCLUIDAS", set()), \
                    mock.patch.object(voces_directo.subprocess, "run", tmutil), \
                    mock.patch.object(voces_directo, "log") as reg:
                voces_directo.excluir_de_copias(base)
            self.assertIn("Time Machine", reg.call_args[0][0])
        with mock.patch.object(voces_directo, "MAC", False), \
                mock.patch.object(voces_directo.subprocess, "run", side_effect=AssertionError):
            voces_directo.excluir_de_copias(base)

    @unittest.skipUnless(sys.platform == "darwin", "tmutil, solo en Mac")
    def test_time_machine_de_verdad(self):
        base = os.path.join(self.data_dir, voices.BLOQUES_DIR)
        with mock.patch.object(voces_directo, "_EXCLUIDAS", set()):
            voces_directo.excluir_de_copias(base)
        x = subprocess.run(["xattr", base], capture_output=True, text=True, timeout=30).stdout
        self.assertIn("com.apple.metadata:com_apple_backup_excludeItem", x)

    def test_lo_viejo_se_borra_sin_reiniciar(self):
        """Los bloques de una identificación que falló o se canceló no esperan al próximo arranque de Tenca."""
        vueltas = iter([None, None])

        def dormir(s):
            if next(vueltas, "fin") == "fin":
                self.vd.jobs.closing = True
        with mock.patch.object(voces_directo, "purgar") as purgar, mock.patch.object(voces_directo, "PURGA_S", -1), \
                mock.patch.object(voces_directo.time, "sleep", dormir), mock.patch.object(self.vd, "paso"):
            self.vd.bucle()
        self.assertGreaterEqual(purgar.call_count, 2)
        purgar.assert_called_with()

    def test_el_subproceso_vigila_a_la_app(self):
        src = open(os.path.join(os.path.dirname(server.__file__), "voices.py"), encoding="utf-8").read()
        self.assertIn("threading.Thread(target=_vigilar_padre", src)


class Revision2VocesTests(VocesDirectoTests):
    """Casos límite de las voces de lo grabado en directo (segunda tanda)."""

    def test_unos_segundos_antes_del_corte_no_dan_un_nombre(self):
        """Con lo parcial, heredar un nombre pide al menos 30 s de voz antes del corte, y nunca encima de una huella
        que reconoce a otra persona."""
        old = {"hablantes": {"h1": {"persona": "p-ana", "origen": "manual"}},
               "tramos": [{"inicio": 0, "fin": 1800, "h": "h1"}], "parcial": {"hasta": 1800}}
        nuevo = {"hablantes": {"h1": {"segundos": 1500}, "h3": {"segundos": 1204}},
                 "tramos": [{"inicio": 0, "fin": 1500, "h": "h1"}, {"inicio": 1796, "fin": 1800, "h": "h3"},
                            {"inicio": 1800, "fin": 3000, "h": "h3"}]}
        voz = {"huellas_antes": {"h1": eje(0)}, "huellas": {"h1": eje(0), "h3": eje(0)}}
        voices.carry_manual(old, nuevo, known={"p-ana": "Ana"}, hasta=1800, **voz)
        self.assertEqual(nuevo["hablantes"]["h1"].get("persona"), "p-ana")
        self.assertIsNone(nuevo["hablantes"]["h3"].get("persona"))
        otro = {"hablantes": {"h1": {"segundos": 1500, "persona": "p-marta", "origen": "huella", "provisional": False}},
                "tramos": [{"inicio": 0, "fin": 1500, "h": "h1"}]}
        voices.carry_manual(old, otro, known={"p-ana": "Ana", "p-marta": "Marta"}, hasta=1800, **voz)
        self.assertEqual(otro["hablantes"]["h1"]["persona"], "p-marta")

    def test_recordar_con_lo_parcial_no_pone_el_nombre(self):
        """El 409 de «Recordar» con lo parcial llega antes de cambiar nada."""
        abs_path = os.path.join(self.root, self.rel)
        side = voices.sidecar_path(abs_path)
        voices.write_sidecar(side, {"version": 1, "creado": "x", "parcial": {"hasta": 1800},
                                    "hablantes": {"h1": {"segundos": 60}},
                                    "tramos": [{"inicio": 0, "fin": 60, "h": "h1"}]})
        self.a.jobs._voices = mock.Mock(find=lambda pid: None, user=lambda: None)
        with self.assertRaises(server.ApiError) as cm:
            self.a.voices_person({"path": self.rel, "h": "h1", "nombre": "Ana", "recordar": True,
                                  "consentimiento": True, "creado": "x"})
        self.assertEqual(cm.exception.code, 409)
        self.assertIsNone(voices.read_sidecar(side)["hablantes"]["h1"].get("persona"))

    def test_un_audio_vacio_no_rompe_la_rejilla(self):
        """0 muestras con rejilla daba «range() arg 3 must not be zero»."""
        with mock.patch.object(voices, "_sherpa"), mock.patch.object(voices, "models_ready", return_value=True):
            r = voices.diarize(np.zeros(0, np.int16), self.data_dir, consolidar=False, rejilla=True)
        self.assertEqual(r["tramos"], [])


class Revision3VocesTests(VocesDirectoTests):
    """Casos límite de las voces de lo grabado en directo (tercera tanda)."""

    def test_quien_hablo_poco_antes_del_corte_conserva_su_nombre(self):
        """Alguien que llegó al final de la primera media hora (20 s de voz) y al que le pusiste nombre lo
        conserva aunque luego hable diez minutos; los 4 s de otro sobre los 30 min de Ana siguen sin dar nombre."""
        old = {"hablantes": {"h1": {"persona": "p-ana", "origen": "manual"},
                             "h2": {"persona": "p-pepe", "origen": "manual"}},
               "tramos": [{"inicio": 0, "fin": 1780, "h": "h1"}, {"inicio": 1780, "fin": 1800, "h": "h2"}],
               "parcial": {"hasta": 1800}}
        nuevo = {"hablantes": {"h1": {"segundos": 1780}, "h3": {"segundos": 620}},
                 "tramos": [{"inicio": 0, "fin": 1780, "h": "h1"}, {"inicio": 1780, "fin": 1800, "h": "h3"},
                            {"inicio": 1800, "fin": 2400, "h": "h3"}]}
        voices.carry_manual(old, nuevo, known={"p-ana": "Ana", "p-pepe": "Pepe"}, hasta=1800,
                            huellas_antes={"h1": eje(0), "h2": eje(1)}, huellas={"h1": eje(0), "h3": eje(1)})
        self.assertEqual(nuevo["hablantes"]["h1"].get("persona"), "p-ana")
        self.assertEqual(nuevo["hablantes"]["h3"].get("persona"), "p-pepe")


def eje(i):
    """Una huella de mentira, distinta de las demás (coseno 0 entre dos ejes)."""
    return [1.0 if k == i else 0.0 for k in range(voices.DIM)]


def engines_error(msg):
    return server.engines.EngineError(msg)


@unittest.skipUnless(HAVE_SHERPA and HAVE_SAY and voices.models_ready(VOCES_DATA),
                     "necesita sherpa-onnx, say y NOTAS_VOCES_DATA")
class BloquesDeVerdadTests(unittest.TestCase):
    """Con sherpa-onnx de verdad (bloques de 20 s): lo diarizado por bloques mientras «se graba» y lo de la grabación
    entera dan lo mismo, y al terminar solo se diariza el último bloque."""

    def test_igual_que_entera(self):
        from test_voices_integration import TEXT, meeting
        tmp = tempfile.mkdtemp(prefix="notas-bloques-")
        self.addCleanup(shutil.rmtree, tmp, True)
        x, _ = meeting(tmp, {"A": "Mónica", "B": "Jorge"}, TEXT)
        cache = os.path.join(tmp, "cache")
        llamadas, real = [], voices._bloque

        def espia(*a, **k):
            llamadas.append(a[6])
            return real(*a, **k)
        with mock.patch.object(voices, "BLOQUE_S", 20.0), mock.patch.object(voices, "COLA_MIN_S", 2.0), \
                mock.patch.object(voices, "_bloque", espia):
            for k in range(1, int(len(x) / voices.SR // 20) + 1):
                voices.diarize(x[:k * 20 * voices.SR], VOCES_DATA, rejilla=True, cache=cache)
            n_dir = len(llamadas)
            final = voices.diarize(x, VOCES_DATA, rejilla=True, cache=cache)
            self.assertEqual(len(llamadas) - n_dir, 1)  # solo el último
            entera = voices.diarize(x, VOCES_DATA, rejilla=True)
        self.assertEqual(final["tramos"], entera["tramos"])
        self.assertEqual({h: i["segundos"] for h, i in final["hablantes"].items()},
                         {h: i["segundos"] for h, i in entera["hablantes"].items()})


class SinQuienHablaTests(Base):
    """Con «Borrar al terminar» y «Voces» activado, una reunión sin «Quién habla» (sin sidecar: falló o aún no se ha
    hecho) no manda su audio a la papelera hasta el tope de los nombres (2 h desde que terminó): sin el audio ya no se
    podría identificar. Con el .md que dejaba la versión anterior (`audio: borrar`, sin sidecar)."""

    def setUp(self):
        super().setUp()
        self.a.jobs.voices_on = lambda: True

    def test_espera_al_tope_y_luego_como_antes(self):
        rel, p = self.reunion(pol="borrar")  # recién terminada, transcrita y resumida, sin sidecar
        self.assertIsNone(self.entrada(rel).get("speakers"))
        self.assertEqual(self.a.audio_estado(self.entrada(rel)), (False, "voces"))
        self.assertEqual(self.a.audio_repaso(), 0)
        self.assertTrue(os.path.isfile(p))
        t = time.time() - conservar.NOMBRES_S - 60  # pasado el tope: como antes
        os.utime(p, (t, t))
        self.a.library.at = 0
        self.assertEqual(self.a.audio_repaso(), 1)
        self.assertFalse(os.path.exists(p))

    def test_con_quien_habla_o_sin_voces_no_espera(self):
        rel, p = self.reunion("Alfa/a.wav", pol="borrar")
        server.voices.write_sidecar(server.voices.sidecar_path(p), {
            "version": 1, "tramos": [{"inicio": 0, "fin": 1, "h": "h1"}],
            "hablantes": {"h1": {"segundos": 100.0, "persona": "p1"}}})
        rel2, p2 = self.reunion("Alfa/b.wav", pol="borrar")
        self.a.library.at = 0
        self.assertEqual(self.a.audio_estado(self.entrada(rel)), (True, None))
        self.assertEqual(self.a.audio_estado(self.entrada(rel2)), (False, "voces"))
        self.a.jobs.voices_on = lambda: False  # «Voces» apagado: nada que identificar
        self.assertEqual(self.a.audio_estado(self.entrada(rel2)), (True, None))

    def test_con_dias_no_espera(self):
        rel, p = self.reunion(pol="3-dias", hace_dias=4)
        self.assertEqual(self.a.audio_repaso(), 1)
        self.assertFalse(os.path.exists(p))


if __name__ == "__main__":
    unittest.main()
