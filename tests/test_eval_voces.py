# -*- coding: utf-8 -*-
"""La caché de scripts/eval_voces.py: lo guardado se reutiliza solo con los mismos parámetros en vigor, también el
enlace entre bloques de la app (voices.ENLACE) cuando no se pasa --enlace."""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from support import REPO

sys.path.insert(0, os.path.join(REPO, "scripts"))
import eval_voces  # noqa: E402


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="eval-voces-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.llamadas = []

        def diarize(samples, data, threads=2, **kw):
            self.llamadas.append(kw.get("enlace"))
            return {"tramos": [], "hablantes": {}}
        for p in (mock.patch.object(eval_voces.voices, "diarize", diarize),
                  mock.patch.object(eval_voces.voices, "load_audio_16k", lambda wav: [])):
            p.start()
            self.addCleanup(p.stop)

    def cached(self, **kw):
        return eval_voces.diarize_cached(os.path.join(self.tmp, "r.wav"), self.tmp, os.path.join(self.tmp, "cache"), 1,
                                         umbral_grupos=0.5, **kw)

    def test_otro_enlace_de_la_app_no_reutiliza_lo_guardado(self):
        with mock.patch.object(eval_voces.voices, "ENLACE", 0.55):
            self.cached(enlace=None)
            self.cached(enlace=None)  # el mismo: de la caché
        with mock.patch.object(eval_voces.voices, "ENLACE", 0.6):
            self.cached(enlace=None)  # otro: se vuelve a diarizar
        self.assertEqual(self.llamadas, [0.55, 0.6])

    def test_el_enlace_pedido_manda(self):
        with mock.patch.object(eval_voces.voices, "ENLACE", 0.55):
            self.cached(enlace=0.7)
            self.cached(enlace=None)
        self.assertEqual(self.llamadas, [0.7, 0.55])


if __name__ == "__main__":
    unittest.main()
