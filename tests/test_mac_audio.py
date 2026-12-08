# -*- coding: utf-8 -*-
"""Audio del sistema en macOS (_app/mac_audio.py) sin tocar Core Audio de verdad: CoreAudio, Foundation y soundcard
son modulos falsos metidos en sys.modules, asi que corre igual en Linux, Windows y Mac (sin pyobjc ni soundcard y sin
que macOS pida ningun permiso). La captura real la prueba mac/ci_tap.py en la CI de macOS."""
import collections
import importlib.util
import io
import json
import os
import subprocess
import sys
import threading
import time
import types
import unittest
import warnings
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(HERE), "_app")
if APP not in sys.path:
    sys.path.insert(0, APP)

import mac_audio  # noqa: E402
import recorder  # noqa: E402

# ningun hilo ni espera de estos tests pasa de aqui; en Windows, time.sleep(0.001) duerme ~15 ms y los dobles van
# mas despacio
TOPE = 30.0 if sys.platform == "win32" else 10.0


def esperar(cond, tope=TOPE):
    fin = time.monotonic() + tope
    while time.monotonic() < fin:
        if cond():
            return True
        time.sleep(0.005)
    return cond()


class Falsos:
    """CoreAudio + Foundation + soundcard de mentira, con un registro de las llamadas en orden.

    salida: id de la salida predeterminada (None = no hay salida). fuente(i): el bloque i del agregado (None = no hay
    mas audio). procesos: [(id de objeto, pid, bundle o None, salida activa)]."""

    def __init__(self, fuente=None, procesos=(), pausa=0.0, limite=None):
        self.log, self.descs, self.confs = [], [], []
        self.salida = 10
        self.salidas = {10: ("UID-ALTAVOCES", "Altavoces"), 11: ("UID-CASCOS", "Cascos")}
        self.procesos = list(procesos)
        self.fuente = fuente or (lambda i: np.full((480, 2), 0.1, np.float32))
        self.pausa, self.limite, self.lecturas = pausa, limite, 0
        self.al_leer = None          # callback(i) a mitad de la lectura (p. ej. cambiar de salida)
        self.err_tap = self.err_agg = 0
        self.entradas_delante = []   # canales de entrada de la salida (cascos con micro, loopback): van antes del tap
        self.canales_pedidos = []    # lo que se pide a soundcard al abrir el agregado
        self.delante = None          # delante(i, k): lo que llevan esas entradas si se leen todos los canales
        self.atascado = False        # la lectura no entrega nada (como soundcard en Mac: cola vacia para siempre)
        self.permiso = True          # el tono propio llega al tap; False: el tap da ceros tambien con el tono sonando
        self.tonos = []              # (samplerate, senal) de cada tono emitido por la salida predeterminada
        self.tono_pend = 0           # bloques del tap que aun llevan el tono
        self.tono_error = False      # abrir la salida para el tono falla
        self.bloquea_abrir = None    # threading.Event: arrancar la lectura del agregado espera a que se ponga
        self.bloquea_cerrar = None   # lo mismo al parar la lectura
        self.err_agg_solo = 0        # error al crear el agregado sin subdispositivos (solo el tap)
        self.liberados = []          # direcciones que han pasado por CFRelease
        self.cffi = self._cffi()
        self.ids = iter(range(70, 1000))
        self.CoreAudio, self.Foundation = self._coreaudio(), self._foundation()
        self.soundcard, self.coreaudio = self._soundcard()

    def modulos(self):
        return {"CoreAudio": self.CoreAudio, "Foundation": self.Foundation, "soundcard": self.soundcard,
                "soundcard.coreaudio": self.coreaudio, "cffi": self.cffi}

    def _cffi(self):
        # CFRelease de mentira: con el cffi de verdad (CI de Mac) liberaria direcciones inventadas
        f = self
        m = types.ModuleType("cffi")

        class FFI:
            def cdef(self, _):
                pass

            def dlopen(self, ruta):
                assert ruta.endswith("CoreFoundation"), ruta
                return types.SimpleNamespace(CFRelease=f.liberados.append)

            def cast(self, _, n):
                return n
        m.FFI = FFI
        return m

    # --- CoreAudio (pyobjc) ---
    def _coreaudio(self):
        f = self
        m = types.ModuleType("CoreAudio")

        class Desc:
            def __init__(self):
                self.excl = self.name = self.uuid = self.private = self.mute = None

            @classmethod
            def alloc(cls):
                return cls()

            def initStereoGlobalTapButExcludeProcesses_(self, excl):
                self.excl = list(excl)
                f.descs.append(self)
                return self

            def setName_(self, v):
                self.name = v

            def setUUID_(self, v):
                self.uuid = v

            def UUID(self):
                return self.uuid

            def setPrivate_(self, v):
                self.private = v

            def setMuteBehavior_(self, v):
                self.mute = v

        def create_tap(desc, _):
            f.log.append("crea tap")
            return (f.err_tap, 0) if f.err_tap else (0, next(f.ids))

        def create_agg(conf, _):
            f.log.append("crea agregado")
            f.confs.append(conf)
            err = f.err_agg_solo if f.err_agg_solo and "subdevices" not in conf else f.err_agg
            return (err, 0) if err else (0, next(f.ids))

        m.CATapDescription = Desc
        m.AudioHardwareCreateProcessTap = create_tap
        m.AudioHardwareCreateAggregateDevice = create_agg
        m.AudioHardwareDestroyAggregateDevice = lambda i: f.log.append(f"destruye agregado {i}")
        m.AudioHardwareDestroyProcessTap = lambda i: f.log.append(f"destruye tap {i}")
        # pyobjc da algunas claves como bytes y otras como str: mac_audio las pasa todas a str
        for k, v in (("NameKey", b"name"), ("UIDKey", b"uid"), ("MainSubDeviceKey", "master"),
                     ("IsPrivateKey", b"private"), ("IsStackedKey", "stacked"), ("TapAutoStartKey", "tapautostart"),
                     ("SubDeviceListKey", b"subdevices"), ("TapListKey", "taps")):
            setattr(m, "kAudioAggregateDevice" + k, v)
        m.kAudioSubDeviceUIDKey, m.kAudioSubTapUIDKey, m.kAudioSubTapDriftCompensationKey = b"uid", "uid", b"drift"
        return m

    def _foundation(self):
        m = types.ModuleType("Foundation")
        n = iter(range(1, 1000))

        class UUID:
            def __init__(self):
                self.s = f"TAP-{next(n)}"

            def UUIDString(self):
                return self.s

        m.NSUUID = types.SimpleNamespace(UUID=UUID)
        return m

    # --- soundcard (cffi) ---
    def _soundcard(self):
        f = self
        sc = types.ModuleType("soundcard")
        ca = types.ModuleType("soundcard.coreaudio")

        class Player:
            def __init__(self, samplerate):
                self.sr = samplerate

            def __enter__(self):
                if f.tono_error:
                    raise OSError("no se puede abrir la salida")
                return self

            def __exit__(self, *a):
                pass

            def play(self, data, wait=True):
                assert not wait, "play(wait=True) espera sin tope a la unidad"
                f.tonos.append((self.sr, np.array(data)))
                if f.permiso:
                    f.tono_pend = 10  # los 100 ms del tono, en los bloques que se lean a partir de ahora

        def default_speaker():
            if f.salida is None:
                raise AssertionError("Core Audio does not have the requested property")
            return types.SimpleNamespace(id=f.salida, name=f.salidas[f.salida][1],
                                         player=lambda samplerate, channels=None, blocksize=None: Player(samplerate))

        def get_property(target, selector, ctype, scope=None):
            if selector == mac_audio.P_CONF:
                assert scope == mac_audio.ENTRADA and ctype == "AudioBufferList", (scope, ctype)
                bufs = [types.SimpleNamespace(mNumberChannels=c) for c in f.entradas_delante + [2]]
                return [types.SimpleNamespace(mNumberBuffers=len(bufs), mBuffers=bufs)]
            if target == mac_audio.SISTEMA and selector == mac_audio.P_PROCESOS:
                return [p[0] for p in f.procesos]
            if selector == mac_audio.P_UID:
                return [f.salidas[target][0]]
            p = next((p for p in f.procesos if p[0] == target), None)
            if p is None:
                raise AssertionError("Core Audio does not have the requested property")
            if selector == mac_audio.P_SALIDA_ACTIVA:
                return [int(p[3])]
            if selector == mac_audio.P_PID:
                return [p[1]]
            if selector == mac_audio.P_BUNDLE:
                if p[2] is None:
                    raise AssertionError("Core Audio does not have the requested property")
                return [p[2] or None]  # "" = la propiedad existe pero es NULL
            raise AssertionError(selector)

        class Rec:
            def __init__(self, dev_id, channels):
                self.dev_id, self.channels = dev_id, channels

            def __enter__(self):
                if f.bloquea_abrir is not None and self.dev_id != "micro":
                    f.bloquea_abrir.wait(TOPE)  # AudioOutputUnitStart esperando a un aviso que nadie contesta
                f.log.append(f"abre {self.dev_id}")
                if f.atascado and self.dev_id != "micro":
                    self._queue = collections.deque()  # siempre vacia: record() se quedaria esperando sin tope
                return self

            def __exit__(self, *a):
                if f.bloquea_cerrar is not None and self.dev_id != "micro":
                    f.bloquea_cerrar.wait(TOPE)
                f.log.append(f"cierra {self.dev_id}")

            def record(self, numframes=None):
                q = getattr(self, "_queue", None)
                assert q is None or q, "record() con la cola vacia"
                if self.dev_id == "micro":
                    time.sleep(0.01)
                    return np.zeros((480, 1), np.float32)
                i = f.lecturas
                if f.limite is not None and i >= f.limite:
                    time.sleep(0.002)
                    return np.zeros((0, self.channels), np.float32)
                f.lecturas += 1
                if f.al_leer:
                    f.al_leer(i)
                if f.pausa:
                    time.sleep(f.pausa)
                if isinstance(self.channels, int) and self.channels > 2:  # todos los canales: delante, luego el tap
                    k = self.channels - 2
                    d = f.delante(i, k) if f.delante else np.zeros((480, k), np.float32)
                    return np.concatenate([d, f.fuente(i)], axis=1)
                d = f.fuente(i)
                if f.tono_pend > 0:  # el tono propio suena: con permiso el tap lo ve sumado a lo demas
                    f.tono_pend -= 1
                    d = np.asarray(d, np.float32) + np.float32(0.001)
                return d

        class Mic:
            def __init__(self, id):
                self.id, self.name = id, "Micro" if id == "micro" else f"agregado {id}"
                self.channels = 1 if id == "micro" else 2

            def recorder(self, samplerate, channels=None, blocksize=None):
                assert samplerate == 48000 and blocksize == 480, (samplerate, blocksize)
                if self.id != "micro":
                    f.canales_pedidos.append(channels)
                return Rec(self.id, channels)

        ca.default_speaker = default_speaker
        ca._CoreAudio = types.SimpleNamespace(get_property=get_property, CFString_to_str=lambda x: x[0])
        # direccion del CFStringRef: 0 si es NULL; si no, una inventada por valor (se mira en liberados)
        ca._ffi = types.SimpleNamespace(cast=lambda t, v: 0 if v is None else 1000 + len(v))
        ca._Microphone = Mic
        sc.coreaudio = ca
        sc.default_microphone = lambda: Mic("micro")
        sc.all_microphones = lambda: [Mic("micro")]
        sc.default_speaker = default_speaker
        sc.all_speakers = lambda: [default_speaker()]
        return sc, ca


