# -*- coding: utf-8 -*-
"""El trabajo pesado de fondo no puede tumbar un portatil modesto (incidencia del 16/11/2026: al instalar encima de la
version anterior, «Windows PowerShell is not responding» y el portatil «no responde»).

- carga.py: lo ocupado que va el PC (CPU de todo el PC y memoria libre; solo se mide en Windows).
- Rehacer las huellas de voz: cada huella en un proceso en reposo y con 1 hilo, una a una y con pausa; al arrancar,
  tras un rato y con el PC tranquilo un tiempo seguido; si el PC va justo, espera (con la CPU, como mucho 20 min
  sumados; con poca memoria, 1 GB, 0,8 GB tras 10 min y, tras 1 h sin ni eso, se deja para el proximo arranque) y, si
  se acaba la memoria mientras calcula, se corta.
- La precarga del modelo de Whisper no se hace con poca memoria libre.
- La precarga de las transcripciones no abre las «solo en linea» de OneDrive.
- El diagnostico dice la memoria del PC; las lineas nuevas del log tienen plantilla.
- instalar.ps1: lo que tarda va en segundo plano (Invoke-Fondo) y la ventana se sigue atendiendo.
"""
import os
import re
import sys
import threading
import time
import types
import unittest
from unittest import mock

from support import APP, TempTree, bare_jobs, server
from test_enganches import RehacerBase

import app_voces  # noqa: E402
import biblioteca  # noqa: E402
import carga  # noqa: E402
import diagnostico  # noqa: E402
import trabajos  # noqa: E402
import voices  # noqa: E402


# ----------------------------------------------------------------------------- carga.py

class CargaTests(unittest.TestCase):
    def test_cpu_de_todo_el_pc_con_dos_lecturas(self):
        lecturas = iter([(1000, 10000), (1600, 14000)])  # 600 de 4000 inactivo: 85 % ocupada
        dormido = []
        with mock.patch.object(carga, "_tiempos", lambda: next(lecturas)):
            self.assertAlmostEqual(carga.cpu(2.0, dormir=dormido.append), 0.85)
        self.assertEqual(dormido, [2.0])

    def test_sin_lectura_no_se_sabe(self):
        with mock.patch.object(carga, "_tiempos", return_value=None):
            self.assertIsNone(carga.cpu(0))
        lecturas = iter([(10, 100), (10, 100)])  # sin tiempo entre las dos
        with mock.patch.object(carga, "_tiempos", lambda: next(lecturas)):
            self.assertIsNone(carga.cpu(0, dormir=lambda s: None))

    def test_ocupado(self):
        gb = carga.GB
        with mock.patch.object(carga, "memoria", return_value=(8 * gb, int(0.5 * gb))), \
                mock.patch.object(carga, "cpu", side_effect=AssertionError("con poca memoria no se mide la CPU")):
            self.assertEqual(carga.ocupado(), "memoria")
            self.assertTrue(carga.poca_memoria())
        with mock.patch.object(carga, "memoria", return_value=(8 * gb, 3 * gb)), \
                mock.patch.object(carga, "cpu", return_value=0.9):
            self.assertEqual(carga.ocupado(), "cpu")
            self.assertFalse(carga.poca_memoria())
        with mock.patch.object(carga, "memoria", return_value=(8 * gb, 3 * gb)), \
                mock.patch.object(carga, "cpu", return_value=0.3):
            self.assertIsNone(carga.ocupado())
        with mock.patch.object(carga, "memoria", return_value=None), mock.patch.object(carga, "cpu", return_value=None):
            self.assertIsNone(carga.ocupado())  # donde no se sabe (fuera de Windows), nunca se espera

    @unittest.skipIf(sys.platform == "win32", "fuera de Windows")
    def test_fuera_de_windows_no_mide(self):
        self.assertIsNone(carga.memoria())
        self.assertIsNone(carga.cpu(0))
        self.assertIsNone(carga.ocupado(muestra=0))

    @unittest.skipUnless(sys.platform == "win32", "solo Windows")
    def test_en_windows_mide_de_verdad(self):
        total, libre = carga.memoria()
        self.assertGreater(total, 1 * carga.GB)
        self.assertGreater(libre, 0)
        self.assertLessEqual(libre, total)
        c = carga.cpu(0.5)
        self.assertIsNotNone(c)
        self.assertGreaterEqual(c, 0.0)
        self.assertLessEqual(c, 1.0)

    def test_linea_del_diagnostico_solo_numeros(self):
        with mock.patch.object(carga, "memoria", return_value=(int(15.6 * carga.GB), int(4.25 * carga.GB))):
            linea = carga.diagnostico()
        self.assertRegex(linea, r"^PC: \d+ hilos de CPU · memoria 15,6 GB, libre 4,2 GB$")
        with mock.patch.object(carga, "memoria", return_value=None):
            self.assertRegex(carga.diagnostico(), r"^PC: \d+ hilos de CPU · memoria: sin datos$")


# ----------------------------------------------------------------------------- rehacer las huellas, a sorbos

