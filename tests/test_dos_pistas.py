# -*- coding: utf-8 -*-
"""Grabación en dos pistas (pistas.py): el micro a la izquierda y lo que suena a
la derecha, con la marca en la cabecera. Lo que se comprueba:

- el formato: la cabecera la leen el directo, la duración, `wave` y el reproductor (la misma marca); los WAV de antes
  no la llevan;
- el directo no cambia: la suma de las dos pistas es la mezcla de antes (también con el limitador) y un directo de
  verdad (live.run con reloj falso) manda a la nube los mismos trozos con el mismo audio;
- la grabadora real (tarjeta falsa) con --pistas: canales, cabecera cerrada en su sitio y la línea de «Tú» alineada;
- RecorderProcess guarda esa línea y la da como la de «Tú» (desfase 0);
- el motor lee la suma o un canal (PyAV), y voices sin PyAV;
- «Quién habla» en dos pistas (con una diarización de mentira): los demás aparte, «Tú» del micro, el eco y la voz que
  vuelve quitados, la reunión presencial por la suma, y la huella de cada uno de su canal;
- exportar la mezcla y el reproductor (pistas-worklet.js en node) hacen lo mismo.
"""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import wave
from unittest import mock

import numpy as np

from support import APP, REPO, live, wav_bytes  # noqa: F401  (support prepara sys.path)
import common  # noqa: E402
import engines  # noqa: E402
import pistas  # noqa: E402
import recorder  # noqa: E402
import recording  # noqa: E402
import voices  # noqa: E402

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_soundcard")
try:
    import av  # noqa: F401
    HAY_AV = True
except ImportError:
    HAY_AV = False


def dual_wav(path, left, right, rate=48000, open_header=False):
    """Un WAV de dos pistas como el de la grabadora (left/right: float en [-1, 1])."""
    pcm = (np.clip(np.stack([left, right], axis=1), -1, 1) * 32767).astype("<i2").tobytes()
    head = bytearray(pistas.cabecera(rate))
    if not open_header:
        struct.pack_into("<I", head, 4, len(head) - 8 + len(pcm))
        struct.pack_into("<I", head, len(head) - 4, len(pcm))
    with open(path, "wb") as f:
        f.write(bytes(head) + pcm)
    return path


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tenca-pistas-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def p(self, name):
        return os.path.join(self.tmp, name)


# ----------------------------------------------------------------------------- formato

class FormatoTests(Tmp):
    def test_la_cabecera_la_leen_todos(self):
        x = np.sin(np.arange(48000) / 10).astype(np.float32) * 0.3
        path = dual_wav(self.p("r.wav"), x, -x)
        info = live.wav_info(path)
        self.assertTrue(info["pistas"])
        self.assertEqual((info["channels"], info["rate"], info["bits"]), (2, 48000, 16))
        self.assertEqual(info["data_off"], len(pistas.cabecera()))
        self.assertEqual(info["data_size"], 48000 * 4)
        self.assertAlmostEqual(common.wav_duration(path, os.path.getsize(path)), 1.0, places=3)
        with wave.open(path, "rb") as w:  # cualquier programa: un WAV normal
            self.assertEqual((w.getnchannels(), w.getframerate(), w.getnframes()), (2, 48000, 48000))
        self.assertTrue(pistas.es_doble(path))
        self.assertEqual(len(pistas.cabecera()) % 2, 0)

    def test_abierta_mientras_graba(self):
        path = dual_wav(self.p("r.wav"), np.zeros(4800), np.zeros(4800), open_header=True)
        info = live.wav_info(path)
        self.assertTrue(info["pistas"])
        self.assertIsNone(info["data_size"])
        self.assertTrue(pistas.es_doble(path))
        recording.close_wav(path)  # la grabadora murio sin cerrarla: se cierra en su sitio, no en el byte 40
        info = live.wav_info(path)
        self.assertEqual(info["data_size"], 4800 * 4)
        with open(path, "rb") as f:
            self.assertEqual(struct.unpack("<I", f.read(8)[4:])[0], os.path.getsize(path) - 8)
        self.assertTrue(pistas.es_doble(path))

    def test_los_de_antes_y_otros_no(self):
        cases = {
            "antes.wav": wav_bytes(1.0),  # la grabadora de antes: estereo sin marca
            "mono.wav": pistas.cabecera().replace(struct.pack("<HH", 1, 2), struct.pack("<HH", 1, 1), 1),
            "marca_en_el_audio.wav": wav_bytes(0.1, data=pistas.MARCA * 10),
            "corta.wav": pistas.cabecera()[:30],
        }
        for name, data in cases.items():
            with open(self.p(name), "wb") as f:
                f.write(data)
            self.assertFalse(pistas.es_doble(self.p(name)), name)
            self.assertFalse((live.wav_info(self.p(name)) or {}).get("pistas"), name)
        self.assertFalse(pistas.es_doble(self.p("no-existe.wav")))
        with open(self.p("r.flac"), "wb") as f:
            f.write(pistas.cabecera())
        self.assertFalse(pistas.es_doble(self.p("r.flac")))  # solo WAV

    def test_la_grabadora_de_antes_sigue_igual(self):
        self.assertEqual(len(recorder.wav_header()), 44)


# ----------------------------------------------------------------------------- el directo no cambia

def bloques(seed, n_blocks=200, loud=False):
    """Partes de la grabadora al azar: voz del micro, reunion y eco, a veces muy fuerte (el limitador actua)."""
    rng = np.random.default_rng(seed)
    out = []
    for i in range(n_blocks):
        n = int(rng.integers(400, 3000))
        t = np.arange(n) / 48000 + i
        mic = (np.sin(2 * np.pi * 180 * t) * (0.02 + 0.03 * (i % 7 < 3))).astype(np.float32)
        sysm = (np.sin(2 * np.pi * 120 * t) * (0.2 if i % 5 < 3 else 0.0)).astype(np.float32)
        if loud and i % 11 == 0:
            mic *= 40
        elif loud and i % 13 == 0:  # los dos a la vez por encima del fondo de escala, no (ver test_limite)
            sysm *= 6
        mic = mic + 0.05 * np.roll(sysm, 30)
        out.append({"mic": np.repeat(mic[:, None], 2, axis=1),
                    "sys": np.stack([sysm, sysm * 0.9], axis=1).astype(np.float32)})
    return out


class LaSumaEsLaMezclaTests(unittest.TestCase):
    def comparar(self, seed, loud=False, mute_every=None):
        mk = lambda: {"mic": recorder.MicLeveler(*recorder.GAIN_RANGE["mic"]),  # noqa: E731
                      "sys": recorder.Leveler(*recorder.GAIN_RANGE["sys"])}
        old, new = mk(), mk()
        peor = 0.0
        for i, parts in enumerate(bloques(seed, loud=loud)):
            muted = bool(mute_every and i % mute_every == 0)
            a = recorder.mezclar({k: v.copy() for k, v in parts.items()}, old, muted)
            b, mine = recorder.mezclar_pistas({k: v.copy() for k, v in parts.items()}, new, muted)
            # el archivo guarda int16: se compara lo que leera el directo de cada uno
            qa = (a * 32767).astype("<i2").astype(np.float32) / 32768.0
            qb = (b * 32767).astype("<i2").astype(np.float32) / 32768.0
            viejo = qa.mean(axis=1)
            nuevo = pistas.a_mono(qb)
            peor = max(peor, float(np.abs(viejo - nuevo).max()))
            self.assertEqual(mine, False if muted else new["mic"].mine)
        return peor

    def test_igual_que_antes(self):
        self.assertLess(self.comparar(1), 2e-4)

    def test_igual_con_el_limitador_actuando(self):
        # un grito con +18 dB o un aviso muy fuerte: antes, el limitador sobre la suma; ahora se deshace el de cada
        # canal antes de sumar (sin eso, hasta 0,048 de diferencia)
        self.assertLess(self.comparar(2, loud=True), 2e-3)

    def test_igual_con_el_micro_silenciado(self):
        self.assertLess(self.comparar(3, mute_every=4), 2e-4)

    def test_limite(self):
        """Lo que no se puede: los dos canales por encima del fondo de escala a la vez y con signo contrario (un grito
        con +18 dB mientras suena algo saturado). Cada uno se guardó ya en 1 y la suma de antes no se recupera; son
        milisegundos y solo en lo que lee el directo."""
        q = np.array([[0.99997, -0.99997]], np.float32)
        self.assertLess(abs(float(pistas.a_mono(q)[0])), 0.01)

    def test_canales(self):
        lev = {"mic": recorder.MicLeveler(*recorder.GAIN_RANGE["mic"]),
               "sys": recorder.Leveler(*recorder.GAIN_RANGE["sys"])}
        n = 4800
        parts = {"mic": np.zeros((n, 2), np.float32), "sys": np.full((n, 2), 0.1, np.float32)}
        parts["sys"][:, 1] = 0.3
        b, _ = recorder.mezclar_pistas(parts, lev)
        self.assertEqual(float(np.abs(b[:, 0]).max()), 0.0)  # el micro callado: la izquierda, en silencio
        self.assertGreater(float(np.abs(b[:, 1]).max()), 0.0)  # lo que suena, en mono a la derecha
        sin_micro = recorder.mezclar_pistas({"sys": parts["sys"]}, {"sys": recorder.Leveler(-9, 9)})[0]
        self.assertEqual(float(np.abs(sin_micro[:, 0]).max()), 0.0)

    def test_la_suma_que_pasa_del_limitador(self):
        # dos canales a 0,7 (ninguno limitado) suman 1,4: se limita, como la mezcla de antes, y en int16 no da la vuelta
        x = np.full((100, 2), 0.7, np.float32)
        x[50:] *= -1
        ref = pistas.soft_limit(np.full(100, 1.4, np.float32))[0]
        np.testing.assert_allclose(pistas.a_mono(x)[:50], ref, atol=1e-6)
        np.testing.assert_allclose(pistas.a_mono(x)[50:], -ref, atol=1e-6)
        xi = (x * 32767).astype(np.int16)
        yi = pistas.a_mono_i16(xi)
        self.assertTrue(np.all(yi[:50] > 30000) and np.all(yi[50:] < -30000), yi[[0, 99]])
        # y una suma justo por debajo, en el atajo, exacta
        x2 = np.full((10, 2), 0.39, np.float32)
        np.testing.assert_allclose(pistas.a_mono(x2), 0.78, atol=1e-6)
        self.assertTrue(np.all(pistas.a_mono_i16((x2 * 32767).astype(np.int16)) == 2 * int(0.39 * 32767)))

    def test_soft_unlimit_deshace_el_limitador(self):
        x = np.linspace(-1.6, 1.6, 2001).astype(np.float32)
        y = pistas.soft_limit(x.copy())
        np.testing.assert_allclose(pistas.soft_unlimit(y), x, atol=2e-4)