def mac(version="14.4"):
    """macOS de mentira para taps_disponibles."""
    return (mock.patch.object(sys, "platform", "darwin"),
            mock.patch("platform.mac_ver", return_value=(version, ("", "", ""), "arm64")))


class TapTests(unittest.TestCase):
    def setUp(self):
        self.f = Falsos()
        p = mock.patch.dict(sys.modules, self.f.modulos())
        p.start()
        self.addCleanup(p.stop)

    def test_tap_y_agregado_privados_sin_silenciar_con_la_salida_de_reloj(self):
        with mac_audio.Tap(uid_salida="UID-X") as t:
            self.assertTrue(t.tap_id and t.agg_id)
        d = self.f.descs[0]
        self.assertEqual(d.excl, [])          # global: todos los procesos
        self.assertIs(d.private, True)
        self.assertEqual(d.mute, 0)           # CATapUnmuted
        conf = self.f.confs[0]
        self.assertTrue(all(isinstance(k, str) for k in conf), conf)  # bytes de pyobjc pasados a str
        self.assertIs(conf["private"], True)
        self.assertIs(conf["stacked"], False)
        self.assertIs(conf["tapautostart"], True)
        self.assertEqual(conf["master"], "UID-X")
        self.assertEqual(conf["subdevices"], [{"uid": "UID-X"}])
        self.assertEqual(conf["taps"], [{"drift": True, "uid": d.uuid.UUIDString()}])
        self.assertTrue(conf["uid"].startswith("tenca-tap-"))

    def test_sin_uid_usa_la_salida_predeterminada(self):
        self.f.salida = 11
        with mac_audio.Tap():
            pass
        self.assertEqual(self.f.confs[0]["master"], "UID-CASCOS")

    def test_destruye_en_orden_inverso(self):
        with mac_audio.Tap(uid_salida="UID-X") as t:
            tap, agg = t.tap_id, t.agg_id
        self.assertEqual(self.f.log, ["crea tap", "crea agregado", f"destruye agregado {agg}", f"destruye tap {tap}"])
        self.assertIsNone(t.tap_id)
        self.assertIsNone(t.agg_id)

    def test_destruye_tambien_si_algo_falla_dentro(self):
        with self.assertRaises(RuntimeError):
            with mac_audio.Tap(uid_salida="UID-X"):
                raise RuntimeError("fallo leyendo")
        self.assertEqual([x.split()[0] for x in self.f.log], ["crea", "crea", "destruye", "destruye"])
        self.assertIn("agregado", self.f.log[2])

    def test_fallo_al_crear_el_agregado_destruye_el_tap(self):
        self.f.err_agg = -50
        t = mac_audio.Tap(uid_salida="UID-X")
        with self.assertRaises(OSError) as e:
            with t:
                self.fail("no debe entrar")
        self.assertIn("-50", str(e.exception))
        self.assertEqual(self.f.log, ["crea tap", "crea agregado", "destruye tap 70"])
        self.assertIsNone(t.tap_id)

    def test_fallo_al_crear_el_tap_no_destruye_nada(self):
        self.f.err_tap = 560947818
        with self.assertRaises(OSError):
            with mac_audio.Tap(uid_salida="UID-X"):
                pass
        self.assertEqual(self.f.log, ["crea tap"])


class VersionTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(sys.modules, Falsos().modulos())
        p.start()
        self.addCleanup(p.stop)

    def disponibles(self, version):
        a, b = mac(version)
        with a, b:
            return mac_audio.taps_disponibles()

    def test_suelo_14_4(self):
        self.assertEqual(self.disponibles("14.3.1"), (False, mac_audio.MOTIVO_VERSION))
        self.assertEqual(self.disponibles("14.0"), (False, mac_audio.MOTIVO_VERSION))
        self.assertEqual(self.disponibles("13.6.9"), (False, mac_audio.MOTIVO_VERSION))
        self.assertEqual(self.disponibles("14.4"), (True, None))
        self.assertEqual(self.disponibles("15.7.2"), (True, None))
        self.assertEqual(self.disponibles("26"), (True, None))

    def test_el_motivo_dice_que_hacer(self):
        self.assertIn("macOS 14.4 o posterior", mac_audio.MOTIVO_VERSION)

    def test_fuera_de_mac_no(self):
        with mock.patch.object(sys, "platform", "win32"):
            ok, motivo = mac_audio.taps_disponibles()
        self.assertFalse(ok)
        self.assertTrue(motivo)

    def test_sin_simbolos_de_pyobjc_no(self):
        del sys.modules["CoreAudio"].AudioHardwareCreateProcessTap
        ok, motivo = self.disponibles("15.0")
        self.assertFalse(ok)
        self.assertIn("AudioHardwareCreateProcessTap", motivo)

    def test_python_con_sdk_viejo_pregunta_a_sw_vers(self):
        r = subprocess.CompletedProcess([], 0, stdout="14.3\n")
        with mock.patch("platform.mac_ver", return_value=("10.16", ("", "", ""), "x86_64")), \
                mock.patch.object(subprocess, "run", return_value=r) as run:
            self.assertEqual(mac_audio.version_macos(), (14, 3, 0))
        self.assertEqual(run.call_args[0][0][0], "/usr/bin/sw_vers")

    def test_fuera_de_mac_version_cero(self):
        with mock.patch("platform.mac_ver", return_value=("", ("", "", ""), "")):
            self.assertEqual(mac_audio.version_macos(), (0, 0, 0))


class DetectorCerosTests(unittest.TestCase):
    def test_ceros_con_alguien_sonando_es_sin_permiso(self):
        d = mac_audio.DetectorCeros()
        for _ in range(3):
            self.assertIsNone(d.feed(0.0, 1.0, True))
        self.assertEqual(d.feed(0.0, 1.0, True), "sin_permiso")

    def test_ceros_sin_nadie_sonando_no_concluye(self):
        d = mac_audio.DetectorCeros()
        for _ in range(20):
            self.assertIsNone(d.feed(0.0, 1.0, False))

    def test_sin_saber_si_suena_no_concluye(self):
        d = mac_audio.DetectorCeros()
        for _ in range(20):
            self.assertIsNone(d.feed(0.0, 1.0, None))

    def test_los_ceros_han_de_ser_seguidos_con_alguien_sonando(self):
        d = mac_audio.DetectorCeros()
        for suena in (True, True, True, False, True, True, True):
            self.assertIsNone(d.feed(0.0, 1.0, suena))
        self.assertEqual(d.feed(0.0, 1.0, True), "sin_permiso")

    def test_una_muestra_es_ok_y_reinicia(self):
        d = mac_audio.DetectorCeros()
        for _ in range(5):
            d.feed(0.0, 1.0, True)
        self.assertEqual(d.estado, "sin_permiso")
        self.assertEqual(d.feed(1 / 32768, 1.0, True), "ok")
        for _ in range(3):
            self.assertEqual(d.feed(0.0, 1.0, True), "ok")   # la cuenta empieza de cero
        self.assertEqual(d.feed(0.0, 1.0, True), "sin_permiso")