class RehacerSuaveTests(RehacerBase):
    """Sobre la instalacion de antes del cambio de modelo de test_enganches (4 personas, 4 huellas de TitaNet)."""

    def setUp(self):
        super().setUp()
        self.llamadas = []

        def sv(rel, h, cancel=None, **kw):
            self.llamadas.append(dict(kw, rel=rel, h=h, cancel=cancel))
            return self.speaker_vector(rel, h)
        self.app.jobs.speaker_vector = sv

    def test_cada_huella_en_reposo_y_con_un_hilo(self):
        res = self.app.rehacer_huellas()
        self.assertEqual(res["rehechas"], 2)
        self.assertEqual(len(self.llamadas), 2)
        for c in self.llamadas:
            self.assertIs(c.get("reposo"), True)
            self.assertEqual(c.get("hilos"), 1)
        self.assertEqual(app_voces.REHACER_HILOS, 1)

    def test_si_se_acaba_la_memoria_mientras_calcula_se_corta(self):
        self.app.rehacer_huellas()
        corta = self.llamadas[0]["cancel"]
        self.assertFalse(corta())
        with mock.patch.object(carga, "poca_memoria", return_value=True) as pm:
            # REHACER_CORTE_LECTURAS lecturas seguidas (revision 2, P1-A: un vaiven de otro programa no lo corta)
            self.assertEqual([corta() for _ in range(app_voces.REHACER_CORTE_LECTURAS)],
                             [False] * (app_voces.REHACER_CORTE_LECTURAS - 1) + [True])
        # con un umbral menor que el de empezar: el propio proceso (~0,26 GB) no lo corta (revision 1, P1-1), con
        # margen (revision 2, P1-A)
        self.assertEqual(pm.call_args.args, (app_voces.REHACER_CORTE_LIBRE,))
        self.assertLessEqual(app_voces.REHACER_CORTE_LIBRE + int(0.35 * carga.GB), app_voces.REHACER_MIN_LIBRE_TRAS)
        self.assertLess(app_voces.REHACER_MIN_LIBRE_TRAS, app_voces.REHACER_MIN_LIBRE)
        self.assertLessEqual(app_voces.REHACER_MIN_LIBRE, 1 * carga.GB)  # como antes: con 1 GB libre, enseguida

    def test_un_vaiven_de_memoria_no_corta(self):
        self.app.rehacer_huellas()
        corta = self.llamadas[0]["cancel"]
        lecturas = iter([True, True, False, True, True, False])
        with mock.patch.object(carga, "poca_memoria", lambda *a: next(lecturas)):
            self.assertEqual([corta() for _ in range(6)], [False] * 6)

    def con_memoria(self, base_gb, limite_s=10 * 3600):
        """rehacer_huellas con el reloj falso y carga.ocupado/poca_memoria de verdad sobre una memoria libre fija de
        base_gb, de la que cada proceso de huella vivo resta ~0,26 GB (lo medido). El speaker_vector falso consulta
        cancel() como _voices_subprocess (cada 0,25 s: aqui, 8 veces) y se corta si dice que si. Devuelve (res,
        lanzados, cortados, lineas del log, segundos de reloj)."""
        reloj, vivos, lanzados, cortados = [0.0], [0], [], []

        def dormir(seg):
            reloj[0] += seg
            if reloj[0] > limite_s:
                raise AssertionError("la espera no acaba")

        def memoria():
            return 8 * carga.GB, int((base_gb - 0.26 * vivos[0]) * carga.GB)

        def sv(rel, h, cancel=None, **kw):
            lanzados.append(rel)
            vivos[0] += 1
            try:
                for _ in range(8):
                    if cancel and cancel():
                        cortados.append(rel)
                        raise app_voces.engines.Cancelled()
                return self.speaker_vector(rel, h)
            finally:
                vivos[0] -= 1
        self.app.jobs.speaker_vector = sv
        ocupado, poca = self._carga[0], self._carga[1]  # los de verdad (TempTree los cambia por neutros)
        with mock.patch.object(carga, "ocupado", ocupado), mock.patch.object(carga, "poca_memoria", poca), \
                mock.patch.object(carga, "memoria", memoria), mock.patch.object(carga, "cpu", lambda *a, **k: None), \
                mock.patch.object(app_voces, "_ahora", lambda: reloj[0]), \
                mock.patch.object(app_voces, "_dormir", dormir), \
                mock.patch.object(app_voces, "REHACER_PASO_S", 15.0), mock.patch.object(app_voces, "log") as log:
            res = self.app.rehacer_huellas()
        return res, lanzados, cortados, [c.args[0] for c in log.call_args_list], reloj[0]

    def test_un_pc_que_vive_con_poca_memoria_acaba_rehaciendo(self):
        """Con 0,85 GB libres fijos: espera 10 min (REHACER_MEMORIA_MAX_S), empieza con 0,8 GB y no se corta a si mismo
        (revisiones 1, 2 y 3)."""
        res, lanzados, cortados, lineas, t = self.con_memoria(0.85)
        self.assertEqual(res["rehechas"], 2)
        self.assertEqual(len(lanzados), 2)
        self.assertEqual(cortados, [])
        self.assertGreaterEqual(t, app_voces.REHACER_MEMORIA_MAX_S)
        self.assertIn("   huellas por rehacer: el PC va justo (memoria); se espera", lineas)

    def test_con_1_gb_libre_empieza_enseguida(self):
        res, lanzados, cortados, _, t = self.con_memoria(1.2)
        self.assertEqual((res["rehechas"], len(lanzados), cortados), (2, 2, []))
        self.assertLess(t, 60)

    def test_con_muy_poca_memoria_se_deja_para_el_proximo_arranque(self):
        """Por debajo de 0,8 GB durante 1 h sumada: no se lanza ningun proceso (con 0,6, 0,45 o 0,3 GB libres, el de
        la revision 2 se lanzaba y se cortaba a si mismo 3 veces por huella; revision 3, P1-1)."""
        for base in (0.6, 0.45, 0.3):
            with self.subTest(base=base):
                self.app._rehacer_tanda = None
                res, lanzados, cortados, lineas, t = self.con_memoria(base)
                self.assertEqual(lanzados, [])
                self.assertEqual(res["rehechas"], 0)
                # se retoma sola cuando vuelve la memoria, sin reiniciar
                self.assertIn("   huellas por rehacer: el PC lleva 1 h sin memoria libre; se retoman cuando la haya",
                              lineas)
                self.assertLess(t, app_voces.REHACER_MEMORIA_TOPE_S + 120)
        linea = "   huellas por rehacer: el PC lleva 1 h sin memoria libre; se retoman cuando la haya"
        self.assertEqual(diagnostico.diag_line(linea), linea)

    def test_una_suspension_no_vence_los_topes(self):
        """Un salto del reloj (el portatil suspendido) no cuenta como espera (revision 3, P2-1)."""
        reloj, n = [0.0], [0]

        def ocupado(*a, **k):
            n[0] += 1
            if n[0] == 2:
                reloj[0] += 7200.0  # dos horas suspendido entre dos lecturas
            return "cpu" if n[0] <= 4 else None

        def dormir(seg):
            reloj[0] += seg
        self.app._rehacer_tanda = self.app._tanda_nueva()
        with mock.patch.object(carga, "ocupado", ocupado), mock.patch.object(app_voces, "_ahora", lambda: reloj[0]), \
                mock.patch.object(app_voces, "_dormir", dormir), mock.patch.object(app_voces, "REHACER_PASO_S", 15.0), \
                mock.patch.object(app_voces, "log"):
            self.app._rehacer_esperar(lambda: False)
        self.assertFalse(self.app._rehacer_tanda["cpu_vencida"])
        self.assertLess(self.app._rehacer_tanda["cpu"], 100)

    def test_con_el_pc_ocupado_espera_y_lo_dice(self):
        estados = iter(["cpu", "memoria", None, None, None, None, None, None, None, None])
        with mock.patch.object(carga, "ocupado", lambda *a, **k: next(estados, None)), \
                mock.patch.object(app_voces, "log") as log:
            res = self.app.rehacer_huellas()
        self.assertEqual(res["rehechas"], 2)
        dicho = [c.args[0] for c in log.call_args_list]
        self.assertIn("   huellas por rehacer: el PC va justo (cpu); se espera", dicho)
        self.assertIn("   huellas por rehacer: el PC va justo (memoria); se espera", dicho)
        for linea in ("   huellas por rehacer: el PC va justo (cpu); se espera",
                      "   huellas por rehacer: el PC va justo (memoria); se espera"):  # en el diagnostico, entera
            self.assertEqual(diagnostico.diag_line(linea), linea)

    def test_con_poca_memoria_no_calcula(self):
        hecho = threading.Event()
        t = threading.Thread(target=lambda: (self.app.rehacer_huellas(), hecho.set()), daemon=True)
        with mock.patch.object(carga, "ocupado", lambda *a, **k: "memoria"):
            t.start()
            time.sleep(0.6)
            self.assertEqual(self.llamadas, [])  # sigue esperando
            self.app.jobs.closing = True  # apagar la app lo termina
            t.join(5)
        self.assertTrue(hecho.is_set())
        self.assertEqual(self.llamadas, [])

    def test_una_cpu_que_nunca_baja_no_lo_deja_para_siempre(self):
        with mock.patch.object(carga, "ocupado", lambda *a, **k: "cpu"), \
                mock.patch.object(app_voces, "REHACER_CPU_MAX_S", 0.2):
            res = self.app.rehacer_huellas()
        self.assertEqual(res["rehechas"], 2)

    def test_el_tope_de_cpu_es_de_la_tanda(self):
        """Vencido una vez, el resto de la tanda ya no espera a la CPU (revision 1, P2-1: era por espera, y cada huella
        espera dos veces). Sigue mirando la memoria."""
        with mock.patch.object(carga, "ocupado", lambda *a, **k: "cpu"), \
                mock.patch.object(app_voces, "REHACER_CPU_MAX_S", 0.5), \
                mock.patch.object(carga, "poca_memoria", return_value=False) as pm:
            t0 = time.monotonic()
            res = self.app.rehacer_huellas()
            dura = time.monotonic() - t0
        self.assertEqual(res["rehechas"], 2)
        self.assertLess(dura, 1.5)  # una sola espera de 0,5 s; antes, una por cada una de las ~5 esperas de la tanda
        self.assertTrue(pm.called)

    def test_pausa_entre_huellas(self):
        momentos = []
        sv = self.app.jobs.speaker_vector

        def con_hora(rel, h, cancel=None, **kw):
            momentos.append(time.monotonic())
            return sv(rel, h, cancel=cancel, **kw)
        self.app.jobs.speaker_vector = con_hora
        with mock.patch.object(app_voces, "REHACER_PAUSA_S", 0.4):
            t0 = time.monotonic()
            self.app.rehacer_huellas()
        self.assertEqual(len(momentos), 2)
        self.assertGreaterEqual(momentos[0] - t0, 0.35)
        self.assertGreaterEqual(momentos[1] - momentos[0], 0.35)

    def test_apagar_durante_la_pausa_corta_enseguida(self):
        with mock.patch.object(app_voces, "REHACER_PAUSA_S", 30.0):
            t = threading.Thread(target=self.app.rehacer_huellas, daemon=True)
            t0 = time.monotonic()
            t.start()
            time.sleep(0.3)
            self.app.jobs.closing = True
            t.join(5)
        self.assertFalse(t.is_alive())
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(self.llamadas, [])


