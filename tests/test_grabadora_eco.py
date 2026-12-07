# -*- coding: utf-8 -*-
"""La grabadora real (recorder.py) con un soundcard falso que el test escribe en un directorio temporal: la reunion
sale por dos salidas (la segunda, «espejo» de la primera con 80 ms), el micro lleva su voz y el eco de los altavoces
(0,1 a 30 ms) y la primera salida pierde 300 ms a los 4 s (reabrir el dispositivo). Asi se encontro y se mide el
arreglo del 07/11/2026: sin el, el fichero llevaba la reunion dos veces a 380 ms (80 del espejo + 300 del corte)."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from support import APP, REPO

sys.path.insert(0, os.path.join(REPO, "scripts"))
import medir_eco  # noqa: E402

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_soundcard")  # soundcard.py falso
ESPEJO = "Espejo del driver (igual que Altavoces: no se suma)"
# en macOS (las VM Intel de la CI, con la maquina cargada) la deteccion llega mas tarde: se para cuando el estado dice
# lo medido (listo). En Windows y Linux, a los 13 s como siempre (lo que ademas acota cuanto tarda en quitarse)
MAC = sys.platform == "darwin"
MIN_S = 13.0  # segundos de grabacion como poco: el fichero pasa de los 10 s que se miden
ESTABLE_S = 6.0  # el espejo, sin sumarse al menos esto antes de parar (los ultimos 5 s del fichero, sin la copia)


class GrabadoraConEcoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="chuleta-eco-")
        cls.wav = os.path.join(cls.tmp, "r.wav")
        env = dict(os.environ, PYTHONPATH=FAKE, FAKESC_GAP="4.0-4.3", PYTHONIOENCODING="utf-8")
        p = subprocess.Popen([sys.executable, "-u", os.path.join(APP, "recorder.py"), cls.wav, "--mic", "default",
                              "--sys", "all"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             env=env, cwd=APP)
        # se lee mientras graba, como RecorderProcess: en Windows la tuberia tiene poco bufer y, sin leer, la
        # grabadora se queda parada al escribir su estado (medido en la CI del 07/11/2026: 0,4-1,8 s «perdidos»)
        out, err = [], []
        readers = [threading.Thread(target=lambda f=f, b=b: b.extend(f), daemon=True)
                   for f, b in ((p.stdout, out), (p.stderr, err))]
        for t in readers:
            t.start()

        def estados():
            res = []
            for line in b"".join(out).splitlines():
                try:
                    x = json.loads(line)
                except ValueError:
                    continue
                if isinstance(x, dict) and "mic" in x:
                    res.append(x)
            return res

        def listo():
            """Lo que miden los tests ya se ve en el estado: el espejo sin sumar desde hace ESTABLE_S s de grabacion
            (los ultimos 5 s del fichero, sin la copia) y el eco del micro avisado. Con la maquina cargada (VM Intel
            de macOS de la CI) la deteccion llega mas tarde que en 13 s de reloj, y a veces se suelta y se vuelve a
            ver: se para cuando lleva ESTABLE_S seguidos sin sumarse, no a una hora fija."""
            st = estados()
            if not st or st[-1].get("t", 0) < MIN_S:
                return False
            ult = st[-1]
            if "se oye la reunión por el micro" not in ((ult.get("mic") or {}).get("note") or ""):
                return False
            if not ((ult.get("eco") or {}).get("micro") or {}).get("activa"):
                return False
            desde = None  # «t» desde el que el espejo va sin sumarse, sin interrupcion hasta el ultimo estado
            for x in reversed(st):
                if ESPEJO not in ((x.get("sys") or {}).get("name") or ""):
                    break
                desde = x.get("t", 0)
            return desde is not None and ult.get("t", 0) - desde >= ESTABLE_S

        def basta():
            if MAC:  # VM Intel de macOS de la CI: se espera a ver lo medido estable, con tope
                return listo()
            # Windows y Linux, como siempre: 13 s de grabacion y de reloj (con la grabadora que se pone al dia de
            # golpe, «t» llega a 13 antes de que la deteccion del espejo haya tenido su tiempo: CI de Windows). Asi
            # se sigue exigiendo que el espejo se quite pronto: los ultimos 5 s de ~13 tienen que salir limpios
            st = estados()
            return bool(st) and st[-1].get("t", 0) >= MIN_S and time.monotonic() >= t0 + MIN_S
        # con reloj monotono (un salto de la hora del sistema no lo corta) y con tope de 120 s: si no llega, se para
        # igual y los tests dicen que falta con el log de la grabadora
        t0 = time.monotonic()
        fin = t0 + 120
        while time.monotonic() < fin and not basta() and p.poll() is None:
            time.sleep(0.2)
        cls.listo = listo()
        p.stdin.write(b"stop\n")
        p.stdin.flush()
        p.wait(timeout=60)
        for t in readers:
            t.join(timeout=10)
        cls.rc = p.returncode
        cls.log = b"".join(err).decode("utf-8", "replace")
        lines = [json.loads(l) for l in b"".join(out).decode("utf-8", "replace").splitlines() if l.strip()]
        cls.last = [l for l in lines if "mic" in l][-1]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def ms(self, pattern):
        m = re.search(pattern, self.log)
        self.assertIsNotNone(m, self.log)
        return float(m.group(1))

    def test_detecta_y_lo_dice(self):
        self.assertEqual(self.rc, 0, self.log)
        if MAC:
            self.assertTrue(self.listo, f"en 120 s no se ha visto el espejo quitado {ESTABLE_S} s seguidos; ultimo "
                                        f"estado {self.last}; log:\n{self.log[-3000:]}")
        # los relojes de los dispositivos falsos dan ±2 ms
        self.assertAlmostEqual(self.ms(r"salida duplicada: spk2 = spk1 con (\d+) ms"), 80, delta=2)
        self.assertAlmostEqual(self.ms(r"eco de los altavoces en el micro: copia detectada con (\d+) ms"), 30, delta=2)
        corte = r"cortes de audio recolocados en su sitio \(s\): \{'mic': [\d.]+, 'sys': ([\d.]+)"
        self.assertAlmostEqual(self.ms(corte), 0.3, delta=0.02)
        self.assertIn(ESPEJO, self.last["sys"]["name"], self.log[-3000:])
        self.assertIn("se oye la reunión por el micro (eco de", self.last["mic"]["note"])  # se avisa, no se toca
        self.assertTrue(self.last["eco"]["micro"]["activa"])

    def test_el_fichero_ya_no_lleva_la_copia(self):
        x, dur = medir_eco.read_wav(self.wav)
        self.assertGreater(dur, 10)
        tail = medir_eco.windows(x[-int(5 * 8000):], 5.0)[0]  # los ultimos 5 s, ya detectado todo
        self.assertTrue(tail["parecido"] is None or tail["parecido"] < medir_eco.UMBRAL,
                        f"{tail}; listo={self.listo}; log:\n{self.log[-3000:]}")


if __name__ == "__main__":
    unittest.main()