class ProcesosTests(unittest.TestCase):
    def test_solo_los_que_suenan_y_sin_el_excluido(self):
        f = Falsos(procesos=[(500, 4321, "com.example.reunion", True), (501, 99, None, True),
                             (502, 7, "com.example.callado", False), (503, os.getpid(), "yo", True)])
        with mock.patch.dict(sys.modules, f.modulos()):
            self.assertEqual(mac_audio.procesos_con_salida(excluir_pid=os.getpid()),
                             [(4321, "com.example.reunion"), (99, None)])
            self.assertEqual(len(mac_audio.procesos_con_salida()), 3)

    def test_libera_cada_cfstring_y_un_bundle_nulo_no_se_lee(self):
        f = Falsos(procesos=[(500, 4321, "com.example.reunion", True), (502, 77, "", True)])
        with mock.patch.dict(sys.modules, f.modulos()):
            self.assertEqual(mac_audio.procesos_con_salida(), [(4321, "com.example.reunion"), (77, None)])
            self.assertEqual(f.liberados, [1000 + len("com.example.reunion")])  # el NULL no se libera
            self.assertEqual(mac_audio.salida_predeterminada()[1], "UID-ALTAVOCES")
            self.assertEqual(f.liberados[-1], 1000 + len("UID-ALTAVOCES"))

    def test_proceso_que_se_va_a_mitad_se_salta(self):
        f = Falsos(procesos=[(500, 4321, "com.example.reunion", True)])
        with mock.patch.dict(sys.modules, f.modulos()):
            orig = f.coreaudio._CoreAudio.get_property

            def gp(target, selector, ctype, scope=None):
                if target == 500:
                    raise AssertionError("se fue")
                return orig(target, selector, ctype, scope)
            f.coreaudio._CoreAudio = types.SimpleNamespace(get_property=gp, CFString_to_str=lambda x: x[0])
            self.assertEqual(mac_audio.procesos_con_salida(), [])