class RehacerAlArrancarSuaveTests(RehacerBase):
    def test_al_arrancar_espera_un_rato_y_calma(self):
        self.assertGreaterEqual(app_voces.REHACER_ESPERA_S, 120)
        self.assertGreaterEqual(app_voces.REHACER_CALMA_S, 60)
        pedidos = []
        self.app.rehacer_huellas = lambda *a: pedidos.append(a)
        app_voces.Voces.rehacer_huellas_al_arrancar(self.app)
        self.assertEqual(pedidos, [(app_voces.REHACER_ESPERA_S, app_voces.REHACER_CALMA_S)])

    def test_una_cpu_que_va_y_viene_no_bloquea_la_calma(self):
        """Una muestra de cada tres con la CPU alta: el tiempo esperando a la CPU se suma en la tanda y, al pasar de
        REHACER_CPU_MAX_S, la CPU ya no cuenta y la calma acaba (revision 2, P2-A: antes, nunca)."""
        reloj, n = [0.0], [0]

        def ocupado(*a, **k):
            n[0] += 1
            return "cpu" if n[0] % 3 == 0 else None

        def dormir(s):
            reloj[0] += 1.0
            if reloj[0] > 10000:  # con el tope por espera seguida no acababa nunca: que falle, no que se cuelgue
                raise AssertionError("la calma no acaba")
        self.app._rehacer_tanda = self.app._tanda_nueva()
        with mock.patch.object(carga, "ocupado", ocupado), mock.patch.object(app_voces, "_ahora", lambda: reloj[0]), \
                mock.patch.object(app_voces, "_dormir", dormir), mock.patch.object(app_voces, "REHACER_PASO_S", 1.0), \
                mock.patch.object(app_voces, "REHACER_CPU_MAX_S", 20.0), mock.patch.object(app_voces, "log"):
            self.app._rehacer_calma(60.0)
        self.assertTrue(self.app._rehacer_tanda["cpu_vencida"])
        self.assertLess(reloj[0], 200)

    def test_la_calma_tiene_que_ser_seguida(self):
        """Tenca y el PC, tranquilos `calma` segundos seguidos: un rato ocupado en medio vuelve a empezar la cuenta."""
        reloj = [0.0]
        ocupado = {5.0: "transcribiendo", 6.0: None}  # de 5 a 6 s, una transcripcion: la cuenta vuelve a cero

        def ahora():
            return reloj[0]

        def dormir(s):
            reloj[0] += 1.0

        estado = [None]

        def app_ocupada():
            for t in sorted(ocupado):
                if reloj[0] >= t:
                    estado[0] = ocupado[t]
            return estado[0]
        self.app._rehacer_ocupado = app_ocupada
        with mock.patch.object(app_voces, "_ahora", ahora), mock.patch.object(app_voces, "_dormir", dormir), \
                mock.patch.object(app_voces, "REHACER_PASO_S", 1.0), mock.patch.object(app_voces, "log"):
            self.app._rehacer_calma(10.0)
        self.assertEqual(reloj[0], 16.0)  # tranquilo desde el 6: hasta el 16

    def test_sin_huellas_por_rehacer_no_espera_la_calma(self):
        app = self.nueva_app()
        app._rehacer_calma = mock.Mock(side_effect=AssertionError("no hacia falta esperar"))
        app.jobs._voices = mock.Mock(pendientes=lambda: [])
        app.jobs.voices_on = lambda: True
        self.assertIsNone(app.rehacer_huellas(0, 60))