class TuTests(unittest.TestCase):
    def test_pasos_alineados(self):
        tu = recorder.PasosTu()
        paso = tu.paso
        # 0,25 s de voz, 0,25 s callado, 0,1 s de voz (< 30 %) y el resto callado, en bloques de tamaño raro
        pat = [(paso, True), (paso, False), (int(0.1 * paso * 4), True), (paso - int(0.1 * paso * 4), False)]
        for n, mine in pat:
            done = 0
            while done < n:
                k = min(777, n - done)
                tu.add(k, mine)
                done += k
        i, s = tu.take()
        self.assertEqual((i, s), (0, "1010"[:2] + "1"[:0] + ("1" if 0.4 >= tu.UMBRAL else "0") + "0"[:0]))
        tu.add(paso // 2, True)
        self.assertEqual(tu.take(), (3, ""))  # medio paso: aún no
        tu.cerrar()
        self.assertEqual(tu.take(), (3, "1"))  # al parar, el que quedaba a medias
        tu.add(paso, False)
        self.assertEqual(tu.take(), (4, "0"))

    def test_umbral(self):
        tu = recorder.PasosTu()
        tu.add(int(tu.paso * 0.2), True)
        tu.add(tu.paso - int(tu.paso * 0.2), False)
        tu.add(int(tu.paso * 0.35), True)
        tu.add(tu.paso - int(tu.paso * 0.35), False)
        self.assertEqual(tu.take()[1], "01")

    def test_tramos_de_bits(self):
        self.assertEqual(pistas.tramos_de_bits(""), [])
        self.assertEqual(pistas.tramos_de_bits("0000"), [])
        # un paso suelto (0,25 s) no llega a min_s 0,3; dos seguidos sí; un hueco de 0,5 s se une
        self.assertEqual(pistas.tramos_de_bits("0100"), [])
        self.assertEqual(pistas.tramos_de_bits("0110"), [(0.15, 0.85)])
        self.assertEqual(pistas.tramos_de_bits("11001100000011"), [(0.0, 1.6), (2.9, 3.6)])


class RecorderProcessTests(unittest.TestCase):
    def rp(self):
        r = recording.RecorderProcess.__new__(recording.RecorderProcess)
        r.path, r.levels, r.tu = "x.wav", [], bytearray()
        return r

    def test_la_linea_de_la_grabadora(self):
        r = self.rp()
        r.note_levels({"t": 0.5, "mic": {"db": -20}, "sys": {"db": -60}, "tu": "01", "tu_i": 0})
        r.note_levels({"t": 0.75, "mic": {"db": -20}, "sys": {"db": -60}, "tu": "1", "tu_i": 2})
        r.note_levels({"t": 1.5, "mic": {"db": -20}, "sys": {"db": -60}, "tu": "11", "tu_i": 5})  # se perdio una
        tl = r.timeline()
        self.assertEqual(tl, {"paso": 0.25, "activo": "0110011", "desfase": 0.0, "fuente": "grabadora"})
        self.assertTrue(voices.micro_de_grabadora(tl))
        self.assertEqual(len(r.levels), 3)  # los niveles siguen (los usa «Probar el micro»)

    def test_lo_raro_no_se_apunta(self):
        r = self.rp()
        for st in ({"t": 1, "tu": "12", "tu_i": 0}, {"t": 1, "tu": "1", "tu_i": -1}, {"t": 1, "tu": "1", "tu_i": "0"},
                   {"t": 1, "tu": 1, "tu_i": 0}, {"t": 1, "tu": "1", "tu_i": 10 ** 8}):
            r.note_levels(st)
        self.assertEqual(bytes(r.tu), b"")

    def test_grabadora_de_antes_niveles(self):
        r = self.rp()
        for k in range(8):
            r.note_levels({"t": k * 0.25, "mic": {"db": -20 if k < 4 else -70}, "sys": {"db": -60}})
        tl = r.timeline()
        self.assertNotIn("fuente", tl)
        self.assertFalse(voices.micro_de_grabadora(tl))
        self.assertEqual(tl["activo"], "11110000")

    def test_pide_dos_pistas_al_grabar_y_no_al_medir(self):
        seen = []

        class P:
            stdout = iter(())

            def __init__(self, args, **k):
                seen.append(args)

            def poll(self):
                return 0
        with tempfile.TemporaryDirectory() as d, mock.patch.object(recording.subprocess, "Popen", P):
            recording.RecorderProcess(os.path.join(d, "r.wav"), "default", "all", APP, d)
            recording.RecorderProcess(None, "default", "all", APP, d)
        self.assertIn("--pistas", seen[0])
        self.assertNotIn("--pistas", seen[1])
        self.assertIn("--monitor", seen[1])


# ----------------------------------------------------------------------------- la grabadora de verdad

class GrabadoraRealTests(unittest.TestCase):
    """recorder.py --pistas con la tarjeta falsa: la reunión (MEET) suena 3 s de cada 5 y el usuario (MINE) habla de
    3,2 a 4,8 s de cada 5; el micro lleva su voz y el eco de la reunión (0,1 a 30 ms)."""

    AUDIO_MIN = 14  # s de audio en el fichero antes de pedir «stop» (las pruebas piden más de 12)

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="tenca-pistas-rec-")
        cls.wav = os.path.join(cls.tmp, "r.wav")
        env = dict(os.environ, PYTHONPATH=FAKE, PYTHONIOENCODING="utf-8")
        p = subprocess.Popen([sys.executable, "-u", os.path.join(APP, "recorder.py"), cls.wav, "--mic", "default",
                              "--sys", "all", "--pistas"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, env=env, cwd=APP)
        out, err = [], []
        readers = [threading.Thread(target=lambda f=f, b=b: b.extend(f), daemon=True)
                   for f, b in ((p.stdout, out), (p.stderr, err))]
        for t in readers:
            t.start()
        # graba hasta que el fichero lleva AUDIO_MIN s, no 16 s de reloj desde el Popen: en un runner lento el arranque
        # de recorder.py se comía más de 4 s y salían 11,8 s (macos-26-intel, run 47845143947)
        fin, cls.cab_grabando, eco = time.time() + 60, b"", False
        while time.time() < fin:
            time.sleep(0.25)
            try:
                with open(cls.wav, "rb") as f:
                    cab = f.read(4096)
                size = os.path.getsize(cls.wav)
            except OSError:
                continue
            if not eco:  # mientras graba: en cuanto la puerta ve el eco, la cabecera lo dice
                cls.cab_grabando, eco = cab, bool(pistas.eco_de(cab))
            info = live.wav_info(cls.wav)
            if eco and info and size - info["data_off"] >= cls.AUDIO_MIN * info["byte_rate"]:
                break
        p.stdin.write(b"stop\n")
        p.stdin.flush()
        p.wait(timeout=60)
        for t in readers:
            t.join(timeout=10)
        cls.rc = p.returncode
        cls.log = b"".join(err).decode("utf-8", "replace")
        cls.lines = [json.loads(line) for line in b"".join(out).decode("utf-8", "replace").splitlines() if line.strip()]
        r = recording.RecorderProcess.__new__(recording.RecorderProcess)
        r.path, r.levels, r.tu = cls.wav, [], bytearray()
        for st in cls.lines:
            r.note_levels(st)
        cls.tl = r.timeline()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_archivo(self):
        self.assertEqual(self.rc, 0, self.log)
        info = live.wav_info(self.wav)
        self.assertTrue(info["pistas"])
        self.assertEqual(info["data_size"], os.path.getsize(self.wav) - info["data_off"])  # cerrada en su sitio
        self.assertEqual(info["data_size"] % 4, 0)
        self.assertGreater(info["data_size"] / info["byte_rate"], 12)

    def canales(self):
        info = live.wav_info(self.wav)
        with open(self.wav, "rb") as f:
            f.seek(info["data_off"])
            x = np.frombuffer(f.read(info["data_size"]), "<i2").reshape(-1, 2).astype(np.float32) / 32768
        return x

    def rms(self, x, t, a, b):
        sel = np.zeros(len(x), bool)
        for k in range(int(t / 5) + 1):
            sel[int((5 * k + a) * 48000):int((5 * k + b) * 48000)] = True
        sel[:int(6 * 48000)] = False  # los primeros segundos: la puerta de eco aun no lo sabe
        sel[len(x) - 48000:] = False
        return float(np.sqrt(np.mean(x[sel[:len(x)]] ** 2)))

    def pasos(self):
        """Energía por paso de 0,25 s de cada canal, desde los 6 s (la puerta de eco ya convencida) y la línea."""
        x = self.canales()
        n = 12000
        k = len(x) // n
        e = np.sqrt(np.mean(x[:k * n].reshape(k, n, 2) ** 2, axis=1))
        bits = np.array([c == "1" for c in self.tl["activo"][:k]])
        tarde = np.arange(k) >= 24
        return e[:, 0], e[:, 1], bits[:k], tarde[:len(bits)]

    def test_cada_uno_en_su_canal(self):
        x = self.canales()
        izq, der = x[:, 0], x[:, 1]
        self.assertGreater(float(np.abs(izq).max()), 0.05)
        self.assertGreater(float(np.abs(der).max()), 0.05)
        self.assertFalse(np.allclose(izq, der))  # ya no es la misma mezcla en los dos
        self.assertGreater(len(x) / 48000, 12)
        # la reunión suena por la derecha; por la izquierda, cuando él calla, solo su eco, muy por debajo
        el, er, bits, tarde = self.pasos()
        solo_ellos = tarde & (er > 0.02) & ~bits
        self.assertGreaterEqual(solo_ellos.sum(), 4)
        self.assertLess(np.median(el[solo_ellos] / er[solo_ellos]), 0.35)

    def test_la_linea_de_tu(self):
        self.assertEqual(self.rc, 0, self.log)
        self.assertEqual(self.tl["fuente"], "grabadora")
        bits = self.tl["activo"]
        st = [s for s in self.lines if "tu" in s]
        self.assertTrue(st)
        # indices seguidos: cada estado continua donde acabo el anterior
        pos = 0
        for s in st:
            self.assertEqual(s["tu_i"], pos)
            pos += len(s["tu"])
        info = live.wav_info(self.wav)
        # el último paso, aunque quede a medias (PasosTu.cerrar al parar)
        self.assertEqual(len(bits), int(np.ceil(info["data_size"] / info["byte_rate"] / 0.25 - 1e-9)))
        # sin depender del reloj: los pasos con su voz (la izquierda fuerte y por encima de la derecha) son «1» y los
        # de solo eco (la derecha fuerte, la izquierda muy por debajo) no (en la CI caben ~15 s en 16 de reloj)
        el, er, b, tarde = self.pasos()
        suya = tarde & (el > 0.05) & (el > er)
        eco = tarde & (er > 0.02) & (el < er / 4)
        self.assertGreaterEqual(suya.sum(), 4, bits)
        self.assertGreaterEqual(b[suya].mean(), 0.7, bits)
        if eco.sum() >= 4:
            self.assertLessEqual(b[eco].mean(), 0.15, bits)

    def test_vio_el_eco(self):
        # la tarjeta falsa lleva el eco de la reunión en el micro: la cabecera lo dice ya mientras graba (si no, una
        # grabación en curso o cortada se quedaba en «?») y al cerrar (eco=1)
        self.assertIs(pistas.eco_de(self.cab_grabando), True)
        with open(self.wav, "rb") as f:
            self.assertIs(pistas.eco_de(f.read(4096)), True)


FALLA_ESCRITURA = r"""
import errno, os, sys, time
sys.path.insert(0, os.environ["FAKE_APP"])
import recorder
T0, A, B = time.monotonic(), float(os.environ["FALLA_DESDE"]), float(os.environ["FALLA_HASTA"])
_open = open
class Falla:
    def __init__(self, f):
        self.f = f
    def write(self, b):
        if A <= time.monotonic() - T0 < B:
            raise PermissionError(errno.EACCES, "otro programa tiene bloqueada una parte del archivo")
        return self.f.write(b)
    def __enter__(self):
        return self
    def __exit__(self, *a):
        self.f.close()
    def __getattr__(self, k):
        return getattr(self.f, k)
def abrir(path, mode="r", *a, **k):
    f = _open(path, mode, *a, **k)
    return Falla(f) if ("w" in mode or "+" in mode) and str(path).endswith(".wav") else f
recorder.open = abrir
sys.argv = [os.path.join(os.environ["FAKE_APP"], "recorder.py")] + sys.argv[1:]
recorder.main()
"""


class EcoConEscriturasQueFallanTests(unittest.TestCase):
    """La grabadora escribe eco=1 en la cabecera en cuanto ve el eco. Si ese write fallaba (un bloqueo
    de rango de otro programa, un disco de red que se va unos segundos: no «disco lleno»), la posición del archivo se
    quedaba en la cabecera y todo el audio siguiente se escribía encima: la grabación, ilegible y sin aviso. Aquí
    fallan TODOS los writes del WAV (también el del byte de eco) de 2 a 10 s, que es cuando la puerta ve el eco."""

    def test_la_grabacion_sigue_entera(self):
        tmp = tempfile.mkdtemp(prefix="tenca-pistas-falla-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        script, wav = os.path.join(tmp, "falla.py"), os.path.join(tmp, "r.wav")
        with open(script, "w", encoding="utf-8") as f:
            f.write(FALLA_ESCRITURA)
        env = dict(os.environ, PYTHONPATH=FAKE, PYTHONIOENCODING="utf-8", FAKE_APP=APP, FALLA_DESDE="2",
                   FALLA_HASTA="10")
        p = subprocess.Popen([sys.executable, "-u", script, wav, "--mic", "default", "--sys", "all", "--pistas"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=APP)
        out, err = [], []
        for f, b in ((p.stdout, out), (p.stderr, err)):
            threading.Thread(target=lambda f=f, b=b: b.extend(f), daemon=True).start()
        time.sleep(15)
        p.stdin.write(b"stop\n")
        p.stdin.flush()
        p.wait(timeout=60)
        log = b"".join(err).decode("utf-8", "replace")
        self.assertEqual(p.returncode, 0, log)
        self.assertIn("no se puede escribir la grabacion", log)  # el fallo pasó de verdad
        info = live.wav_info(wav)
        self.assertIsNotNone(info, log)  # la cabecera sigue en su sitio, con su trozo «data»
        self.assertTrue(info["pistas"])
        self.assertEqual(info["data_off"], len(pistas.cabecera()))
        self.assertEqual(info["data_size"], os.path.getsize(wav) - info["data_off"])
        t = [json.loads(line) for line in b"".join(out).decode("utf-8", "replace").splitlines() if line.strip()]
        self.assertAlmostEqual(info["data_size"] / info["byte_rate"], t[-1]["t"], delta=0.05)  # todo lo grabado
        self.assertGreater(info["data_size"] / info["byte_rate"], 11)
        with open(wav, "rb") as f:
            self.assertIs(pistas.eco_de(f.read(4096)), True)  # reintentado (o escrito al cerrar)

    def test_marcar_eco_no_toca_el_descriptor_del_audio(self):
        with tempfile.TemporaryDirectory() as d:
            path = dual_wav(os.path.join(d, "r.wav"), np.zeros(4800), np.zeros(4800), open_header=True)
            with open(path, "ab", buffering=0) as f:
                pos = f.tell()
                self.assertTrue(recorder.marcar_eco(path))
                self.assertEqual(f.tell(), pos)
            self.assertFalse(recorder.marcar_eco(os.path.join(d, "no", "existe.wav")))
            with open(path, "rb") as f:
                self.assertIs(pistas.eco_de(f.read(4096)), True)


class SueloMicTests(unittest.TestCase):
    def test_ruido_estacionario_no_es_su_voz(self):
        s = recorder.SueloMic()
        rng = np.random.default_rng(2)
        dbs = list(-46 + rng.normal(0, 0.4, 400))  # 20 s de ventilador a -46 dBFS en bloques de 50 ms
        self.assertEqual(sum(s(d, 0.05) for d in dbs), 0)
        # su voz (-32 dBFS) a ratos, con pausas entre palabras: pasa del suelo
        voz = [s(-32.0 if i % 4 else -46.0, 0.05) for i in range(200)]
        self.assertGreater(sum(voz), 140)
        self.assertLess(s.suelo, -40)  # entre palabras vuelve al ruido
        self.assertFalse(s(None, 0.05))
        s(-30.0, 0.05)
        s(-46.5, 0.05)
        self.assertEqual(s.suelo, -46.5)  # baja al momento con un bloque más flojo
        # el micro silenciado en el equipo (ceros, -240 dB) no es ruido de fondo: el ventilador sigue sin ser su voz
        for _ in range(40):
            self.assertFalse(s(-240.0, 0.05))
        self.assertEqual(s.suelo, -46.5)
        self.assertEqual(sum(s(d, 0.05) for d in dbs[:200]), 0)

    def test_la_grabadora_lo_usa(self):
        with open(recorder.__file__, encoding="utf-8") as f:
            src = f.read()
        self.assertIn("mine = suelo(getattr(lev, \"db\", None), n / SR) and mine", src)


class GrabadoraConRuidoTests(unittest.TestCase):
    """Con ruido en el micro (FAKESC_RUIDO_MIC, -43 dBFS de ruido blanco), la línea de «Tú» no se llena de «1»
    (con cascos y ruido, el 98 % de los pasos salían «1» y «Tú» dejaba de salir)."""

    def test_el_ruido_no_es_tu(self):
        tmp = tempfile.mkdtemp(prefix="tenca-pistas-ruido-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        wav = os.path.join(tmp, "r.wav")
        env = dict(os.environ, PYTHONPATH=FAKE, PYTHONIOENCODING="utf-8", FAKESC_RUIDO_MIC="-43", FAKESC_SIN_ECO="1",
                   FAKESC_MIA="0.3")  # su voz a -32 dBFS, 11 dB sobre el ruido (con -21 no probaba nada)
        p = subprocess.Popen([sys.executable, "-u", os.path.join(APP, "recorder.py"), wav, "--mic", "default",
                              "--sys", "all", "--pistas"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, env=env, cwd=APP)
        out = []
        th = threading.Thread(target=lambda: out.extend(p.stdout), daemon=True)
        th.start()
        threading.Thread(target=lambda: p.stderr.read(), daemon=True).start()
        time.sleep(13)
        p.stdin.write(b"stop\n")
        p.stdin.flush()
        p.wait(timeout=60)
        th.join(timeout=10)
        r = recording.RecorderProcess.__new__(recording.RecorderProcess)
        r.path, r.levels = wav, []
        for line in b"".join(out).decode("utf-8", "replace").splitlines():
            if line.strip():
                r.note_levels(json.loads(line))
        bits = r.timeline()["activo"]
        info = live.wav_info(wav)
        with open(wav, "rb") as f:
            f.seek(info["data_off"])
            x = np.frombuffer(f.read(info["data_size"]), "<i2").reshape(-1, 2).astype(np.float32) / 32768
        n = 12000
        k = min(len(bits), len(x) // n)
        e = np.sqrt(np.mean(x[:k * n].reshape(k, n, 2) ** 2, axis=1))
        b = np.array([c == "1" for c in bits[:k]])
        tarde = np.arange(k) >= 24
        # los pasos más flojos de la izquierda (el ruido, sin su voz) casi nunca «1»; los suyos, sí
        flojos = tarde & (e[:, 0] <= np.percentile(e[tarde, 0], 40))
        fuertes = tarde & (e[:, 0] >= np.percentile(e[tarde, 0], 90))
        self.assertLessEqual(b[flojos].mean(), 0.1, bits)
        self.assertGreaterEqual(b[fuertes].mean(), 0.6, bits)
        with open(wav, "rb") as f:
            self.assertIs(pistas.eco_de(f.read(4096)), False)  # sin eco: el reproductor no lo quita


# ----------------------------------------------------------------------------- un directo de verdad (reloj falso)

class DirectoIgualTests(unittest.TestCase):
    """live.run sobre una grabacion que crece, una vez con la mezcla de antes y otra con las dos pistas de la misma
    reunion: los mismos trozos, a la misma hora y con el mismo audio."""

    def run_live(self, dos_pistas):
        import test_directo as td
        tmp = tempfile.mkdtemp(prefix="tenca-pistas-dir-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        path = os.path.join(tmp, "reunion.wav")
        sr = td.SR
        spans_tu, spans_ellos = [(0.0, 3.4), (8.2, 11.3)], [(4.0, 7.6), (11.9, 21.9), (22.6, 24.0)]
        tu, ellos = td.synth(spans_tu, 26.0) * 0.5, td.synth(spans_ellos, 26.0) * 0.5
        rec = td.FakeRecorder(path, tu + ellos)
        if dos_pistas:  # misma reunion, cada uno en su canal, con la cabecera de la grabadora
            pcm = (np.clip(np.stack([tu, ellos], axis=1), -1, 1) * 32767).astype("<i2").tobytes()
            head = pistas.cabecera(sr)
            rec.pcm = pcm
            with open(path, "wb") as f:
                f.write(head)

            def sleep(dt, rec=rec, off=len(head)):
                with rec.lock:
                    rec.t += dt
                    want = min(len(rec.pcm), int((rec.t - rec.t0) * sr) * 4)
                    if want > rec.written:
                        with open(rec.path, "ab") as f:
                            f.write(rec.pcm[rec.written:want])
                        rec.written = want
                    if rec.written >= len(rec.pcm) and not rec.closed:
                        rec.closed = True
                        with open(rec.path, "r+b") as f:
                            f.seek(4)
                            f.write(struct.pack("<I", off - 8 + len(rec.pcm)))
                            f.seek(off - 4)
                            f.write(struct.pack("<I", len(rec.pcm)))
            rec.sleep = sleep
        else:  # la de antes: la mezcla en los dos canales
            mix = np.clip(tu + ellos, -1, 1)
            rec.pcm = (np.stack([mix, mix], axis=1) * 32767).astype("<i2").tobytes()
            with open(path, "wb") as f:
                f.write(wav_bytes(0, open_header=True, rate=sr, channels=2, data=b""))

            def sleep(dt, rec=rec):
                with rec.lock:
                    rec.t += dt
                    want = min(len(rec.pcm), int((rec.t - rec.t0) * sr) * 4)
                    if want > rec.written:
                        with open(rec.path, "ab") as f:
                            f.write(rec.pcm[rec.written:want])
                        rec.written = want
                    if rec.written >= len(rec.pcm) and not rec.closed:
                        rec.closed = True
                        with open(rec.path, "r+b") as f:
                            f.seek(4)
                            f.write(struct.pack("<I", 36 + len(rec.pcm)))
                            f.seek(40)
                            f.write(struct.pack("<I", len(rec.pcm)))
            rec.sleep = sleep
        cloud = td.FakeCloud(rec, 0.8)
        audios = []
        orig = cloud.transcribe_array

        def grabar_audio(cfg, audio, *a, **k):
            audios.append(np.array(audio, np.float32))
            return orig(cfg, audio, *a, **k)
        cloud.transcribe_array = grabar_audio
        job = td.DirectoJob(preset="nube")
        opts = {"preset": "nube", "language": None, "prompt": None, "threads": 1, "worker": td.FakeWorker(rec),
                "cloud": cloud, "cloud_cfg": {"provider": "groq", "api_key": "k1"}, "tmp_dir": tmp, "resume": [],
                "summarizer": td.FakeSummarizer()}
        fake_time = types.SimpleNamespace(time=rec.time, sleep=rec.sleep)
        with mock.patch.object(live, "time", fake_time), mock.patch.object(live, "speech", td.energy_vad):
            rec.sleep(0.6)
            segs, lang = live.run(job, path, opts, lambda s: None, lambda m: None)
        return segs, cloud.calls, audios

    def test_mismos_trozos_mismo_audio(self):
        segs_a, calls_a, aud_a = self.run_live(False)
        segs_b, calls_b, aud_b = self.run_live(True)
        self.assertGreaterEqual(len(calls_a), 4)
        self.assertEqual([(round(c["secs"], 3), round(c["at"], 3)) for c in calls_a],
                         [(round(c["secs"], 3), round(c["at"], 3)) for c in calls_b])
        for a, b in zip(aud_a, aud_b):
            self.assertEqual(len(a), len(b))
            self.assertLess(float(np.abs(a - b).max()), 2e-4)
        self.assertEqual(segs_a, segs_b)


# ----------------------------------------------------------------------------- el motor y voices: la suma o un canal

class LecturaTests(Tmp):
    def wavs(self):
        rng = np.random.default_rng(4)
        left = (rng.standard_normal(48000 * 3) * 0.05).astype(np.float32)
        right = (np.sin(np.arange(48000 * 3) * 2 * np.pi * 300 / 48000) * 0.2).astype(np.float32)
        d = dual_wav(self.p("d.wav"), left, right)
        mix = np.clip(left + right, -1, 1)
        pcm = (np.stack([mix, mix], axis=1) * 32767).astype("<i2").tobytes()
        with open(self.p("antes.wav"), "wb") as f:
            f.write(wav_bytes(data=pcm))
        return d, self.p("antes.wav")

    @unittest.skipUnless(HAY_AV, "sin PyAV")
    def test_decode_16k(self):
        d, antes = self.wavs()
        suma, viejo = engines.decode_16k(d), engines.decode_16k(antes)
        self.assertEqual(suma.shape, viejo.shape)
        self.assertLessEqual(int(np.abs(suma.astype(int) - viejo.astype(int)).max()), 2)  # la mezcla de siempre
        izq, der = engines.decode_16k(d, canal=0), engines.decode_16k(d, canal=1)
        ambos = engines.decode_16k(d, canal="ambos")
        self.assertEqual(ambos.shape, (len(suma), 2))
        np.testing.assert_array_equal(ambos[:, 0], izq)
        np.testing.assert_array_equal(ambos[:, 1], der)
        self.assertLessEqual(int(np.abs(izq.astype(int) + der.astype(int) - suma.astype(int)).max()), 2)
        self.assertLess(np.std(izq) / 32768, 0.08)  # el ruido a la izquierda, el tono a la derecha
        self.assertGreater(np.abs(np.fft.rfft(der[:16000]))[300], 10 * np.abs(np.fft.rfft(izq[:16000]))[300])
        # cualquier otro audio: canal no cambia nada
        np.testing.assert_array_equal(engines.decode_16k(antes, canal=1), viejo)
        with open(self.p("dest.pcm"), "wb") as f:
            n = engines.decode_16k(d, destino=f, canal="ambos")
        self.assertEqual(n, len(suma))
        self.assertEqual(os.path.getsize(self.p("dest.pcm")), n * 4)

    @unittest.skipUnless(HAY_AV, "sin PyAV")
    def test_decode_16k_con_paquetes_ilegibles(self):
        """Un paquete que no se puede decodificar en dos pistas: su silencio va en su sitio (tras el audio que estaba
        juntándose para la suma), los dos canales siguen alineados y la duración no cambia."""
        d, _ = self.wavs()
        ref = engines.decode_16k(d, canal="ambos")
        original = engines._paquetes
        hueco = {}

        def con_ilegibles(c, s, av_):  # el fotograma que empieza pasado 1,3 s se pierde, como un paquete dañado
            t, perdido = 0.0, False
            for fr in original(c, s, av_):
                dur = fr.samples / fr.sample_rate
                if not perdido and t >= 1.3:
                    perdido = True
                    hueco.update(ini=t, fin=t + dur)
                    yield dur
                else:
                    yield fr
                t += dur
        with mock.patch.object(engines, "_paquetes", con_ilegibles):
            ambos = engines.decode_16k(d, canal="ambos")
            canales = [engines.decode_16k(d, canal=k) for k in (0, 1, None)]
        self.assertTrue(hueco)
        self.assertEqual(ambos.shape, ref.shape)
        a, b = int(hueco["ini"] * 16000), int(hueco["fin"] * 16000)
        self.assertGreater(b - a, 0)
        margen = 64  # el remuestreo arrastra unas muestras de antes y de después del hueco
        self.assertLessEqual(int(np.abs(ambos[:a - margen].astype(int) - ref[:a - margen].astype(int)).max()), 2)
        self.assertEqual(int(np.abs(ambos[a + margen:b - margen]).max()), 0)  # el silencio, en su sitio
        # después, el mismo audio en el mismo sitio: el tono de la derecha casa con el de antes sin desfase (salvo la
        # fracción de muestra que redondea el silencio: 4096 muestras a 48 kHz son 1365,3 a 16 kHz)
        tras = slice(b + margen, len(ref))
        desfases = {k: float(np.abs(np.roll(ambos[:, 1], -k)[tras].astype(int) - ref[tras, 1].astype(int)).mean())
                    for k in range(-20, 21)}
        self.assertEqual(min(desfases, key=desfases.get), 0, desfases)
        self.assertLess(int(np.abs(ambos[tras, 1].astype(int) - ref[tras, 1].astype(int)).max()), 400)
        izq, der, suma = canales
        np.testing.assert_array_equal(izq, ambos[:, 0])
        np.testing.assert_array_equal(der, ambos[:, 1])
        self.assertEqual(len(suma), len(ambos))
        self.assertLessEqual(int(np.abs(izq.astype(int) + der.astype(int) - suma.astype(int)).max()), 2)

    @unittest.skipUnless(HAY_AV, "sin PyAV")
    def test_decode_rangos(self):
        d, _ = self.wavs()
        dur = len(engines.decode_16k(d)) / 16000
        for canal in (None, 0, 1):
            entera = engines.decode_16k(d, canal=canal)
            [tramo] = engines.decode_rangos_16k(d, [(1.0, 2.0)], dur, canal=canal)
            self.assertLessEqual(int(np.abs(tramo[100:-100].astype(int) - entera[16100:31900].astype(int)).max()), 2)

    @unittest.skipUnless(HAY_AV, "sin PyAV")
    def test_huella_de_su_canal(self):
        d, _ = self.wavs()
        dur = round(len(engines.decode_16k(d)) / 16000, 1)
        tramos = [(0.5, 1.5), (2.0, 2.8)]
        for canal in (0, 1, None):
            voz, por_tramos = voices.audio_huella(d, tramos, dur, canal=canal)
            self.assertTrue(por_tramos)
            entera = engines.decode_16k(d, canal=canal)
            ref = np.concatenate([entera[int(a * 16000):int(b * 16000)] for a, b in voices.tramos_huella(tramos)])
            self.assertEqual(len(voz), len(ref))
            self.assertLessEqual(int(np.abs(voz[200:-200].astype(int) - ref[200:-200].astype(int)).max()), 2)

    def test_voices_sin_pyav(self):
        d, antes = self.wavs()
        with mock.patch.dict(sys.modules, {"engines": None}):
            suma = voices.load_audio_16k(d)
            viejo = voices.load_audio_16k(antes)
            ambos = voices.load_audio_16k(d, canal="ambos")
            izq = voices.load_audio_16k(d, canal=0)
            der = voices.load_audio_16k(d, canal=1)
        self.assertEqual(ambos.shape, (len(suma), 2))
        np.testing.assert_array_equal(ambos[:, 0], izq)
        np.testing.assert_array_equal(ambos[:, 1], der)
        self.assertGreater(np.std(der), 3 * np.std(izq))  # el tono (0,2) a la derecha, el ruido (0,05) a la izquierda
        self.assertLessEqual(int(np.abs(suma.astype(int) - viejo.astype(int)).max()), 2)

    @unittest.skipUnless(HAY_AV, "sin PyAV")
    def test_voices_en_disco(self):
        d, _ = self.wavs()
        m = voices.load_audio_16k(d, en_disco=self.p("v.pcm"), canal="ambos")
        self.assertEqual(m.shape[1], 2)
        s = voices._suma_en_disco(m, self.p("s.pcm"), trozo=5000)
        np.testing.assert_array_equal(np.asarray(s), pistas.a_mono_i16(np.asarray(m)))
        del m, s


# ----------------------------------------------------------------------------- «Quién habla» en dos pistas

def micro(bits):
    return {"paso": 0.25, "activo": bits, "desfase": 0.0, "fuente": "grabadora"}


def bits_de(tramos, total_s):
    b = ["0"] * int(total_s / 0.25)
    for a, z in tramos:
        for i in range(int(a / 0.25), int(z / 0.25)):
            b[i] = "1"
    return "".join(b)


class DiarizarPistasTests(unittest.TestCase):
    """diarize_pistas con una diarización de mentira: cada llamada recibe un canal (izquierda compactada o derecha) y
    devuelve los grupos que el test decide."""

    TOTAL = 200.0

    def estereo(self, voz_der=True):
        n = int(self.TOTAL * voices.SR)
        x = np.zeros((n, 2), np.int16)
        if voz_der:  # 100 s de voz de los demás a -26 dB
            x[:int(100 * voices.SR), 1] = 1600
        x[:, 0] = 3
        return x

    def correr(self, x, mic, salidas, participantes=None):
        llamadas = []
        self.kw = []

        def falso(samples16, *a, **k):
            llamadas.append(len(samples16))
            self.kw.append(k)
            return salidas[len(llamadas) - 1](samples16)
        with mock.patch.object(voices, "diarize", falso):
            res = voices.diarize_pistas(x, mic, "datos", participantes=participantes)
        return res, llamadas

    def test_los_demas_aparte_y_tu_del_micro(self):
        mios = [(110.0, 130.0), (150.0, 160.0)]
        x = self.estereo()

        def der(s):
            return {"tramos": [{"inicio": 0.0, "fin": 60.0, "h": "h1"}, {"inicio": 60.0, "fin": 100.0, "h": "h2"}],
                    "hablantes": {}, "huellas": {"h1": [1.0] + [0.0] * 191, "h2": [0.0, 1.0] + [0.0] * 190}}

        def izq(s):
            # lo compactado: 20 + 0,3 + 10 s (los tramos con su margen)
            self.assertLess(len(s) / voices.SR, 31.5)
            return {"tramos": [{"inicio": 0.0, "fin": len(s) / voices.SR, "h": "h1"}], "hablantes": {},
                    "huellas": {"h1": [0.0, 0.0, 1.0] + [0.0] * 189}}
        mic = micro(bits_de(mios, self.TOTAL))
        res, llamadas = self.correr(x, mic, [der, izq], participantes=4)
        self.assertEqual(llamadas[0], int(100.25 * voices.SR))  # de la derecha, solo lo que suena (y su margen)
        self.assertEqual(self.kw[0].get("participantes"), 4)  # la pista de los invitados, a los demás
        self.assertIsNone(self.kw[1].get("participantes"))
        self.assertTrue(res["pistas"])
        por = {h: i for h, i in res["hablantes"].items()}
        self.assertEqual(sorted(i["pista"] for i in por.values()), ["micro", "sistema", "sistema"])
        tu_h = [h for h, i in por.items() if i["pista"] == "micro"][0]
        tramos_tu = [(t["inicio"], t["fin"]) for t in res["tramos"] if t["h"] == tu_h]
        self.assertEqual(tramos_tu, [(109.9, 130.1), (149.9, 160.1)])  # de vuelta a sus tiempos (el hueco no cuenta)
        self.assertEqual(voices.mark_user(res["tramos"], mic), tu_h)

    def test_lo_que_suena_se_junta(self):
        # los demás hablan de 0 a 50 s y de 120 a 170 s (en medio hablas tú): se diariza solo eso, y vuelve a su sitio
        x = self.estereo(voz_der=False)
        x[:int(50 * voices.SR), 1] = 1600
        x[int(120 * voices.SR):int(170 * voices.SR), 1] = 1600
        visto = {}

        def der(s):
            visto["seg"] = len(s) / voices.SR
            corte = 50.25 + 0.3  # el primer tramo (con su margen) y el silencio entre los dos
            return {"tramos": [{"inicio": 0.0, "fin": 50.0, "h": "h1"},
                               {"inicio": corte + 0.25, "fin": corte + 50.25, "h": "h2"}],
                    "hablantes": {}, "huellas": {"h1": [1.0] + [0.0] * 191, "h2": [0.0, 1.0] + [0.0] * 190}}

        def izq(s):
            return {"tramos": [{"inicio": 0.0, "fin": len(s) / voices.SR, "h": "h1"}], "hablantes": {},
                    "huellas": {"h1": [0.0, 0.0, 1.0] + [0.0] * 189}}
        mic = micro(bits_de([(60.0, 110.0)], self.TOTAL))
        res, _ = self.correr(x, mic, [der, izq])
        self.assertAlmostEqual(visto["seg"], 50.25 + 0.3 + 50.5, places=2)  # 101 s de 200
        h_s = sorted((t["inicio"], t["fin"]) for t in res["tramos"] if res["hablantes"][t["h"]]["pista"] == "sistema")
        self.assertEqual(h_s, [(0.0, 50.0), (120.0, 170.0)])

    def test_del_micro_se_escucha_tambien_lo_que_no_marca_la_linea(self):
        # alguien de la sala, lejos del micro (sin «1»), con el PC callado: entra en lo que se diariza del micro
        x = self.estereo()
        x[int(120 * voices.SR):int(150 * voices.SR), 0] = 160  # -46 dB, sobre el ruido del micro (-80)
        visto = {}

        def der(s):
            return {"tramos": [{"inicio": 0.0, "fin": 100.0, "h": "h1"}], "hablantes": {},
                    "huellas": {"h1": [1.0] + [0.0] * 191}}

        def izq(s):
            visto["seg"] = len(s) / voices.SR
            return {"tramos": [], "hablantes": {}, "huellas": {}}
        mic = micro(bits_de([(160.0, 170.0)], self.TOTAL))
        self.correr(x, mic, [der, izq])
        self.assertGreater(visto["seg"], 39.0)  # 30 s suyos + 10 s tuyos, con sus márgenes

    def test_una_sala_no_da_tu(self):
        mios = [(110.0, 140.0), (150.0, 180.0)]

        def der(s):
            return {"tramos": [{"inicio": 0.0, "fin": 100.0, "h": "h1"}], "hablantes": {},
                    "huellas": {"h1": [1.0] + [0.0] * 191}}

        def izq(s):  # en el micro, dos voces: tú y quien está a tu lado
            m = len(s) / voices.SR / 2
            return {"tramos": [{"inicio": 0.0, "fin": m, "h": "h1"}, {"inicio": m, "fin": 2 * m, "h": "h2"}],
                    "hablantes": {}, "huellas": {"h1": [0.0, 1.0] + [0.0] * 190, "h2": [0.0, 0.0, 1.0] + [0.0] * 189}}
        mic = micro(bits_de(mios, self.TOTAL))
        res, _ = self.correr(self.estereo(), mic, [der, izq])
        self.assertIsNone(voices.mark_user(res["tramos"], mic, skip=set()))  # como antes: sin su huella, nadie

    def test_el_eco_del_micro_se_quita(self):
        # el micro dio «1» con la reunión sonando (la puerta aún no lo sabía) y sale un grupo con la voz de h1
        mios = [(10.0, 40.0), (120.0, 140.0)]

        def der(s):
            return {"tramos": [{"inicio": 0.0, "fin": 100.0, "h": "h1"}], "hablantes": {},
                    "huellas": {"h1": [1.0] + [0.0] * 191}}

        def izq(s):
            corte = 30.2 / 1  # lo compactado: primero 10-40 (con margen, 30,2 s), luego el hueco y 120-140
            return {"tramos": [{"inicio": 0.0, "fin": corte, "h": "h1"},
                               {"inicio": corte + 0.3, "fin": len(s) / voices.SR, "h": "h2"}],
                    "hablantes": {}, "huellas": {"h1": [0.99, 0.14] + [0.0] * 190, "h2": [0.0, 0.0, 1.0] + [0.0] * 189}}
        mic = micro(bits_de(mios, self.TOTAL))
        with mock.patch.object(voices, "log") as lg:
            res, _ = self.correr(self.estereo(), mic, [der, izq])
        micro_h = [h for h, i in res["hablantes"].items() if i["pista"] == "micro"]
        self.assertEqual(len(micro_h), 1)
        tr = [(t["inicio"], t["fin"]) for t in res["tramos"] if t["h"] == micro_h[0]]
        self.assertEqual(tr, [(119.9, 140.1)])  # el de 10-40 era eco
        self.assertTrue(any("eco de los demas" in str(c) for c in lg.call_args_list))
        self.assertEqual(voices.mark_user(res["tramos"], mic), micro_h[0])

    def test_tu_voz_que_vuelve_se_quita(self):
        mios = [(100.0, 160.0)]
        x = self.estereo()
        x[int(100 * voices.SR):int(160 * voices.SR), 0] = 1600  # tu voz en el micro
        x[int(100 * voices.SR):int(160 * voices.SR), 1] = 400  # y más floja (-12 dB), por la llamada

        def der(s):
            return {"tramos": [{"inicio": 0.0, "fin": 100.0, "h": "h1"}, {"inicio": 100.2, "fin": 160.0, "h": "h2"}],
                    "hablantes": {}, "huellas": {"h1": [1.0] + [0.0] * 191, "h2": [0.0, 0.98, 0.2] + [0.0] * 189}}

        def izq(s):
            return {"tramos": [{"inicio": 0.0, "fin": len(s) / voices.SR, "h": "h1"}], "hablantes": {},
                    "huellas": {"h1": [0.0, 1.0] + [0.0] * 190}}
        mic = micro(bits_de(mios, self.TOTAL))
        res, _ = self.correr(x, mic, [der, izq])
        pistas_ = sorted(i["pista"] for i in res["hablantes"].values())
        self.assertEqual(pistas_, ["micro", "sistema"])  # sin el «sistema» con tu voz
        tu = voices.mark_user(res["tramos"], mic)
        self.assertEqual(res["hablantes"][tu]["pista"], "micro")

    def test_hablar_a_la_vez_no_es_eco(self):
        # tú, al nivel de ellos, mientras hablan (el micro va a su nivel): ni se quita tu grupo ni el de ellos, aunque
        # la huella se parezca (una huella de pocos segundos puede parecerse)
        mios = [(20.0, 50.0)]
        x = self.estereo()
        x[int(20 * voices.SR):int(50 * voices.SR), 0] = 1600

        def der(s):
            return {"tramos": [{"inicio": 0.0, "fin": 100.0, "h": "h1"}], "hablantes": {},
                    "huellas": {"h1": [1.0] + [0.0] * 191}}

        def izq(s):
            return {"tramos": [{"inicio": 0.0, "fin": len(s) / voices.SR, "h": "h1"}], "hablantes": {},
                    "huellas": {"h1": [0.9, 0.43] + [0.0] * 190}}
        mic = micro(bits_de(mios, self.TOTAL))
        res, _ = self.correr(x, mic, [der, izq])
        self.assertEqual(sorted(i["pista"] for i in res["hablantes"].values()), ["micro", "sistema"])

    def test_presencial_y_sin_linea_por_la_suma(self):
        mic = micro(bits_de([(10.0, 50.0)], self.TOTAL))
        res, llamadas = self.correr(self.estereo(voz_der=False), mic, [])
        self.assertIsNone(res)
        self.assertEqual(llamadas, [])
        viejo = {"paso": 0.25, "activo": "0110"}  # la de niveles (grabadora de antes): no vale
        self.assertIsNone(self.correr(self.estereo(), viejo, [])[0])
        self.assertIsNone(self.correr(self.estereo()[:, 0], mic, [])[0])  # un solo canal

    def test_sin_voz_en_el_micro(self):
        def der(s):
            return {"tramos": [{"inicio": 0.0, "fin": 100.0, "h": "h1"}], "hablantes": {},
                    "huellas": {"h1": [1.0] + [0.0] * 191}}
        res, llamadas = self.correr(self.estereo(), micro(bits_de([(120.0, 121.0)], self.TOTAL)), [der])
        self.assertEqual(len(llamadas), 1)  # 1,2 s de micro: no se diariza
        self.assertEqual([i["pista"] for i in res["hablantes"].values()], ["sistema"])

    def test_quien_esta_lejos_en_la_sala_tambien_se_escucha(self):
        # el micro: tú a -22 dB de 10 a 40 s (con su línea) y alguien de la sala a -40 dB de 50 a 80 s (sin «1»); el
        # eco de los demás a -38 dB mientras ellos suenan (de 100 a 160 s, a -22 dB) no se escucha
        k = int(200 / 0.25)
        dl, dr = np.full(k, -70.0), np.full(k, -120.0)
        t = np.arange(k) * 0.25
        dl[(t >= 10) & (t < 40)] = -22
        dl[(t >= 50) & (t < 80)] = -40
        dr[(t >= 100) & (t < 160)] = -22
        dl[(t >= 100) & (t < 160)] = -38
        bits = (t >= 10) & (t < 40)
        m = voices.pasos_micro(dl, dr, bits)
        self.assertTrue(m[(t >= 10) & (t < 40)].all())
        self.assertTrue(m[(t >= 50) & (t < 80)].all())   # el de la sala, aunque la línea no lo marque
        self.assertFalse(m[(t >= 100) & (t < 160.75)].any())  # el eco (y su cola), no
        self.assertFalse(m[t < 10].any())
        # con altavoces fuertes el nivelador deja el eco al nivel de los demás: tampoco (por nivel no se distingue; la
        # simulación con eco a -12 dB pasaba de DER 0,19 a 0,53 y de 6 a 8 personas)
        dl3 = dl.copy()
        dl3[(t >= 100) & (t < 160)] = -22
        self.assertFalse(voices.pasos_micro(dl3, dr, bits)[(t >= 100) & (t < 160.75)].any())
        # salvo los pasos que la grabadora marcó como tu voz (la puerta de eco sí lo distingue): hablando a la vez
        bits3 = bits | ((t >= 120) & (t < 125))
        self.assertTrue(voices.pasos_micro(dl3, dr, bits3)[(t >= 120) & (t < 125)].all())
        # la cola: lo que el micro recoge justo después de que callen (los dos pasos siguientes) es eco aunque pase del
        # ruido; después, ya no
        dl4 = dl.copy()
        dl4[(t >= 160) & (t < 161)] = -40
        m4 = voices.pasos_micro(dl4, dr, bits)
        self.assertFalse(m4[(t >= 160) & (t < 160.5)].any())
        self.assertTrue(m4[(t >= 160.5) & (t < 161)].all())
        # un fondo de ruido en la llamada (-44 dB entre frases): el PC no «suena» por eso, y el de la sala entra
        dr5 = np.where(dr > -100, dr, -44.0)
        m5 = voices.pasos_micro(dl, dr5, bits)
        self.assertTrue(m5[(t >= 50) & (t < 80)].all())
        self.assertFalse(m5[(t >= 100) & (t < 160.75)].any())
        # ...también si ese fondo solo dura parte de la reunión (el resto, silencio digital)
        dr7 = dr5.copy()
        dr7[t < 45] = -120.0
        self.assertTrue(voices.pasos_micro(dl, dr7, bits)[(t >= 50) & (t < 80)].all())
        # alguien de la sala que habla 30 s seguidos sin pausas: su voz no es el «ruido de fondo» de ese bloque
        dl6 = dl.copy()
        dl6[(t >= 30) & (t < 60)] = -40
        self.assertTrue(voices.pasos_micro(dl6, dr, bits)[(t >= 30) & (t < 60)].all())
        # con ruido de fondo alto en el micro (-35 dB), solo lo que pasa de él
        dl2 = np.full(k, -35.0)
        dl2[(t >= 10) & (t < 40)] = -22
        m2 = voices.pasos_micro(dl2, np.full(k, -120.0))
        self.assertTrue(m2[(t >= 10) & (t < 40)].all())
        self.assertFalse(m2[(t >= 45)].any())

    def test_el_silencio_digital_no_es_el_ruido_del_micro(self):
        # un 15 % de la reunión con el micro silenciado (ceros): el ruido de fondo (-52 a -48 dB) sigue siendo el
        # fondo y no se diariza; antes el percentil 10 caía en el silencio y todo el ruido pasaba por voz
        k = int(200 / 0.25)
        t = np.arange(k) * 0.25
        dl = np.random.default_rng(7).uniform(-52.0, -48.0, k)
        dl[(t >= 10) & (t < 40)] = -25.0
        silencio = (t >= 140) & (t < 170)
        dl[silencio] = -120.0
        dr = np.full(k, -120.0)
        ruido = ~silencio & ~((t >= 10) & (t < 40))
        sin = voices.pasos_micro(np.where(silencio, -50.0, dl), dr)
        self.assertFalse(sin[ruido].any())  # sin silencio: solo la voz
        m = voices.pasos_micro(dl, dr)
        self.assertTrue(m[(t >= 10) & (t < 40)].all())
        self.assertFalse(m[ruido].any())
        self.assertFalse(m[silencio].any())
        np.testing.assert_array_equal(m, sin & ~silencio)
        # un bloque entero en silencio tampoco se cae ni da voz
        dl2 = dl.copy()
        dl2[(t >= 60) & (t < 90)] = -120.0
        m2 = voices.pasos_micro(dl2, dr)
        self.assertFalse(m2[(t >= 60) & (t < 90)].any())
        self.assertTrue(m2[(t >= 10) & (t < 40)].all())
        # con la línea de la grabadora, sus «1» siguen contando aunque caigan en el silencio
        bits = silencio & (t < 145)
        self.assertTrue(voices.pasos_micro(dl, dr, bits)[bits].all())

    def test_tu_solo_entre_los_del_micro(self):
        # un grupo de los demás que coincide con falsos «1» de la línea (42 %) ya no le quita «Tú» a quien es
        data = {"pistas": True,
                "tramos": [{"inicio": 0.0, "fin": 20.0, "h": "h1"}, {"inicio": 20.0, "fin": 40.0, "h": "h2"}],
                "hablantes": {"h1": {"pista": "micro", "segundos": 20.0}, "h2": {"pista": "sistema", "segundos": 20.0}}}
        bits = "1" * 80 + "1" * 34 + "0" * 46
        mic = micro(bits)
        self.assertEqual(voices.fuera_de_tu(data), {"h2"})
        self.assertEqual(voices.mark_user(data["tramos"], mic, skip=voices.fuera_de_tu(data)), "h1")
        self.assertIsNone(voices.mark_user(data["tramos"], mic, skip=set()))  # antes, nadie
        voices.identify(data, {}, None, mic)
        self.assertEqual(data["tu"], "h1")
        sin = dict(data, pistas=False)
        self.assertEqual(voices.fuera_de_tu(sin), set())  # una grabación de antes, como siempre

    def test_tu_por_nivel_con_dos_voces_en_el_micro(self):
        # cascos y la charla de la oficina 13 dB por debajo: las dos con «1»; «Tú» es la que suena junto al micro
        data = {"pistas": True,
                "tramos": [{"inicio": 0.0, "fin": 20.0, "h": "h1"}, {"inicio": 20.0, "fin": 40.0, "h": "h2"},
                           {"inicio": 40.0, "fin": 60.0, "h": "h3"}],
                "hablantes": {"h1": {"pista": "micro", "segundos": 20.0, "nivel_db": -22.0},
                              "h2": {"pista": "micro", "segundos": 20.0, "nivel_db": -35.0},
                              "h3": {"pista": "sistema", "segundos": 20.0}}}
        mic = micro("1" * 80 + "1" * 60 + "0" * 20 + "0" * 80)
        self.assertIsNone(voices.mark_user(data["tramos"], mic, skip=voices.fuera_de_tu(data)))
        # por nivel, pero dudoso: un compañero más cerca del micro que tú daría lo mismo
        self.assertEqual(voices.elegir_tu(data, mic), ("h1", True))
        data2 = json.loads(json.dumps(data))
        voices.identify(data2, {}, None, mic)
        self.assertEqual((data2["tu"], data2.get("tu_dudoso")), ("h1", True))
        self.assertEqual(voices.label("h1", data2, {}), "¿Tú?")
        self.assertEqual(voices.label("h1", data2, {}, for_llm=True), "¿Yo?")
        # alguien a tu lado (4 dB): no se adivina
        data["hablantes"]["h2"]["nivel_db"] = -26.0
        self.assertEqual(voices.elegir_tu(data, mic), (None, False))
        # sin dos pistas, como siempre
        self.assertEqual(voices.elegir_tu(dict(data, pistas=False), mic), (None, False))

    def test_tu_por_nivel_la_huella_manda(self):
        # el compañero suena más en el micro (sala_cerca15) y tu huella guardada casa con el otro grupo
        # del micro: «Tú» es el de la huella, sin duda, y el compañero se queda como «Persona N» (no dos «Tú»)
        uid = "yo"
        vec = [1.0] + [0.0] * 191
        voces_ = types.SimpleNamespace(
            personas=lambda: [{"id": uid, "nombre": "Yo", "es_usuario": True, "huellas": [{"vector": vec}]}],
            user=lambda: {"id": uid, "huellas": [{"vector": vec}]})
        data = {"pistas": True,
                "tramos": [{"inicio": 0.0, "fin": 20.0, "h": "h1"}, {"inicio": 20.0, "fin": 40.0, "h": "h2"}],
                "hablantes": {"h1": {"pista": "micro", "segundos": 20.0, "nivel_db": -22.0},
                              "h2": {"pista": "micro", "segundos": 20.0, "nivel_db": -35.0}}}
        mic = micro("1" * 160)
        with mock.patch.object(voices, "match", lambda v, p, **k: {"persona": uid if v[0] > 0.5 else None,
                                                                   "score": 0.9, "provisional": False,
                                                                   "segunda": None}):
            voices.identify(data, {"h1": [0.0, 1.0] + [0.0] * 190, "h2": vec}, voces_, mic)
        self.assertEqual(data["tu"], "h2")
        self.assertNotIn("tu_dudoso", data)
        self.assertEqual(voices.label("h2", data, {uid: "Yo"}, usuario=uid), "Tú")
        self.assertEqual(voices.label("h1", data, {uid: "Yo"}, usuario=uid), "Persona 1")
        # sin huellas: «¿Tú?» provisional, a confirmar
        data3 = {"pistas": True, "tramos": data["tramos"],
                 "hablantes": {"h1": {"pista": "micro", "segundos": 20.0, "nivel_db": -22.0},
                               "h2": {"pista": "micro", "segundos": 20.0, "nivel_db": -35.0}}}
        voces_sin = types.SimpleNamespace(personas=lambda: [], user=lambda: {"id": uid, "huellas": []})
        voices.identify(data3, {}, voces_sin, mic)
        self.assertEqual(data3["hablantes"]["h1"]["persona"], uid)
        self.assertTrue(data3["hablantes"]["h1"]["provisional"])
        self.assertEqual(voices.label("h1", data3, {uid: "Yo"}, usuario=uid), "¿Tú?")
        voices.assign(data3, "h1", uid, usuario=uid)  # «Soy yo»: ya sin duda
        self.assertNotIn("tu_dudoso", data3)
        self.assertEqual(voices.label("h1", data3, {uid: "Yo"}, usuario=uid), "Tú")

    def test_compactar(self):
        x = np.arange(100 * voices.SR, dtype=np.int64).astype(np.int16)
        comp, mapa = voices.compactar(x, [(1.0, 2.0), (5.0, 5.5), (99.9, 120.0)])
        with tempfile.TemporaryDirectory() as d:
            m, mapa2 = voices.compactar(x, [(1.0, 2.0), (5.0, 5.5), (99.9, 120.0)], en_disco=os.path.join(d, "c.pcm"))
            self.assertIsInstance(m, np.memmap)
            np.testing.assert_array_equal(np.asarray(m), comp)
            self.assertEqual(mapa2, mapa)
            del m
        self.assertEqual(len(comp), int((1.0 + 0.3 + 0.5 + 0.3 + 0.1) * voices.SR))
        self.assertEqual([(round(a, 2), round(b, 2), round(d, 2)) for a, b, d in mapa],
                         [(0.0, 1.0, 1.0), (1.3, 5.0, 0.5), (2.1, 99.9, 0.1)])
        back = voices.descompactar([{"inicio": 0.5, "fin": 1.6, "h": "h1"}, {"inicio": 2.1, "fin": 9.0, "h": "h2"}],
                                   mapa)
        self.assertEqual(back, [{"inicio": 1.5, "fin": 2.0, "h": "h1"}, {"inicio": 5.0, "fin": 5.3, "h": "h1"},
                                {"inicio": 99.9, "fin": 100.0, "h": "h2"}])


class MainPistasTests(Tmp):
    """voices.main sobre un WAV en dos pistas: el sidecar sale con los hablantes de cada canal y «Tú», y «Recordar»
    calcula la huella del canal de ese hablante."""

    def setUp(self):
        super().setUp()
        self.wav = dual_wav(self.p("r.wav"), np.zeros(48000 * 4), np.zeros(48000 * 4))
        self.side = voices.sidecar_path(self.wav)
        self.mic = micro(bits_de([(1.0, 2.0)], 4.0))
        voices.write_micro(self.side, self.mic)

    def main(self, *args):
        out = []
        # main() llama siempre a ensure_models: sin parchearlo, cada vuelta bajaba ~35 MB de GitHub y Hugging Face
        with mock.patch.object(voices, "models_ready", return_value=True), \
                mock.patch.object(voices, "ensure_models"), \
                mock.patch.object(os, "dup2"), mock.patch.object(os, "fdopen") as fd:
            fd.return_value.write = lambda b: out.append(b)
            rc = voices.main(["--diarize", self.wav, "--out", self.side, "--data", self.tmp, *args])
        return rc, [json.loads(b.decode("utf-8")) for b in out]

    def test_diariza_las_dos_pistas(self):
        visto = {}

        def dp(stereo, mic, *a, **k):
            visto["shape"], visto["mic"] = stereo.shape, mic
            return {"tramos": [{"inicio": 1.0, "fin": 2.0, "h": "h1"}, {"inicio": 2.0, "fin": 3.5, "h": "h2"}],
                    "hablantes": {"h1": {"segundos": 1.0, "breve": True, "pista": "micro"},
                                  "h2": {"segundos": 1.5, "breve": True, "pista": "sistema"}},
                    "huellas": {}, "duracion_s": 4.0, "pistas": True}
        with mock.patch.object(voices, "diarize_pistas", dp), mock.patch.object(voices, "diarize") as d:
            rc, msgs = self.main()
        self.assertEqual(rc, 0, msgs)
        d.assert_not_called()
        self.assertEqual(visto["shape"][1], 2)
        self.assertEqual(visto["mic"], self.mic)
        data = voices.read_sidecar(self.side)
        self.assertTrue(data["pistas"])
        self.assertEqual(data["hablantes"]["h1"]["pista"], "micro")
        self.assertEqual(data["micro"], self.mic)
        self.assertEqual(os.listdir(os.path.join(self.tmp, "tmp")), [])  # sin temporales

    def test_main_tu_entre_los_del_micro_y_sin_temporales(self):
        # un grupo de los demás que coincide con la línea (falsos «1») no le quita «Tú» al del micro; y diarize_pistas
        # de verdad (con una diarización de mentira) deja sus temporales (lo que suena y el micro, juntados) borrados
        x = np.zeros((48000 * 16, 2), np.float32)
        x[:48000 * 8, 1] = 0.05
        x[48000 * 8:, 0] = 0.05
        dual_wav(self.wav, x[:, 0], x[:, 1])
        voices.write_micro(self.side, micro("1" * 64))

        def d(samples, *a, **k):
            n = len(samples) / 16000
            return {"tramos": [{"inicio": 0.0, "fin": n, "h": "h1"}], "hablantes": {}, "huellas": {}, "duracion_s": n}
        with mock.patch.object(voices, "diarize", d), mock.patch.object(voices, "PISTA_VOZ_MIN_S", 1.0):
            rc, msgs = self.main()
        self.assertEqual(rc, 0, msgs)
        data = voices.read_sidecar(self.side)
        self.assertTrue(data["pistas"])
        pista = {h: i["pista"] for h, i in data["hablantes"].items()}
        self.assertEqual(sorted(pista.values()), ["micro", "sistema"])
        self.assertEqual(pista[data["tu"]], "micro")
        self.assertEqual(os.listdir(os.path.join(self.tmp, "tmp")), [])

    def test_presencial_diariza_la_suma(self):
        def d(samples, *a, **k):
            self.assertEqual(np.asarray(samples).ndim, 1)
            return {"tramos": [], "hablantes": {}, "huellas": {}, "duracion_s": 4.0}
        with mock.patch.object(voices, "diarize_pistas", return_value=None), mock.patch.object(voices, "diarize", d):
            rc, msgs = self.main()
        self.assertEqual(rc, 0, msgs)
        self.assertNotIn("pistas", voices.read_sidecar(self.side))
        self.assertEqual(os.listdir(os.path.join(self.tmp, "tmp")), [])

    def test_recordar_usa_su_canal(self):
        data = voices.read_sidecar(self.side)
        data.update(tramos=[{"inicio": 0.5, "fin": 3.0, "h": "h1"}, {"inicio": 0.5, "fin": 3.0, "h": "h2"},
                            {"inicio": 0.5, "fin": 3.0, "h": "h3"}],
                    hablantes={"h1": {"pista": "micro"}, "h2": {"pista": "sistema"}, "h3": {}}, duracion_s=4.0)
        voices.write_sidecar(self.side, data)
        canales = []

        def ah(path, tramos, dur, max_s=90, en_disco=None, canal=None):
            canales.append(canal)
            return np.ones(16000, np.int16), True
        so = types.SimpleNamespace()
        with mock.patch.object(voices, "audio_huella", ah), mock.patch.object(voices, "_sherpa", return_value=so), \
                mock.patch.object(voices, "_extractor"), mock.patch.object(voices, "embed", return_value=np.ones(192)):
            for h in ("h1", "h2", "h3"):
                rc, msgs = self.main("--fingerprint", h)
                self.assertEqual(rc, 0, msgs)
        self.assertEqual(canales, [0, 1, None])

    def test_unir_dos_de_canales_distintos(self):
        data = {"tramos": [{"inicio": 0.0, "fin": 1.0, "h": "h1"}, {"inicio": 2.0, "fin": 3.0, "h": "h2"},
                           {"inicio": 4.0, "fin": 5.0, "h": "h3"}],
                "hablantes": {"h1": {"pista": "micro"}, "h2": {"pista": "sistema"}, "h3": {"pista": "sistema"}}}
        voices.join_speakers(data, "h3", "h2")
        self.assertEqual(data["hablantes"]["h2"]["pista"], "sistema")
        voices.join_speakers(data, "h2", "h1")
        self.assertNotIn("pista", data["hablantes"]["h1"])  # de los dos: su huella, de la suma
        self.assertIsNone(voices.canal_de(data, "h1"))


# ----------------------------------------------------------------------------- exportar y el reproductor

def eco_prueba(sr=48000, segundos=6.0):
    """Izquierda: tu voz de 0,5 a 2 s y el eco de los demás (16 dB por debajo, 30 ms) de 2,5 a 5,5 s; derecha: los
    demás de 2,5 a 5,5 s. De 4 a 4,5 s hablas a la vez que ellos."""
    n = int(segundos * sr)
    t = np.arange(n) / sr
    rng = np.random.default_rng(9)
    ellos = (rng.standard_normal(n) * 0.08 * ((t >= 2.5) & (t < 5.5))).astype(np.float32)
    tu = (np.sin(2 * np.pi * 200 * t) * 0.1 * (((t >= 0.5) & (t < 2)) | ((t >= 4) & (t < 4.5)))).astype(np.float32)
    eco = np.roll(ellos, int(0.03 * sr)) * 10 ** (-16 / 20)
    return np.stack([tu + eco, ellos], axis=1).astype(np.float32)


class BloquesFalsos:
    """voices._bloque sin sherpa-onnx: dos grupos por bloque que dependen solo de sus muestras (como la diarizacion de
    verdad, que es determinista)."""

    def __init__(self):
        self.llamadas = []

    def __call__(self, so, paths, threads, shift, umbral, part, t_off, samples16, cb, cancelled):
        self.llamadas.append(round(t_off, 2))
        n = len(part) / voices.SR
        semilla = int(abs(int(np.asarray(part, np.int64).sum())) % 2 ** 31)
        base = np.random.default_rng(semilla).standard_normal(voices.DIM).astype(np.float32)
        a = base / np.linalg.norm(base)
        mitad = round(n / 2, 3)
        return [([(t_off, t_off + mitad)], a, mitad), ([(t_off + mitad, t_off + n)], -a, n - mitad)]


class PistasPorBloquesTests(Tmp):
    """Dos pistas mientras se graba (voces_directo: --rejilla y --cache): lo ya diarizado de cada pista no se repite y
    el resultado es el mismo que sin cache."""

    def setUp(self):
        super().setUp()
        self.falsos = BloquesFalsos()
        for p in (mock.patch.object(voices, "_bloque", self.falsos), mock.patch.object(voices, "_sherpa"),
                  mock.patch.object(voices, "models_ready", return_value=True),
                  mock.patch.object(voices, "consolidate", lambda out, *a, **k: out),
                  mock.patch.object(voices, "BLOQUE_S", 10.0), mock.patch.object(voices, "COLA_MIN_S", 3.0),
                  mock.patch.object(voices, "PISTA_VOZ_MIN_S", 5.0)):
            p.start()
            self.addCleanup(p.stop)
        self.cache = self.p("bloques")
        sr, rng = voices.SR, np.random.default_rng(11)
        n = 60 * sr
        x = np.zeros((n, 2), np.int16)
        x[:, 0] = rng.normal(0, 25, n).astype(np.int16)  # el ruido del micro, a unos -62 dB
        for a, b in ((0, 20), (40, 60)):  # los demás
            x[a * sr:b * sr, 1] = rng.normal(0, 1600, (b - a) * sr).astype(np.int16)
        x[20 * sr:40 * sr, 0] = rng.normal(0, 1800, 20 * sr).astype(np.int16)  # tú
        self.x = x
        self.mic = micro(bits_de([(20.0, 40.0)], 60.0))

    def dp(self, x, **kw):
        return voices.diarize_pistas(x, self.mic, self.tmp, **kw)

    def test_lo_hecho_mientras_se_graba_no_se_repite_y_da_lo_mismo(self):
        sr = voices.SR
        self.dp(self.x[:30 * sr], rejilla=True, cache=self.cache)  # mientras se graba
        self.dp(self.x[:50 * sr], rejilla=True, cache=self.cache)
        self.falsos.llamadas.clear()
        final = self.dp(self.x, rejilla=True, cache=self.cache)  # al terminar
        hechos = list(self.falsos.llamadas)
        self.falsos.llamadas.clear()
        entera = self.dp(self.x, rejilla=True)  # sin cache: todos los bloques de las dos pistas
        todos = list(self.falsos.llamadas)
        self.assertEqual(todos, [0.0, 10.0, 20.0, 30.0, 0.0, 10.0])  # lo que suena (4 bloques) y el micro (2)
        # lo que suena: sus dos primeros bloques ya estaban hechos; el micro (hablas de 20 a 40 s), entero
        self.assertEqual(hechos, [20.0, 30.0])
        self.assertTrue(final["pistas"])
        self.assertEqual(final["tramos"], entera["tramos"])
        self.assertEqual(final["hablantes"], entera["hablantes"])
        self.assertEqual(sorted(final["huellas"]), sorted(entera["huellas"]))
        for h in entera["huellas"]:  # (lo de la cache pasa por JSON: la ultima cifra puede bailar)
            np.testing.assert_allclose(final["huellas"][h], entera["huellas"][h], atol=2e-5)

    def test_con_la_cache_de_la_suma_da_lo_mismo(self):
        # lo que dejaba mientras se grababa la version anterior: los bloques de la suma (sin la linea del micro, el
        # parcial no iba por pistas); al terminar no se confunden con los de cada pista
        sr = voices.SR
        suma = self.x.astype(np.int32).sum(axis=1).clip(-32768, 32767).astype(np.int16)
        voices.diarize(suma[:30 * sr], self.tmp, rejilla=True, cache=self.cache, consolidar=False)
        self.assertTrue(os.listdir(self.cache))
        final = self.dp(self.x, rejilla=True, cache=self.cache)
        self.falsos.llamadas.clear()
        entera = self.dp(self.x, rejilla=True)
        self.assertEqual(final["tramos"], entera["tramos"])
        self.assertEqual(final["hablantes"], entera["hablantes"])

    def test_sin_rejilla_ni_cache_como_siempre(self):
        self.dp(self.x)
        self.assertEqual(self.falsos.llamadas, [0.0, 8.16, 16.32, 24.48, 32.64, 0.0, 6.73, 13.47])  # como antes
        self.assertFalse(os.path.exists(self.cache))

    def test_main_pasa_rejilla_y_cache(self):
        wav = dual_wav(self.p("g.wav"), np.repeat(self.x[:, 0] / 32767.0, 3), np.repeat(self.x[:, 1] / 32767.0, 3))
        niveles = self.p("niveles.json")
        with open(niveles, "w", encoding="utf-8") as f:
            json.dump(self.mic, f)
        visto = {}
        real = voices.diarize_pistas

        def espia(*a, **k):
            visto.update(rejilla=k.get("rejilla"), cache=k.get("cache"))
            return real(*a, **k)
        with mock.patch.object(voices, "diarize_pistas", espia), mock.patch.object(voices, "ensure_models"), \
                mock.patch.object(os, "dup2"), mock.patch.object(os, "fdopen"):
            rc = voices.main(["--diarize", wav, "--out", self.p("p.json"), "--data", self.tmp, "--niveles", niveles,
                              "--rejilla", "--cache", self.cache, "--hasta", "30"])
        self.assertEqual(rc, 0)
        self.assertEqual(visto, {"rejilla": True, "cache": self.cache})
        self.assertTrue(voices.read_sidecar(self.p("p.json"))["pistas"])
        self.assertTrue(os.listdir(self.cache))


class ExportarTests(Tmp):
    def test_sin_tocar_es_la_suma(self):
        x = eco_prueba()
        path = dual_wav(self.p("r.wav"), x[:, 0], x[:, 1])
        dst = self.p("m.wav")
        segs = pistas.exportar_mezcla(path, dst, eco=False, bloque_s=0.7)
        self.assertAlmostEqual(segs, 6.0, places=3)
        with wave.open(dst, "rb") as w:
            self.assertEqual((w.getnchannels(), w.getframerate(), w.getnframes()), (1, 48000, len(x)))
            y = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768
        q = (np.clip(x, -1, 1) * 32767).astype("<i2").astype(np.float32) / 32768
        np.testing.assert_allclose(y, pistas.a_mono(q), atol=1e-4)
        self.assertFalse(os.path.exists(dst + ".part"))

    def test_quita_el_eco_y_no_tu_voz(self):
        x = eco_prueba()
        g = pistas.ganancias_eco(x)
        sr = 48000
        tramo = lambda a, b: g[int(a * sr):int(b * sr)]  # noqa: E731
        self.assertTrue(np.all(tramo(0.6, 1.9) > 0.99))       # tú sola
        self.assertLess(float(np.median(tramo(2.7, 3.9))), 0.2)  # solo el eco: -18 dB
        self.assertTrue(np.all(tramo(4.1, 4.45) > 0.9))       # hablando a la vez, pasa
        self.assertTrue(np.all(tramo(5.62, 5.9) < 0.2))       # la cola del eco, tras callarse ellos
        self.assertTrue(np.all(tramo(0.0, 0.4) == 1.0))
        # por bloques da lo mismo que de una vez (exportar_mezcla va en bloques de 10 s: ventanas enteras); con
        # bloques que parten ventanas, como mucho una ventana distinta en cada corte
        for paso, tol in ((960 * 7, 1e-6), (1234, 1.0)):
            est, partes = {}, []
            for i in range(0, len(x), paso):
                partes.append(pistas.ganancias_eco(x[i:i + paso], estado=est))
            y = np.concatenate(partes)
            self.assertEqual(len(y), len(g))
            dif = np.abs(y - g) > 1e-4
            self.assertLessEqual(dif.sum(), (len(x) // paso + 1) * 960, paso)
            if tol < 1:
                np.testing.assert_allclose(y, g, atol=tol)

    def test_peticion(self):
        x = eco_prueba()
        path = dual_wav(self.p("r.wav"), x[:, 0], x[:, 1])
        esc = os.path.join(self.tmp, "Escritorio")
        os.makedirs(esc)
        r = pistas.exportar_peticion(path, esc, {"tu": "0.5", "demas": 9, "eco": False})
        self.assertEqual(r["nombre"], "r (mezclado).wav")
        r2 = pistas.exportar_peticion(path, esc, {})
        self.assertEqual(r2["nombre"], "r (mezclado 2).wav")
        with wave.open(r["destino"], "rb") as w:
            y = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768
        q = (np.clip(x, -1, 1) * 32767).astype("<i2").astype(np.float32) / 32768
        np.testing.assert_allclose(y, pistas.mezclar_bloque(q, 0.5, 2.0, False), atol=1e-4)  # 9 → 2 (el tope)
        with open(self.p("antes.wav"), "wb") as f:
            f.write(wav_bytes(1.0))
        with self.assertRaisesRegex(ValueError, "no está grabado en dos pistas"):
            pistas.exportar_peticion(self.p("antes.wav"), esc, {})
        with self.assertRaisesRegex(ValueError, "se está grabando"):
            pistas.exportar_peticion(path, esc, {}, grabando=path)
        with self.assertRaisesRegex(ValueError, "No encuentro la carpeta"):
            pistas.exportar_peticion(path, os.path.join(self.tmp, "no"), {})

    def test_nombres_y_carreras(self):
        x = eco_prueba()
        path = dual_wav(self.p("r.wav"), x[:, 0], x[:, 1])
        esc = self.p("Escritorio")
        os.makedirs(esc)
        viejo = os.path.join(esc, "r (mezclado).wav.part")  # una exportación que no acabó (hace 2 h)
        open(viejo, "wb").close()
        os.utime(viejo, (time.time() - 7200, time.time() - 7200))
        reciente = os.path.join(esc, "r (mezclado 2).wav.part")  # otra en curso ahora mismo
        open(reciente, "wb").close()
        self.assertEqual(pistas.nombre_mezcla(path, esc), viejo[:-5])
        self.assertFalse(os.path.exists(viejo))
        self.assertEqual(pistas.nombre_mezcla(path, esc, 2), os.path.join(esc, "r (mezclado 3).wav"))
        # dos a la vez: la segunda encuentra el .part de la primera y elige otro nombre
        with self.assertRaises(FileExistsError):
            pistas.exportar_mezcla(path, reciente[:-5])
        self.assertTrue(os.path.exists(reciente))  # el de la otra no se toca
        real = pistas.exportar_mezcla
        llamadas = []

        def primera_choca(src, dst, *a, **k):
            llamadas.append(os.path.basename(dst))
            if len(llamadas) == 1:
                raise FileExistsError(dst)
            return real(src, dst, *a, **k)
        with mock.patch.object(pistas, "exportar_mezcla", primera_choca):
            r = pistas.exportar_peticion(path, esc, {"eco": "false"})
        self.assertEqual(llamadas, ["r (mezclado).wav", "r (mezclado 3).wav"])
        self.assertEqual(r["nombre"], "r (mezclado 3).wav")
        with wave.open(r["destino"], "rb") as w:
            y = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768
        q = (np.clip(x, -1, 1) * 32767).astype("<i2").astype(np.float32) / 32768
        np.testing.assert_allclose(y, pistas.mezclar_bloque(q, eco=False), atol=1e-4)  # «false» es no
        self.assertEqual([pistas.si(v) for v in (None, True, False, "false", "0", "no", "true", "1", 0, 1)],
                         [True, True, False, False, False, False, True, True, False, True])

    def test_no_pisa_y_eco_de_la_cabecera(self):
        x = eco_prueba()
        path = dual_wav(self.p("r.wav"), x[:, 0], x[:, 1])
        with open(self.p("ya.wav"), "wb") as f:
            f.write(b"de otro")
        with self.assertRaises(FileExistsError):
            pistas.exportar_mezcla(path, self.p("ya.wav"))
        with open(self.p("ya.wav"), "rb") as f:
            self.assertEqual(f.read(), b"de otro")
        self.assertFalse(os.path.exists(self.p("ya.wav.part")))
        # sin «eco» en la petición, lo de la cabecera: «?» (o 0) no lo quita, 1 sí
        q = (np.clip(x, -1, 1) * 32767).astype("<i2").astype(np.float32) / 32768
        esc = self.p("Escritorio")
        os.makedirs(esc)
        for byte, eco in ((b"?", False), (b"0", False), (b"1", True)):
            with open(path, "r+b") as f:
                f.seek(pistas.eco_off())
                f.write(byte)
            r = pistas.exportar_peticion(path, esc, {})
            with wave.open(r["destino"], "rb") as w:
                y = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768
            np.testing.assert_allclose(y, pistas.mezclar_bloque(q, eco=eco), atol=1e-4, err_msg=str(byte))

    def test_grabando_y_cancelar(self):
        x = eco_prueba()
        path = dual_wav(self.p("r.wav"), x[:, 0], x[:, 1], open_header=True)
        with open(path, "ab") as f:
            f.write(b"\0\0")  # a medias de una muestra
        dst = self.p("m.wav")
        self.assertAlmostEqual(pistas.exportar_mezcla(path, dst), 6.0, places=3)
        with self.assertRaises(InterruptedError):
            pistas.exportar_mezcla(path, self.p("c.wav"), cancelled=lambda: True)
        self.assertEqual(sorted(os.listdir(self.tmp)), ["m.wav", "r.wav"])


class RutaExportarTests(Tmp):
    """POST /api/audio/mezclado (app_grabar.Grabar.audio_mezclado) por el Handler de verdad: al Escritorio, y no la
    que se esta grabando ni un audio de antes."""

    def test_ruta(self):
        import app_grabar
        import server
        from support import patched_paths
        root = self.p("Tenca")
        os.makedirs(os.path.join(root, "Alfa"))
        esc = self.p("Escritorio")
        os.makedirs(esc)
        x = eco_prueba()
        wav = dual_wav(os.path.join(root, "Alfa", "r.wav"), x[:, 0], x[:, 1])
        with open(os.path.join(root, "Alfa", "antes.wav"), "wb") as f:
            f.write(wav_bytes(1.0))
        app = server.App.__new__(server.App)
        app.rec = None
        with patched_paths(ROOT=root), mock.patch.object(app_grabar, "desktop_dir", return_value=esc):
            r = app.audio_mezclado({"path": "Alfa/r.wav", "tu": 1, "demas": 1, "eco": False})
            self.assertEqual(r["nombre"], "r (mezclado).wav")
            self.assertTrue(os.path.isfile(os.path.join(esc, "r (mezclado).wav")))
            with self.assertRaisesRegex(server.ApiError, "no está grabado en dos pistas"):
                app.audio_mezclado({"path": "Alfa/antes.wav"})
            app.rec = types.SimpleNamespace(path=wav, alive=lambda: True)
            with self.assertRaisesRegex(server.ApiError, "se está grabando"):
                app.audio_mezclado({"path": "Alfa/r.wav"})
            fuera = dual_wav(self.p("fuera.wav"), x[:, 0], x[:, 1])  # de dos pistas de verdad, fuera de la raíz
            with self.assertRaises(server.ApiError):
                app.audio_mezclado({"path": "../fuera.wav"})
            self.assertTrue(os.path.isfile(fuera))
            self.assertEqual(sorted(os.listdir(esc)), ["r (mezclado).wav"])  # no se ha exportado
        with open(os.path.join(APP, "api.py"), encoding="utf-8") as f:
            self.assertIn('"/api/audio/mezclado": a.audio_mezclado', f.read())


NODE = shutil.which("node")


@unittest.skipUnless(NODE, "sin node")
class ReproductorTests(Tmp):
    """pistas-worklet.js (el reproductor) en node, con un AudioWorkletProcessor de mentira: lo que sale es
    pistas.mezclar_bloque (lo que exporta) con una ventana de retraso, con y sin quitar el eco."""

    def worklet(self, x, msgs, sr=48000):
        np.save(self.p("x.npy"), x.astype(np.float32))
        raw = self.p("x.f32")
        x.astype("<f4").tofile(raw)
        js = r"""
const fs = require('fs'), vm = require('vm');
let Proc = null;
const ctx = { sampleRate: %d, console, Math, Float32Array,
  AudioWorkletProcessor: class { constructor() { this.port = { postMessage() {}, onmessage: null }; } },
  registerProcessor: (n, c) => { Proc = c; } };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(%s, 'utf8'), ctx);
const p = new Proc();
for (const m of %s) p.port.onmessage({ data: m });
const buf = new Float32Array(fs.readFileSync(%s).buffer.slice(0));
const n = buf.length / 2, out = new Float32Array(n * 2);
for (let i = 0; i < n; i += 128) {
  const k = Math.min(128, n - i), L = new Float32Array(k), R = new Float32Array(k);
  for (let j = 0; j < k; j++) { L[j] = buf[2 * (i + j)]; R[j] = buf[2 * (i + j) + 1]; }
  const o = [new Float32Array(k), new Float32Array(k)];
  p.process([[L, R]], [o]);
  for (let j = 0; j < k; j++) { out[2 * (i + j)] = o[0][j]; out[2 * (i + j) + 1] = o[1][j]; }
}
fs.writeFileSync(%s, Buffer.from(out.buffer));
"""
        js = js % (sr, json.dumps(os.path.join(APP, "static", "pistas-worklet.js")), json.dumps(msgs), json.dumps(raw),
                   json.dumps(self.p("y.f32")))
        with open(self.p("w.js"), "w", encoding="utf-8") as f:
            f.write(js)
        subprocess.run([NODE, self.p("w.js")], check=True, timeout=120)
        return np.fromfile(self.p("y.f32"), "<f4").reshape(-1, 2)

    def test_como_al_exportar(self):
        x = eco_prueba()
        w = int(0.02 * 48000)
        for msg, args in (({"modo": "doble"}, (1.0, 1.0, True)),
                          ({"modo": "doble", "eco": False, "tu": 0.5, "demas": 1.5}, (0.5, 1.5, False)),
                          ({"modo": "doble", "tu": 0}, (0.0, 1.0, True))):
            y = self.worklet(x, [msg])
            np.testing.assert_allclose(y[:, 0], y[:, 1])  # mono en los dos oídos
            ref = pistas.mezclar_bloque(x, *args)
            np.testing.assert_allclose(y[w:, 0], ref[:len(x) - w], atol=2e-3, err_msg=str(msg))

    def test_fuerte_deshace_el_limitador_como_al_exportar(self):
        # canales grabados ya limitados (por encima de 0,8): el reproductor deshace el limitador como mezclar_bloque
        x = pistas.soft_limit(np.clip(eco_prueba() * 9, -3, 3).astype(np.float32))
        self.assertGreater(float(np.abs(x).max()), 0.95)
        w = int(0.02 * 48000)
        y = self.worklet(x, [{"modo": "doble", "eco": False}])
        ref = pistas.mezclar_bloque(x, 1.0, 1.0, False)
        np.testing.assert_allclose(y[w:, 0], ref[:len(x) - w], atol=2e-3)

    def test_normal_pasa_tal_cual(self):
        x = eco_prueba()
        y = self.worklet(x, [{"modo": "normal"}])
        np.testing.assert_allclose(y, x, atol=1e-7)


if __name__ == "__main__":
    unittest.main()