class FuenteSistemaTests(unittest.TestCase):
    def setUp(self):
        self.fuentes = []

    def tearDown(self):
        for s in self.fuentes:
            s.stopping = True
        for s in self.fuentes:
            s.join(TOPE)
            self.assertFalse(s.is_alive(), "el hilo de la fuente no se ha parado")

    RAPIDO = {"VENTANA_S": 0.05, "MIN_PRUEBA_S": 0.01, "TONO_TOPE_S": 1.0, "ARRANQUE_S": 0.2, "CIERRE_S": 0.5,
              "REINTENTO_S": 0.1, "REINTENTO_MAX_S": 0.4}

    def arrancar(self, f, check_s=None, modo=None):
        p = mock.patch.dict(sys.modules, f.modulos())
        p.start()
        self.addCleanup(p.stop)  # despues de tearDown (los hilos ya parados)
        log = []
        s = mac_audio.FuenteSistema(log=log.append, modo=modo)
        for k, v in self.RAPIDO.items():
            setattr(s, k, v)
        s.reintento_s = s.REINTENTO_S
        if check_s is not None:
            s.CHECK_S = check_s
        s.log_lineas = log
        self.fuentes.append(s)
        s.start()
        return s

    def test_mete_los_bloques_en_la_linea_de_tiempo(self):
        bloques = [np.random.default_rng(i).uniform(-0.5, 0.5, (480, 2)).astype(np.float32) for i in range(50)]
        f = Falsos(fuente=lambda i: bloques[i], limite=50)
        f.permiso = False  # que el tono de prueba no se sume: se compara el audio exacto
        reloj = iter(range(100000 + 480, 10 ** 9, 480))  # cada bloque llega justo a su hora: sin cortes que recolocar
        with mock.patch.object(recorder, "now_pos", lambda: next(reloj)):
            s = self.arrancar(f)
            self.assertTrue(esperar(lambda: s.frames >= 50 * 480), s.error)
        got = s.take_window(100000, 50 * 480)
        np.testing.assert_array_equal(got, np.concatenate(bloques))
        st = s.status()
        self.assertEqual(st["name"], "Altavoces")
        self.assertIsNone(st["error"])
        self.assertNotIn("sin_permiso", st)

    def test_mono_se_duplica_a_estereo(self):
        f = Falsos(fuente=lambda i: np.full(480, 0.25, np.float32), limite=5)
        s = self.arrancar(f)
        self.assertTrue(esperar(lambda: s.frames >= 5 * 480))
        with s.lock:
            self.assertEqual(s.buf[0][1].shape, (480, 2))

    def test_cambio_de_salida_rehace_el_tap(self):
        f = Falsos(limite=400)

        def cambia(i):
            if i == 100:
                f.salida = 11  # se conectan los cascos
        f.al_leer = cambia
        # check_s < 0: se mira la salida en cada lectura. Con 0.0 se miraba solo cuando avanzaba time.monotonic, y en
        # Windows avanza a saltos de 15,6 ms: el primer tap se leia las 400 lecturas antes de ver el cambio
        s = self.arrancar(f, check_s=-1.0)
        # y se espera a que el segundo tap este abierto: «crea agregado» lo apunta el hilo de la fuente y «abre 73» el
        # que abre la lectura, un poco despues (CI de Windows, 07/12/2026: se miraba entre los dos)
        self.assertTrue(esperar(lambda: f.lecturas >= 400 and len(f.confs) >= 2 and "abre 73" in f.log), f.log)
        self.assertEqual(s.rehechos, 1)
        self.assertEqual([c["master"] for c in f.confs], ["UID-ALTAVOCES", "UID-CASCOS"])
        # el primero se cierra entero (lectura, agregado y tap, en ese orden) antes de crear el segundo
        i = f.log.index("crea tap", 1)
        self.assertEqual(f.log[:i], ["crea tap", "crea agregado", "abre 71", "cierra 71", "destruye agregado 71",
                                     "destruye tap 70"])
        self.assertEqual(f.log[i:i + 3], ["crea tap", "crea agregado", "abre 73"])
        self.assertTrue(esperar(lambda: s.name == "Cascos"))
        self.assertTrue(any("salida predeterminada" in x for x in s.log_lineas))

    def test_lectura_atascada_no_cuelga_y_rehace_el_tap(self):
        # soundcard en Mac espera sin tope al siguiente bloque: si no llega ninguno, no se llama a record(), se rehace
        # el tap pasado SIN_DATOS_S (el doble cada vez) y el hilo se puede parar
        f = Falsos()
        f.atascado = True
        s = self.arrancar(f)
        s.SIN_DATOS_S = s.sin_datos_s = 0.1
        s.SIN_DATOS_MAX_S = 0.4
        self.assertTrue(esperar(lambda: len(f.confs) >= 4))
        self.assertIsNone(s.error)                       # record() nunca se ha llamado con la cola vacia
        self.assertEqual(s.sin_datos_s, 0.4)
        self.assertTrue(any("sin ningun bloque" in x for x in s.log_lineas))
        t0 = time.monotonic()
        s.stopping = True
        s.join(2.0)
        self.assertFalse(s.is_alive())
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_sin_salida_de_audio_lo_dice_y_reintenta(self):
        f = Falsos(limite=3)
        f.salida = None
        s = self.arrancar(f)
        self.assertTrue(esperar(lambda: s.error is not None))
        self.assertEqual(f.confs, [])
        f.salida = 10
        self.assertTrue(esperar(lambda: f.lecturas >= 3, tope=5.0))  # reintenta cada 1 s
        self.assertTrue(esperar(lambda: s.error is None))

    def test_sin_permiso_el_tap_no_ve_ni_el_tono_propio(self):
        # el tono no llega al tap: se rehace el tap una vez (por si se ha atascado), otra vez no llega: falta el permiso
        f = Falsos(fuente=lambda i: np.zeros((480, 2), np.float32), pausa=0.001,
                   procesos=[(500, 4321, "com.example.reunion", True)])
        f.permiso = False
        s = self.arrancar(f)
        self.assertTrue(esperar(lambda: s.sin_permiso))
        self.assertIs(s.permiso, False)
        self.assertGreaterEqual(len(f.confs), 2)
        self.assertEqual(s.tonos[:2], [("inicio", False), ("inicio", False)])
        self.assertTrue(any("se rehace el tap por si" in x for x in s.log_lineas))
        self.assertTrue(any(x.startswith("⚠") and "tono de prueba" in x for x in s.log_lineas), s.log_lineas)
        st = s.status()
        self.assertIs(st["sin_permiso"], True)
        self.assertIn("Solo audio del sistema", st["note"])
        self.assertIn("Privacidad y seguridad", st["note"])

    def test_el_tono_sale_de_este_proceso_y_no_se_oye(self):
        f = Falsos(limite=300, pausa=0.001)
        s = self.arrancar(f)
        self.assertTrue(esperar(lambda: f.tonos))
        sr, x = f.tonos[0]
        self.assertEqual(sr, 48000)
        self.assertEqual(len(x), int(mac_audio.TONO_S * 48000))
        self.assertAlmostEqual(float(np.abs(x).max()), 10 ** (mac_audio.TONO_DBFS / 20), delta=1e-5)
        self.assertLess(abs(float(x[0])), 1e-6)    # fundidos: sin chasquido al empezar ni al acabar
        self.assertLess(abs(float(x[-1])), 1e-5)
        self.assertTrue(esperar(lambda: s.permiso is True))

    def test_llamada_callada_con_la_salida_abierta_no_es_sin_permiso(self):
        # todos callados (ceros) con la app de la reunion con la salida abierta: el tono propio si llega, hay permiso.
        # Ni se rehace el tap ni se avisa. Y el detector de ceros, que sigue sospechando (cada 0,2 s aqui, para ir
        # rapido), no vuelve a probar con tono: el tono propio no cierra el episodio y este tap ya lo ha visto. Antes
        # salia un tono tras otro sin fin (21 en 10 s de audio)
        f = Falsos(fuente=lambda i: np.zeros((480, 2), np.float32), pausa=0.001,
                   procesos=[(500, 4321, "com.example.reunion", True)])
        s = self.arrancar(f)
        s.detector = mac_audio.DetectorCeros(0.2)
        self.assertTrue(esperar(lambda: f.lecturas >= 1000, tope=90), f.lecturas)  # 10 s de audio
        self.assertEqual(s.tonos, [("inicio", True)])
        self.assertEqual(len(f.tonos), 1)
        self.assertIs(s.permiso, True)
        self.assertFalse(s.sin_permiso)
        self.assertEqual(len(f.confs), 1)
        self.assertNotIn("sin_permiso", s.status())
        self.assertFalse(any(x.startswith("⚠") for x in s.log_lineas), s.log_lineas)

    def test_el_tono_propio_no_se_graba(self):
        # el tono de prueba llega al tap (con permiso), pero a la linea de tiempo solo van ceros
        picos = []
        push = mac_audio.FuenteSistema.push

        def mira(fuente, d, end=None):
            picos.append(float(np.abs(d).max()))
            return push(fuente, d, end)
        f = Falsos(fuente=lambda i: np.zeros((480, 2), np.float32), limite=200, pausa=0.001,
                   procesos=[(500, 4321, "com.example.reunion", True)])
        with mock.patch.object(mac_audio.FuenteSistema, "push", mira):
            s = self.arrancar(f)
            self.assertTrue(esperar(lambda: f.lecturas >= 200 and s.permiso is True), s.tonos)
        self.assertEqual(s.tonos, [("inicio", True)])
        self.assertEqual(max(picos), 0.0)

    def test_audio_de_verdad_por_encima_del_tono_si_se_graba(self):
        # mas fuerte que TONO_TECHO no es el tono: se graba y cierra el episodio aunque caiga en su ventana
        picos = []
        push = mac_audio.FuenteSistema.push

        def mira(fuente, d, end=None):
            picos.append(float(np.abs(d).max()))
            return push(fuente, d, end)
        f = Falsos(fuente=lambda i: np.full((480, 2), 0.01, np.float32), limite=200, pausa=0.001)
        with mock.patch.object(mac_audio.FuenteSistema, "push", mira):
            s = self.arrancar(f)
            self.assertTrue(esperar(lambda: f.lecturas >= 200 and s.permiso is True))
        self.assertGreater(max(picos), 0.0105)  # el audio con el tono sumado, tal cual
        self.assertGreater(min(picos), 0.0)     # ningun bloque borrado
        self.assertFalse(s.tono_ok_tap)

    def test_tap_nuevo_por_cambio_de_salida_se_prueba_una_vez(self):
        # con permiso visto, se cambia de salida y el tap nuevo da ceros con la reunion abierta y sin ver el tono
        # (atascado): una prueba «atasco», se rehace el tap una vez y no se avisa ni se vuelve a probar
        f = Falsos(fuente=lambda i: np.zeros((480, 2), np.float32), pausa=0.001,
                   procesos=[(500, 4321, "com.example.reunion", True)])

        def cambia(i):
            if i == 50:
                f.salida, f.permiso = 11, False
        f.al_leer = cambia
        s = self.arrancar(f, check_s=0.0)
        s.detector = mac_audio.DetectorCeros(0.2)
        self.assertTrue(esperar(lambda: ("atasco", False) in s.tonos, tope=60), s.tonos)
        n = f.lecturas
        self.assertTrue(esperar(lambda: f.lecturas >= n + 600, tope=90))
        self.assertEqual(s.tonos, [("inicio", True), ("atasco", False)])
        self.assertEqual(len(f.confs), 3)  # el primero, el del cambio de salida y el que se rehace por el atasco
        self.assertFalse(any(x.startswith("⚠") for x in s.log_lineas), s.log_lineas)

    def test_sin_permiso_rehace_el_tap_cada_vez_mas_espaciado_y_se_recupera(self):
        f = Falsos(fuente=lambda i: np.zeros((480, 2), np.float32), pausa=0.001)
        f.permiso = False
        s = self.arrancar(f)
        self.assertTrue(esperar(lambda: s.sin_permiso))
        n = len(f.confs)
        self.assertTrue(esperar(lambda: len(f.confs) >= n + 3))       # 0,1 s, 0,2 s, 0,4 s
        self.assertEqual(s.reintento_s, s.REINTENTO_MAX_S)
        self.assertTrue(any("se rehace el tap por si se ha concedido" in x for x in s.log_lineas))
        self.assertTrue(s.sin_permiso)
        f.permiso = True                                               # el usuario pulsa «Permitir»
        self.assertTrue(esperar(lambda: not s.sin_permiso))
        self.assertIs(s.permiso, True)
        self.assertNotIn("sin_permiso", s.status())
        self.assertTrue(any("vuelve a llegar audio" in x for x in s.log_lineas))

    def test_vuelve_el_audio_quita_el_aviso(self):
        visto = []
        f = Falsos(fuente=lambda i: np.zeros((480, 2), np.float32) if i < 1000 else np.full((480, 2), 0.01, np.float32),
                   limite=1300, pausa=0.001, procesos=[(500, 4321, "com.example.reunion", True)])
        f.permiso = False
        f.al_leer = lambda i: visto.append(s.sin_permiso) if i == 990 else None
        s = self.arrancar(f)
        s.REINTENTO_S = s.reintento_s = 30.0  # sin reintentos en medio: vuelve por el audio, no por rehacer el tap
        # 1.300 lecturas con pausa de 1 ms: en Windows time.sleep(0.001) duerme ~15 ms (unos 20 s en total)
        self.assertTrue(esperar(lambda: f.lecturas >= 1300, tope=90))
        self.assertTrue(esperar(lambda: s.permiso is True))
        self.assertEqual(visto, [True])
        self.assertFalse(s.sin_permiso)
        self.assertFalse(s.rehecho_por_ceros)  # el siguiente episodio vuelve a rehacer el tap primero
        self.assertTrue(any("vuelve a llegar audio" in x for x in s.log_lineas))

    def test_tap_atascado_se_rehace_y_no_avisa(self):
        # ceros con permiso (un tap atascado, visto en macOS 26): el tono no llega; al rehacer el tap vuelve el audio
        f = Falsos(pausa=0.001, procesos=[(500, 4321, "com.example.reunion", True)])
        f.fuente = lambda i: np.zeros((480, 2), np.float32) if len(f.confs) < 2 else np.full((480, 2), 0.01, np.float32)
        f.permiso = False
        s = self.arrancar(f)
        self.assertTrue(esperar(lambda: s.permiso is True))
        self.assertEqual(len(f.confs), 2)
        self.assertFalse(any(x.startswith("⚠") for x in s.log_lineas), s.log_lineas)

    def test_sin_tono_decide_por_los_ceros_con_alguien_sonando(self):
        # si la salida no se puede abrir para el tono, se decide como antes: 4 s de ceros con una salida abierta,
        # se rehace el tap y otros 4 s: falta el permiso
        f = Falsos(fuente=lambda i: np.zeros((480, 2), np.float32), limite=1500,
                   procesos=[(500, 4321, "com.example.reunion", True)])
        f.tono_error = True
        s = self.arrancar(f)
        self.assertTrue(esperar(lambda: f.lecturas >= 1500))
        self.assertTrue(esperar(lambda: s.sin_permiso))
        self.assertEqual(len(f.confs), 2)
        self.assertTrue(s.tono_roto)
        self.assertTrue(any("no se puede emitir el tono" in x for x in s.log_lineas))
        self.assertTrue(any(x.startswith("⚠") and "com.example.reunion" in x for x in s.log_lineas), s.log_lineas)

    def test_ceros_sin_nadie_sonando_y_sin_tono_no_avisa(self):
        f = Falsos(fuente=lambda i: np.zeros((480, 2), np.float32), limite=600,
                   procesos=[(500, 4321, "com.example.callado", False)])
        f.tono_error = True
        s = self.arrancar(f)
        self.assertTrue(esperar(lambda: f.lecturas >= 600))
        time.sleep(0.05)
        self.assertFalse(s.sin_permiso)
        self.assertNotIn("sin_permiso", s.status())

    def test_arranque_colgado_no_cuelga_la_fuente(self):
        # AudioOutputUnitStart no vuelve (la CI sin nadie que conteste el aviso): el estado lo dice, la parada se
        # atiende enseguida y, si algun dia vuelve, ese hilo cierra la lectura y destruye agregado y tap, en orden
        f = Falsos()
        f.bloquea_abrir = threading.Event()
        s = self.arrancar(f)
        self.assertTrue(esperar(lambda: s.diag == "no_arranca"))
        self.assertIn(mac_audio.NOTA_NO_ARRANCA, s.status()["note"])
        self.assertNotIn("sin_permiso", s.status())
        t0 = time.monotonic()
        s.stopping = True
        s.join(2.0)
        self.assertFalse(s.is_alive())
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertNotIn("destruye tap 70", f.log)  # el tap no se destruye con la lectura a medio arrancar
        f.bloquea_abrir.set()
        self.assertTrue(esperar(lambda: "destruye tap 70" in f.log))
        self.assertEqual(f.log, ["crea tap", "crea agregado", "abre 71", "cierra 71", "destruye agregado 71",
                                 "destruye tap 70"])

    def test_arranque_lento_sigue_leyendo_cuando_vuelve(self):
        # el usuario tarda en contestar al aviso: la lectura arranca tarde y se graba sin rehacer nada
        f = Falsos(limite=20)
        f.bloquea_abrir = threading.Event()
        s = self.arrancar(f)
        self.assertTrue(esperar(lambda: s.diag == "no_arranca"))
        f.bloquea_abrir.set()
        self.assertTrue(esperar(lambda: f.lecturas >= 20))
        self.assertTrue(esperar(lambda: s.permiso is True))
        self.assertEqual(s.diag, "datos")
        self.assertEqual(len(f.confs), 1)

    def test_cierre_colgado_no_cuelga_la_fuente(self):
        f = Falsos(limite=5)
        f.bloquea_cerrar = threading.Event()
        self.addCleanup(f.bloquea_cerrar.set)
        s = self.arrancar(f)
        self.assertTrue(esperar(lambda: f.lecturas >= 5))
        t0 = time.monotonic()
        s.stopping = True
        s.join(2.0)
        self.assertFalse(s.is_alive())
        self.assertLess(time.monotonic() - t0, s.CIERRE_S + 0.5)
        self.assertTrue(any("no vuelve" in x for x in s.log_lineas), s.log_lineas)

    def test_agregado_solo_con_el_tap(self):
        f = Falsos(limite=5)
        s = self.arrancar(f, modo="solo_tap")
        self.assertTrue(esperar(lambda: f.lecturas >= 5))
        conf = f.confs[0]
        self.assertNotIn("subdevices", conf)
        self.assertNotIn("master", conf)
        self.assertEqual(conf["taps"], [{"uid": "TAP-1"}])
        self.assertEqual(s.modo, "solo_tap")

    def test_agregado_solo_con_el_tap_que_no_se_crea_vuelve_al_de_la_salida(self):
        f = Falsos(limite=5)
        f.err_agg_solo = -50
        s = self.arrancar(f, modo="solo_tap")
        self.assertTrue(esperar(lambda: f.lecturas >= 5))
        self.assertEqual(s.modo, "con_salida")
        self.assertNotIn("subdevices", f.confs[0])
        self.assertEqual(f.confs[1]["master"], "UID-ALTAVOCES")
        self.assertIn("destruye tap 70", f.log)  # el tap del intento fallido no se queda vivo

    def test_agregado_solo_con_el_tap_sin_datos_vuelve_al_de_la_salida(self):
        f = Falsos()
        f.atascado = True
        s = self.arrancar(f, modo="solo_tap")
        s.SIN_DATOS_S = s.sin_datos_s = 0.1
        self.assertTrue(esperar(lambda: len(f.confs) >= 2))
        self.assertEqual(s.modo, "con_salida")
        self.assertEqual(f.confs[1]["master"], "UID-ALTAVOCES")
        self.assertTrue(esperar(lambda: s.diag == "sin_datos"))
        self.assertIn(mac_audio.NOTA_SIN_DATOS, s.status()["note"])

    def test_con_cascos_con_micro_lee_los_canales_del_tap(self):
        # el agregado lleva delante las entradas de la salida (el micro de unos AirPods): no son lo que suena
        f = Falsos(limite=5)
        f.entradas_delante = [1]
        s = self.arrancar(f)
        self.assertTrue(esperar(lambda: f.lecturas >= 5))
        self.assertEqual(f.canales_pedidos, [[1, 2]])
        self.assertEqual(s.canales, [1, 2])