class SubprocesoEnReposoTests(TempTree):
    def test_speaker_vector_de_fondo_en_reposo_y_con_un_hilo(self):
        jobs = bare_jobs([])
        jobs.voice_vectors = {}
        self.wav("r.wav")
        vistos = []

        class P:
            pid = 4242

            def __init__(self, argv, **kw):
                vistos.append((argv, kw))
                self.stdout = iter([b'{"type": "result", "huellas": {"h1": [0.1]}, "segundos": 3.0}\n'])

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

        with mock.patch.object(trabajos.subprocess, "Popen", P), mock.patch.object(trabajos, "borrar_pcm_voces"):
            jobs.speaker_vector("r.wav", "h1", reposo=True, hilos=1)
            jobs.voice_vectors = {}
            jobs.speaker_vector("r.wav", "h1")  # «Recordar», con el usuario esperando: como antes
        (fondo, kw_fondo), (recordar, kw_recordar) = vistos
        self.assertEqual(fondo[fondo.index("--threads") + 1], "1")
        self.assertEqual(recordar[recordar.index("--threads") + 1], str(voices.hilos()))
        if os.name == "nt":
            self.assertTrue(kw_fondo["creationflags"] & voices.IDLE_PRIORITY)
            self.assertFalse(kw_recordar["creationflags"] & voices.IDLE_PRIORITY)
        elif trabajos.shutil.which("nice"):
            self.assertEqual(fondo[:3], ["nice", "-n", "19"])
            self.assertNotIn("nice", recordar)