class EstadoMicroTests(unittest.TestCase):
    def objc(self, estado=None, falla=False):
        llamadas = []

        class AVCaptureDevice:
            @staticmethod
            def authorizationStatusForMediaType_(t):
                llamadas.append(t)
                if falla:
                    raise RuntimeError("sin AVFoundation")
                return estado
        m = types.ModuleType("objc")
        m.loadBundle = lambda nombre, g, bundle_path: llamadas.append((nombre, bundle_path))
        m.lookUpClass = lambda n: AVCaptureDevice if n == "AVCaptureDevice" else None
        return m, llamadas

    def test_estados(self):
        for st, nombre in ((0, "sin_decidir"), (1, "restringido"), (2, "denegado"), (3, "autorizado"), (9, None)):
            m, llamadas = self.objc(st)
            with mock.patch.object(sys, "platform", "darwin"), mock.patch.dict(sys.modules, {"objc": m}):
                self.assertEqual(mac_audio.estado_micro(), nombre)
            self.assertEqual(llamadas, [("AVFoundation", "/System/Library/Frameworks/AVFoundation.framework"), "soun"])

    def test_si_falla_o_fuera_de_mac_none(self):
        m, _ = self.objc(falla=True)
        with mock.patch.object(sys, "platform", "darwin"), mock.patch.dict(sys.modules, {"objc": m}):
            self.assertIsNone(mac_audio.estado_micro())
        with mock.patch.object(sys, "platform", "linux"):
            self.assertIsNone(mac_audio.estado_micro())