class VocesConMemoriaTests(TempTree):
    """«Quién habla» al terminar una reunion (0,3-0,8 GB): con poca memoria libre espera un poco antes de empezar."""

    def job(self):
        return types.SimpleNamespace(stage="Preparando…", cancel=False, name="r.wav")

    def test_espera_a_que_haya_memoria_y_lo_dice(self):
        jobs, job = bare_jobs([]), self.job()
        estados = iter([True, True, False])
        vistos = []
        with mock.patch.object(carga, "poca_memoria", lambda *a: next(estados)), \
                mock.patch.object(trabajos, "log") as log, \
                mock.patch.object(trabajos.time, "sleep", lambda s: vistos.append(job.stage)):
            self.assertTrue(jobs._esperar_memoria(job))
        self.assertEqual(vistos, ["Esperando a que el PC tenga memoria libre…"])
        self.assertEqual(job.stage, "Preparando…")
        linea = log.call_args.args[0]
        self.assertEqual(linea, "   voces: el PC tiene poca memoria libre; se espera (como mucho 5 min)")
        self.assertEqual(diagnostico.diag_line(linea), linea)

    def test_con_memoria_no_espera_y_con_tope_sigue(self):
        jobs, job = bare_jobs([]), self.job()
        with mock.patch.object(carga, "poca_memoria", return_value=False):
            self.assertFalse(jobs._esperar_memoria(job))
        t0 = time.monotonic()
        with mock.patch.object(carga, "poca_memoria", return_value=True), mock.patch.object(trabajos, "log"):
            self.assertTrue(jobs._esperar_memoria(job, tope=0.3, paso=0.05))
        self.assertLess(time.monotonic() - t0, 2)

    def test_cancelar_mientras_espera(self):
        jobs, job = bare_jobs([]), self.job()
        job.cancel = True
        with mock.patch.object(carga, "poca_memoria", return_value=True), mock.patch.object(trabajos, "log"), \
                self.assertRaises(trabajos.engines.Cancelled):
            jobs._esperar_memoria(job, paso=0.01)
        self.assertEqual(job.stage, "Preparando…")

    def test_run_voices_lo_pide_antes_del_subproceso_solo_la_automatica(self):
        """La de al terminar una reunion espera; la pulsada a mano, no (revision 2, P3-B)."""
        with open(os.path.join(APP, "trabajos.py"), encoding="utf-8") as f:
            src = f.read()
        cuerpo = src[src.index("    def _run_voices(self, job):"):]
        self.assertLess(cuerpo.index('if getattr(job, "auto", False):'), cuerpo.index("self._esperar_memoria(job)"))
        self.assertLess(cuerpo.index("self._esperar_memoria(job)"),
                        cuerpo.index('self._voices_subprocess(job, ["--diarize"'))
        jobs = bare_jobs([])
        jobs.queues = {"voces": types.SimpleNamespace(put=lambda j: None)}
        jobs.voices_on = lambda: True
        jobs.library = types.SimpleNamespace(find=lambda rel: None)
        self.wav("r.wav")
        self.wav("s.wav")
        with mock.patch.object(voices, "available", return_value=(True, None)), mock.patch.object(trabajos, "log"):
            jobs.submit_voices("r.wav", auto=True)
            jobs.submit_voices("s.wav")
        self.assertEqual([j.auto for j in jobs.list], [True, False])


# ----------------------------------------------------------------------------- precargas del arranque

class PrecargaTests(TempTree):
    def jobs(self):
        j = bare_jobs([])
        j.settings = types.SimpleNamespace(get=lambda: {"live_preset": "medium", "preset": "rapido"})
        j.live_worker = mock.Mock()
        j.local = types.SimpleNamespace(worker=mock.Mock())
        return j

    def test_con_poca_memoria_libre_no_precarga_el_modelo(self):
        j = self.jobs()
        with mock.patch.object(trabajos, "preload_model", return_value=("live", "medium")), \
                mock.patch.object(carga, "memoria", return_value=(8 * carga.GB, int(1.5 * carga.GB))), \
                mock.patch.object(trabajos, "log") as log:
            self.assertIsNone(j.preload())
        j.live_worker.ensure.assert_not_called()
        linea = log.call_args_list[-1].args[0]
        self.assertEqual(linea, "no se precarga medium: el PC tiene 1.5 GB de memoria libre (se carga al empezar la "
                                "reunión)")
        self.assertEqual(diagnostico.diag_line(linea), linea)

    def test_con_memoria_o_sin_saberlo_precarga_como_antes(self):
        for mem in ((16 * carga.GB, 6 * carga.GB), None):
            with self.subTest(mem=mem):
                j = self.jobs()
                with mock.patch.object(trabajos, "preload_model", return_value=("live", "medium")), \
                        mock.patch.object(carga, "memoria", return_value=mem), mock.patch.object(trabajos, "log"):
                    self.assertEqual(j.preload(), ("live", "medium"))
                j.live_worker.ensure.assert_called_once()

    def test_las_transcripciones_solo_en_linea_no_se_abren_al_arrancar(self):
        self.write("a.srt", "1\n00:00:00,000 --> 00:00:01,000\nhola\n")
        self.write("b.srt", "1\n00:00:00,000 --> 00:00:01,000\nadios\n")
        lib = types.SimpleNamespace(flat=[{"_abs": os.path.join(self.root, n + ".wav"), "txt": False, "srt": True}
                                          for n in ("a", "b")])
        t = biblioteca.Transcripts()
        leidos = []
        load = t.load
        t.load = lambda base: leidos.append(os.path.basename(base)) or load(base)
        with mock.patch.object(biblioteca, "_solo_en_linea", lambda p: p.endswith("b.srt")):
            t.warm(lib, pausa=0)
        self.assertEqual(leidos, ["a"])


# ----------------------------------------------------------------------------- diagnostico

class DiagnosticoPCTests(TempTree):
    def test_el_diagnostico_dice_la_memoria_del_pc(self):
        app = server.App.__new__(server.App)
        app.settings = server.Store(os.path.join(self.data_dir, "settings.json"), server.DEFAULT_SETTINGS)
        with mock.patch.object(carga, "memoria", return_value=(8 * carga.GB, 2 * carga.GB)):
            texto = app.diagnostico({})["texto"]
        self.assertIn("PC: ", texto)
        self.assertIn("memoria 8,0 GB, libre 2,0 GB", texto)


# ----------------------------------------------------------------------------- instalar.ps1

def _sin_heredocs(ps1):
    """El script sin el contenido de sus here-strings @'...'@ (lo que corre en segundo plano con Invoke-Fondo) ni el
    del C# de Add-Type (@"..."@)."""
    return re.sub(r"@'\n.*?\n'@", "@''@", re.sub(r'@"\n.*?\n"@', '@""@', ps1, flags=re.S), flags=re.S)


def _funcion(ps1, nombre):
    m = re.search(r"^function " + re.escape(nombre) + r"\b.*?^\}$", ps1, re.S | re.M)
    return m.group(0) if m else ""