class CanalesTests(unittest.TestCase):
    def canales(self, delante):
        f = Falsos()
        f.entradas_delante = delante
        with mock.patch.dict(sys.modules, f.modulos()):
            return mac_audio.canales_entrada(71), mac_audio.canales_del_tap(71)

    def test_altavoces_sin_entradas(self):
        self.assertEqual(self.canales([]), ([2], 2))

    def test_salida_con_entradas_delante(self):
        self.assertEqual(self.canales([1]), ([1, 2], [1, 2]))        # cascos con micro
        self.assertEqual(self.canales([2]), ([2, 2], [2, 3]))        # loopback de 2 canales (BlackHole)
        self.assertEqual(self.canales([1, 1]), ([1, 1, 2], [2, 3]))

    def test_sin_canales_es_un_error(self):
        f = Falsos()
        f.coreaudio._CoreAudio = types.SimpleNamespace(get_property=lambda *a, **k: [], CFString_to_str=lambda x: x[0])
        with mock.patch.dict(sys.modules, f.modulos()), self.assertRaises(OSError):
            mac_audio.canales_del_tap(71)


class AbrirAjustesTests(unittest.TestCase):
    def test_abre_privacidad_audio_del_sistema(self):
        with mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
            self.assertTrue(mac_audio.abrir_ajustes_audio())
        url = "x-apple.systempreferences:com.apple.preference.security?Privacy_AudioCapture"
        self.assertEqual(run.call_args[0][0], ["/usr/bin/open", url])

    def test_si_open_falla_da_falso(self):
        with mock.patch.object(subprocess, "run", side_effect=OSError("no existe")):
            self.assertFalse(mac_audio.abrir_ajustes_audio())