class InstaladorNoSeCongelaTests(unittest.TestCase):
    """Con ventana, el hilo de la ventana no puede quedarse segundos esperando: lo que tarda va en Invoke-Fondo (un
    runspace aparte) y la ventana se atiende mientras. En Windows lo mide de verdad lookfeel-e2e
    («*.ventana_responde»)."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(APP, "instalar.ps1"), encoding="utf-8-sig") as f:
            cls.ps1 = f.read().replace("\r\n", "\n")

    def test_lo_que_tarda_no_va_en_el_hilo_de_la_ventana(self):
        fuera = _sin_heredocs(self.ps1)
        # funciones que solo se ejecutan dentro de Invoke-Fondo (se les pasa su texto)
        for n in ("Find-Python", "Test-Grabadora", "Hide-Console", "Add-TipoLnk"):
            self.assertIn(f'@("{n}")', fuera, n)
            fuera = fuera.replace(_funcion(fuera, n), "")
        for patron in (r"&\s*\$py\b", r"&\s*winget\b", r"Get-NetTCPConnection", r"Get-CimInstance", r"\bnetstat\b",
                       r"Invoke-RestMethod", r"Start-Sleep -Seconds", r"Add-Type -(TypeDefinition|MemberDefinition)"):
            self.assertNotRegex(fuera, patron)
        # los Start-Sleep que quedan, de pocos milisegundos y atendiendo la ventana (Wait-Ui, Invoke-Fondo, Finish-Ui)
        for m in re.finditer(r"Start-Sleep -Milliseconds (\$?\w+)", fuera):
            self.assertIn(m.group(1), ("30", "40", "50", "$ms"), m.group(0))

    def test_invoke_fondo_atiende_la_ventana_mientras_espera(self):
        f = _funcion(self.ps1, "Invoke-Fondo")
        self.assertIn("$ps.BeginInvoke()", f)
        self.assertRegex(f, r"while \(-not \$h\.IsCompleted\) \{\n\s+"
                         r"Read-Fondo \$q; Pump; Start-Sleep -Milliseconds 40\n")
        self.assertIn("[System.Windows.Forms.Application]::DoEvents()", _funcion(self.ps1, "Pump"))
        self.assertIn("Pump", _funcion(self.ps1, "Wait-Ui"))

    def test_un_paso_que_no_acaba_se_dice_y_deja_cerrar_sin_matar_nada(self):
        """Invoke-Fondo esperaba sin tope: con WMI roto o pip colgado, la ventana seguia viva para siempre y «Cerrar»
        estaba vetado. Ahora, pasado el tope del paso, lo dice (ventana e instalar.log) y deja cerrar; no mata nada."""
        f = _funcion(self.ps1, "Invoke-Fondo")
        self.assertRegex(f, r"^function Invoke-Fondo\(.*\[int\]\$tope = 600\) \{")
        self.assertIn("([DateTime]::UtcNow - $t0).TotalSeconds -ge $tope", f)
        self.assertIn("Este paso está tardando más de lo normal. Puedes seguir esperando o cerrar la ventana.", f)
        aviso = f[f.index("-ge $tope"):f.index("$r = $ps.EndInvoke($h)")]
        self.assertIn("Log-File", aviso)
        self.assertIn("$script:ui.tarda = $true", aviso)
        for matar in (".Stop()", "Kill", "Stop-Process", "taskkill", "Dispose"):
            self.assertNotIn(matar, aviso)
        # cerrada por el usuario: sale sin esperar; si el paso acaba, vuelve el veto
        self.assertIn("-not $script:ui.form.Visible", aviso)
        self.assertIn("$script:ui.tarda = $false", aviso)
        w = _funcion(self.ps1, "New-InstallerWindow")
        self.assertIn("if (-not $script:ui.done -and -not $script:ui.tarda) { $e.Cancel = $true", w)
        self.assertIn("tarda = $false", w[w.index("$script:ui = @{"):])

    def test_el_aviso_de_que_tarda_dice_que_cerrar_deja_la_instalacion_a_medias(self):
        """Cerrar tras el aviso deja pip o winget sueltos y sin hacer los pasos siguientes (accesos directos,
        «Aplicaciones instaladas»): el aviso lo dice y pide volver a abrir el instalador más tarde (dos pip a la vez
        sobre el mismo Python, no). Sin matar nada (test anterior)."""
        f = _funcion(self.ps1, "Invoke-Fondo")
        m = re.search(r'\$tarda = "([^"]+)"', f)
        self.assertTrue(m)
        aviso = m.group(1)
        self.assertIn("Si la cierras, la instalación queda a medias", aviso)
        self.assertIn("este paso sigue un rato en segundo plano y los siguientes no se hacen", aviso)
        self.assertIn("vuelve a abrir INSTALAR.bat dentro de unos minutos", aviso)
        # desde Setup.exe no hay un INSTALAR.bat a mano (como en Fail)
        self.assertIn('if ($DesdeSetup) { $tarda = $tarda -replace "vuelve a abrir INSTALAR\\.bat", '
                      '"vuelve a abrir el Setup de $AppName" }', f)
        self.assertLess(f.index("$tarda = $tarda -replace"), f.index("$script:ui.status.Text = $tarda"))

    def test_pip_y_winget_con_un_tope_que_no_corta_una_instalacion_lenta(self):
        m = re.search(r"^\$TopePipS = (\d+)$", self.ps1, re.M)
        self.assertTrue(m)
        self.assertGreaterEqual(int(m.group(1)), 1195 * 1.5)  # la instalacion entera de la CI, con margen
        self.assertLess(self.ps1.index("$TopePipS = "), self.ps1.index("$null = Invoke-Fondo $CodigoExe"))
        self.assertIn("@() $TopePipS", _funcion(self.ps1, "Pip-Install"))
        self.assertIn('Invoke-Fondo $CodigoExe @{ exe = "winget"; argv = $WingetPython } @() $TopePipS', self.ps1)

    def test_register_app_mide_el_tamano_en_segundo_plano(self):
        """Register-App recorria _app entera (-Recurse) en el hilo de la ventana para el tamano de «Aplicaciones
        instaladas»: ahora en Invoke-Fondo. Lo demas (registro y accesos directos por COM) sigue en este hilo."""
        f = _funcion(self.ps1, "Register-App")
        self.assertIn("$bytes = (Invoke-Fondo '[pscustomobject]@{ v = (Get-ChildItem -LiteralPath $appDir -Recurse "
                      "-File -ErrorAction SilentlyContinue | Measure-Object -Property Length -Sum).Sum }' "
                      "@{ appDir = $appDir }).v", f)
        self.assertEqual(f.count("-Recurse"), 1)

    def test_pip_y_las_comprobaciones_van_en_segundo_plano(self):
        pip = _funcion(self.ps1, "Pip-Install")
        self.assertIn("Invoke-Fondo $CodigoExe", pip)
        for mod in ("faster_whisper", "sherpa_onnx", "win32com.client", "webview"):
            self.assertRegex(self.ps1, r'Invoke-Fondo \$CodigoSalida @\{ exe = \$py; argv = @\("-c", "import '
                             + re.escape(mod))

    def test_el_runspace_se_abre_antes_de_ensenar_la_ventana(self):
        w = _funcion(self.ps1, "New-InstallerWindow")
        self.assertLess(w.index("Open-Fondo"), w.index("$f.Show()"))
        # el Restart propio, en su linea (no el del manejador del temporizador): justo antes de arrancarlo
        # (revision 2, P2-B: el test encontraba el del manejador y pasaba igual sin el arreglo)
        lineas = [x.strip() for x in w.split("\n")]
        i = next(k for k, x in enumerate(lineas) if x.startswith("$script:latido.Restart()"))
        self.assertEqual(lineas[i + 1], "$tm.Start()")
        self.assertLess(w.index("$f.Show()"), w.index(lineas[i]))
        for nombre in ("$CodigoExe = @'", "$CodigoSalida = @'"):  # un programa que no arranca no hereda el rc de otro
            i = self.ps1.index(nombre)
            self.assertEqual(self.ps1[i:].split("\n")[1], "$global:LASTEXITCODE = $null")

    def test_al_actualizar_prueba_primero_el_python_de_antes(self):
        """El python.txt de la instalacion que se actualiza, el primero: tiene las librerias (otro mas nuevo las
        instalaria todas otra vez) y no hace falta probar los demas (en el runner, 23 s)."""
        fp = _funcion(self.ps1, "Find-Python")
        self.assertLess(fp.index("if ($Previo) { $tries = @(, @($Previo)) + $tries }"),
                        fp.index("foreach ($t in $tries)"))
        fondo = _funcion(self.ps1, "Find-PythonFondo")
        self.assertIn("(Join-Path $app 'python.txt')", fondo)
        self.assertIn("@{ MaxPy = $MaxPy; Previo = $previo }", fondo)

    def test_find_python_no_recorre_program_files(self):
        """Get-ChildItem -Path "...\\Python*" -Recurse recorria la carpeta de arriba (Program Files) entera: en la CI,
        Find-Python con un Python valido delante no acababa en 120 s. Ahora, solo el primer nivel."""
        codigo = [x for x in _funcion(self.ps1, "Find-Python").split("\n") if not x.strip().startswith("#")]
        self.assertFalse([x for x in codigo if "-Recurse" in x or "\\Python*" in x])
        self.assertTrue([x for x in codigo if '-Directory -Filter "Python*"' in x])

    def test_el_log_dice_la_hora_de_cada_paso_y_lo_mas_largo_sin_atender(self):
        self.assertIn('Log-File ("> $text  [" + (Get-Date -Format "HH:mm:ss") + "]")', _funcion(self.ps1, "Step"))
        # sin miles, y en que paso (para saber donde estuvo el hueco)
        self.assertIn('"ventana: lo más largo sin atenderla, {0:0.0} s (en «{1}»)"', _funcion(self.ps1, "Finish-Ui"))
        self.assertIn("$script:pasoActual = $text", _funcion(self.ps1, "Step"))
        self.assertIn("$tm.Add_Tick(", _funcion(self.ps1, "New-InstallerWindow"))

    def test_el_e2e_mide_si_la_ventana_responde(self):
        with open(os.path.join(os.path.dirname(APP), "scripts", "e2e", "lookfeel_e2e.ps1"), encoding="utf-8") as f:
            e2e = f.read()
        run = _funcion(e2e.replace("\r\n", "\n"), "Run-Installer")
        self.assertIn("[E2E.Sonda]::Responde($h, 500)", run)
        self.assertIn('Check "$label.ventana_responde" ($peor -lt 2.5)', run)
        self.assertIn('Run-Installer $vExtr "v.chuleta_instalador" 35 $false', e2e)  # el de la Chuleta de antes, no
        self.assertIn('Check "$label.ventana_latido" ($null -ne $hueco -and $hueco -lt 4.0)', run)

    def test_la_fase_v_tiene_tope_holgado_y_cabe_en_el_job(self):
        """El instalador de antes (fase v) ha tardado hasta 1195 s y un run se cortó a los 20 min sin fallo del
        producto: su tope es de 35 min y el del job deja sitio para eso y el resto del E2E (11-13 min)."""
        import re
        raiz = os.path.dirname(APP)
        with open(os.path.join(raiz, "scripts", "e2e", "lookfeel_e2e.ps1"), encoding="utf-8") as f:
            tope_v = int(re.search(r'Run-Installer \$vExtr "v\.chuleta_instalador" (\d+)', f.read()).group(1))
        with open(os.path.join(raiz, ".github", "workflows", "lookfeel-e2e.yml"), encoding="utf-8") as f:
            job = int(re.search(r"^    timeout-minutes: (\d+)", f.read(), re.M).group(1))
        self.assertGreaterEqual(tope_v * 60, 1195 * 1.5)
        self.assertGreaterEqual(job, tope_v + 30)

    def test_voces_memoria_se_lanza_con_estos_cambios(self):
        with open(os.path.join(os.path.dirname(APP), ".github", "workflows", "voces-memoria.yml"),
                  encoding="utf-8") as f:
            yml = f.read()
        for p in ("_app/app_voces.py", "_app/carga.py", "_app/trabajos.py"):
            self.assertIn(f'"{p}"', yml)


@unittest.skipUnless(sys.platform == "win32", "solo Windows (PowerShell 5.1)")
class InvokeFondoWindowsTests(unittest.TestCase):
    """Invoke-Fondo de verdad, sin ventana: devuelve lo del bloque, pasa las lineas por Say y la funcion enviada."""

    def ps(self, body):
        from test_desinstalar import run_ps_functions
        return run_ps_functions(os.path.join(APP, "instalar.ps1"),
                                ["Pump", "Wait-Ui", "Get-FnText", "Invoke-Fondo", "Read-Fondo", "Test-Grabadora"],
                                "$script:ui = $null; $script:fondo = $null; $script:dichas = @(); "
                                "function Log-File($t) { }; "
                                "function Say($t, $c = 'Gray') { $script:dichas += \"$c|$t\" }; "
                                + body)

    def test_devuelve_y_dice(self):
        out = self.ps(
            "$codigo = @'\nSay 'uno'; Say 'dos' Yellow; [pscustomobject]@{ v = $x * 2 }\n'@\n"
            "$r = Invoke-Fondo $codigo @{ x = 21 }; Write-Output ('R=' + $r.v); "
            "Write-Output ('D=' + ($script:dichas -join ';'))")
        self.assertIn("R=42", out)
        self.assertIn("D=Gray|uno;Yellow|dos", out)

    def test_un_programa_y_su_codigo_de_salida(self):
        py = sys.executable.replace("'", "''")
        out = self.ps(
            "$c = @'\n& $exe @argv 2>&1 | ForEach-Object { Say \"    $_\" }\n"
            "[pscustomobject]@{ rc = $LASTEXITCODE }\n'@\n"
            f"$r = Invoke-Fondo $c @{{ exe = '{py}'; argv = @('-c', 'import sys; print(''hola''); sys.exit(3)') }}; "
            "Write-Output ('RC=' + $r.rc); Write-Output ('D=' + ($script:dichas -join ';'))")
        self.assertIn("RC=3", out)
        self.assertIn("D=Gray|    hola", out)

    def test_find_python_con_el_de_antes(self):
        from test_desinstalar import run_ps_functions
        py = sys.executable.replace("'", "''")
        t0 = time.monotonic()
        out = run_ps_functions(os.path.join(APP, "instalar.ps1"), ["Find-Python"],
                               f"function Say($t, $c) {{ }}; $MaxPy = 399; $Previo = '{py}'; "
                               "Write-Output ('P=' + (Find-Python))")
        m = re.search(r"P=(.*)", out)
        self.assertTrue(m, out)
        self.assertEqual(os.path.normcase(m.group(1).strip()), os.path.normcase(sys.executable))
        # con el de antes delante, segundos (con el recorrido de Program Files, mas de 120 s en la CI)
        self.assertLess(time.monotonic() - t0, 20)

    def test_find_python_tarda_poco(self):
        """Sin el recorrido de Program Files: en un runner de la CI, segundos (antes, mas de 120 s)."""
        from test_desinstalar import run_ps_functions
        t0 = time.monotonic()
        out = run_ps_functions(os.path.join(APP, "instalar.ps1"), ["Find-Python"],
                               "function Say($t, $c) { }; $MaxPy = 399; $Previo = ''; "
                               "Write-Output ('P=' + (Find-Python))")
        m = re.search(r"P=(.*)", out)
        self.assertTrue(m and m.group(1).strip().lower().endswith("python.exe"), out)  # encuentra uno (el del PATH)
        self.assertLess(time.monotonic() - t0, 60)

    def test_un_paso_que_pasa_del_tope_se_dice_y_se_sigue_esperando(self):
        out = self.ps("$script:logs = @(); function Log-File($t) { $script:logs += \"$t\" }; "
                      "$r = Invoke-Fondo 'Start-Sleep -Seconds 3; [pscustomobject]@{ v = 7 }' @{} @() 1; "
                      "Write-Output ('V=' + $r.v); Write-Output ('L=' + ($script:logs -join ';'))")
        self.assertIn("V=7", out)  # no se ha cortado: ha esperado al final
        # (solo ASCII: la salida de powershell.exe puede llegar en otra pagina de codigos)
        self.assertRegex(out, r"L=.*1 s en .*se sigue esperando y la ventana ya se puede cerrar")
        self.assertIn("lo normal. Puedes seguir esperando o cerrar la ventana.", out)

    def test_una_funcion_enviada_y_un_fallo(self):
        out = self.ps("$r = Invoke-Fondo '[pscustomobject]@{ v = [bool](Test-Grabadora) }' @{} @('Test-Grabadora'); "
                      "Write-Output ('G=' + $r.v); $f = Invoke-Fondo 'throw \"mal\"'; "
                      "Write-Output ('F=' + ($null -eq $f))")
        self.assertIn("G=False", out)
        self.assertIn("F=True", out)


if __name__ == "__main__":
    unittest.main()