class MainEnMacTests(unittest.TestCase):
    """recorder.main en darwin con dobles: el audio del sistema sale de FuenteSistema, y con un macOS sin taps se graba
    solo el micro con el motivo en el estado de «sys»."""

    def correr(self, main, f, version, argv=("--monitor", "--mic", "default", "--sys", "default")):
        r, w = os.pipe()
        stdin, out, err = os.fdopen(r, "r"), io.StringIO(), io.StringIO()
        para = threading.Timer(0.8, lambda: (os.write(w, b"stop\n"), os.close(w)))
        a, b = mac(version)
        with a, b, mock.patch.dict(sys.modules, f.modulos()), warnings.catch_warnings(), \
                mock.patch.object(sys, "argv", ["recorder.py", *argv]), mock.patch.object(sys, "stdin", stdin), \
                mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", err):
            antes = set(threading.enumerate())
            para.start()
            hecho = threading.Event()
            fallo = []

            def corre():
                try:
                    main()
                except BaseException as e:  # noqa: BLE001 (se comprueba abajo)
                    fallo.append(e)
                finally:
                    hecho.set()
            threading.Thread(target=corre, daemon=True).start()
            self.assertTrue(hecho.wait(TOPE), "recorder.main no ha terminado")
            for t in set(threading.enumerate()) - antes:  # las fuentes paran solas tras main: se esperan con tope
                if hasattr(t, "take_window"):
                    t.join(TOPE)
                    self.assertFalse(t.is_alive(), t)
        para.cancel()
        stdin.close()
        self.assertEqual(fallo, [])
        return [json.loads(x) for x in out.getvalue().splitlines() if x.strip()], err.getvalue()

    def test_macos_sin_taps_graba_solo_el_micro_y_dice_por_que(self):
        f = Falsos()
        msgs, _ = self.correr(recorder.main, f, "14.3")
        estados = [m for m in msgs if "t" in m and "mic" in m]
        self.assertTrue(estados, msgs)
        self.assertFalse([m for m in msgs if "fatal" in m], msgs)
        for m in estados:
            self.assertEqual(m["sys"]["error"], mac_audio.MOTIVO_VERSION)
            self.assertIsNone(m["sys"]["name"])
        self.assertEqual(estados[-1]["mic"]["name"], "Micro")
        self.assertIsNone(estados[-1]["mic"]["error"])
        self.assertIsNone(estados[-1]["eco"])        # sin fuente del sistema no se mide el eco
        self.assertNotIn("crea tap", f.log)          # no se ha creado nada en Core Audio
        self.assertEqual(msgs[-1].get("done"), True)

    def test_macos_con_taps_usa_fuente_sistema(self):
        f = Falsos(pausa=0.01)
        creadas = []
        orig = mac_audio.FuenteSistema

        class Espia(orig):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                creadas.append(self)
        with mock.patch.object(mac_audio, "FuenteSistema", Espia):
            msgs, _ = self.correr(recorder.main, f, "15.1", argv=("--monitor", "--mic", "default", "--sys", "all"))
        self.assertEqual(len(creadas), 1)                # «all» en Mac tambien es el tap global
        estados = [m for m in msgs if "t" in m and "sys" in m]
        self.assertEqual(estados[-1]["sys"]["name"], "Altavoces")
        self.assertIsNone(estados[-1]["sys"]["error"])
        # al parar se destruyen agregado y tap (en el registro tambien estan las lecturas del micro)
        caud = [x for x in f.log if "micro" not in x]
        self.assertEqual(caud, ["crea tap", "crea agregado", "abre 71", "cierra 71", "destruye agregado 71",
                                "destruye tap 70"])

    def test_soundcard_sin_core_audio_sigue_el_camino_de_siempre(self):
        # un soundcard sin backend de Core Audio (el falso de los tests de la grabadora, que si hace «loopback») no
        # pasa por los taps aunque se corra en un Mac
        f = Falsos()
        del f.soundcard.coreaudio
        creadas = []
        with mock.patch.object(mac_audio, "FuenteSistema", side_effect=lambda *a, **k: creadas.append(1)):
            msgs, _ = self.correr(recorder.main, f, "15.1")
        self.assertEqual(creadas, [])
        self.assertNotIn("crea tap", f.log)
        estados = [m for m in msgs if "t" in m and "sys" in m]
        self.assertTrue(estados, msgs)
        self.assertNotEqual(estados[-1]["sys"]["error"], mac_audio.MOTIVO_VERSION)

    def test_como_script_mac_audio_hereda_del_mismo_recorder(self):
        # «python recorder.py …» corre como __main__: si mac_audio importase otra copia de recorder, su EPOCH seria
        # otro y el audio del sistema quedaria desplazado respecto al micro en la linea de tiempo
        f = Falsos(pausa=0.01)
        ruta = os.path.join(APP, "recorder.py")
        visto = {}
        with mock.patch.dict(sys.modules):
            sys.modules.pop("recorder", None)
            sys.modules.pop("mac_audio", None)
            spec = importlib.util.spec_from_file_location("__main__", ruta)
            m = importlib.util.module_from_spec(spec)

            def como_script():
                sys.modules["__main__"] = m
                spec.loader.exec_module(m)  # ejecuta el modulo, y con __name__ == "__main__", main()
                visto["mac_audio"] = sys.modules["mac_audio"]
                visto["recorder"] = sys.modules["recorder"]
            msgs, _ = self.correr(como_script, f, "14.4")
        self.assertIs(visto["recorder"], m)
        self.assertIs(visto["mac_audio"].recorder, m)
        self.assertTrue(issubclass(visto["mac_audio"].FuenteSistema, m.Source))
        estados = [m2 for m2 in msgs if "t" in m2 and "sys" in m2]
        self.assertEqual(estados[-1]["sys"]["name"], "Altavoces")


if __name__ == "__main__":
    unittest.main()
