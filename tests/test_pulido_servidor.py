# -*- coding: utf-8 -*-
"""Pulido del servidor (backlog P2/P3): claves con la misma máscara, ajustes previstos, explicar errores, subida del
móvil rechazada, grabadora y emparejado de listas. Cada clase, un punto."""
import os
import shutil
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

import numpy as np

from support import TempTree, engines, server  # noqa: F401  (support prepara sys.path)


class MascarasRepetidasTests(unittest.TestCase):
    """Dos claves adicionales que empiezan y acaban igual tienen la misma máscara: al guardar Ajustes (que devuelve
    las máscaras de las guardadas) se fundían en la última. Ahora cada fila vuelve a su clave."""
    K1 = "gsk_aaaaaaaaaa_misma_0000"
    K2 = "gsk_bbbbbbbbbb_misma_0000"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="notas-mascaras-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.app = server.App.__new__(server.App)
        self.app.settings = server.Store(os.path.join(self.tmp, "settings.json"), server.DEFAULT_SETTINGS)
        self.app.config = lambda q: {}
        self.app.settings.update(lambda d: d["cloud"].update(api_key="gsk_main_000000000"))

    def guardadas(self):
        return self.app.settings.get()["cloud"]["extra_keys"]

    def mascaras(self):
        self.app.jobs = types.SimpleNamespace(cloud=engines.CloudEngine(self.tmp), summary_ready=lambda: True)
        self.app.hotkey = types.SimpleNamespace(ok=False, error=None)
        with mock.patch.object(server, "ROOT", self.tmp):
            return server.App.config(self.app, {})["cloud"]["extra_keys_by"]["groq"]

    def test_misma_mascara_no_se_funden(self):
        self.assertEqual(server.masked(self.K1), server.masked(self.K2))
        self.app.save_settings({"cloud": {"extra_keys_by": {"groq": [self.K1, self.K2]}}})
        self.assertEqual(self.guardadas(), [self.K1, self.K2])
        m = self.mascaras()
        self.assertEqual(len(set(m)), 2, m)  # distintas en la interfaz
        self.assertTrue(all("…" in x for x in m))
        # guardar otra cosa de Ajustes reenvía las máscaras: cada una sigue con su clave
        self.app.save_settings({"cloud": {"extra_keys_by": {"groq": m}}})
        self.assertEqual(self.guardadas(), [self.K1, self.K2])
        # una página de antes manda la máscara sin numerar dos veces: tampoco se funden
        mk = server.masked(self.K1)
        self.app.save_settings({"cloud": {"extra_keys_by": {"groq": [mk, mk]}}})
        self.assertEqual(self.guardadas(), [self.K1, self.K2])
        # quitar la primera: se queda la segunda (antes, su máscara no casaba y se perdían las dos)
        self.app.save_settings({"cloud": {"extra_keys_by": {"groq": [m[1]]}}})
        self.assertEqual(self.guardadas(), [self.K2])

    def test_lo_que_dejo_la_version_anterior(self):
        # la versión anterior ya las fundió en disco (la última, dos veces): se enseñan y se conservan sin romperse
        self.app.settings.update(lambda d: d["cloud"].update(extra_keys=[self.K2, self.K2]))
        m = self.mascaras()
        self.assertEqual(len(set(m)), 2, m)
        self.app.save_settings({"cloud": {"extra_keys_by": {"groq": m + ["gsk_nueva_clave_00001111"]}}})
        self.assertEqual(self.guardadas(), [self.K2, self.K2, "gsk_nueva_clave_00001111"])

    def test_una_clave_nueva_repetida_no_se_numera(self):
        self.app.save_settings({"cloud": {"extra_keys_by": {"groq": [self.K1, self.K1]}}})
        self.assertEqual(self.guardadas(), [self.K1, self.K1])


class ExplicarPorDefectoTests(unittest.TestCase):
    """Un error que explicar.py no reconoce salía tal cual («KeyError», una traza de Python…). Si tiene pinta de error
    de programa, la frase es una de las nuestras y el texto técnico se queda en «tecnico»; una frase que ya viene
    hecha (en castellano, de engines o de la app) no se toca."""

    def test_errores_de_programa(self):
        import explicar
        casos = (KeyError("x"), AttributeError("'NoneType' object has no attribute 'get'"), IndexError(),
                 "ConnectionError", "ValueError: invalid literal for int() with base 10: 'a'",
                 "Traceback (most recent call last):\n  File \"x.py\", line 1",
                 "[WinError 32] The process cannot access the file because it is being used by another process",
                 "[Errno 28] No space left on device", "list index out of range")
        for err in casos:
            r = explicar.explicar(err)
            self.assertIn("Algo ha fallado dentro de", r["frase"], err)
            self.assertIn("Ajustes → Ayuda", r["frase"])
            self.assertEqual((r["accion"] or {}).get("tipo"), "diagnostico", err)
            self.assertTrue(r["tecnico"], err)  # el original, para el diagnóstico

    def test_las_frases_hechas_no_se_tocan(self):
        import explicar
        for frase in ("algo raro", "No se ha podido leer el audio: el fichero está vacío.",
                      "La transcripción en la nube está desactivada.", "Prueba cancelada."):
            r = explicar.explicar(frase)
            self.assertEqual(r["frase"], frase)
            self.assertIsNone(r["accion"])


class EmparejadoDeListasTests(unittest.TestCase):
    """A igual puntuación, dos términos de una lista pesan más que el nombre de otra lista de otro proyecto (el
    desempate por el nombre entero es para «Network» frente a «Network team»)."""

    def test_dos_terminos_ganan_al_nombre_de_otra_lista(self):
        import calendario
        listas = [{"id": "Beta/Vocabulario/Network.txt", "project": "Beta", "name": "Network", "terms": []},
                  {"id": "Gamma/Vocabulario/Redes.txt", "project": "Gamma", "name": "Redes",
                   "terms": ["router", "switch"]}]
        for orden in (listas, listas[::-1]):
            self.assertEqual(calendario.suggest({"subject": "Network router switch"}, orden)["vocab"],
                             "Gamma/Vocabulario/Redes.txt")
        # y el nombre entero sigue desempatando entre nombres
        nombres = [{"id": "Beta/Vocabulario/Network team.txt", "project": "Beta", "name": "Network team", "terms": []},
                   {"id": "Gamma/Vocabulario/Network.txt", "project": "Gamma", "name": "Network", "terms": []}]
        self.assertEqual(calendario.suggest({"subject": "Network review"}, nombres)["vocab"],
                         "Gamma/Vocabulario/Network.txt")


class IdiomaDetectadoTests(TempTree):
    """El idioma detectado de una transcripción en la nube por partes era el de la parte que terminaba antes (dependía
    del orden de llegada). Ahora es el que cubre más audio; a igualdad, el de la parte más temprana."""

    def test_el_de_mas_audio_no_el_primero_en_llegar(self):
        cloud = engines.CloudEngine(os.path.join(self.data_dir, "tmp"))
        n, lock = [0], threading.Lock()

        def post(cfg, chunk, lang, prompt, report, stop, about=None):
            with lock:
                n[0] += 1
                primera = n[0] == 1
            if not primera:
                time.sleep(0.3)  # las otras dos partes llegan después
            return {"text": "hola", "language": "english" if primera else "spanish",
                    "segments": [{"start": 0.0, "end": 1.0, "text": "hola"}]}
        y = np.zeros(16000 * 1800, np.int16)
        with mock.patch.object(cloud, "_post", post), mock.patch.object(cloud, "endpoint", lambda *a, **k: None), \
                mock.patch.object(engines, "decode_16k", lambda *a, **k: y.copy()), \
                mock.patch.object(engines, "write_flac", lambda path, data, sr=16000: open(path, "wb").close()):
            _, idioma, _ = cloud.transcribe("x.wav", 1800.0, {"chunk_minutes": 10, "parallel": 3}, None, "", "j1",
                                            lambda **k: None, lambda: False)
        self.assertEqual(n[0], 3)
        self.assertEqual(idioma, "spanish")

    def test_a_igual_audio_el_de_la_parte_mas_temprana(self):
        self.assertEqual(engines.idioma_mayor([(1, "english", 600.0), (0, "spanish", 600.0)]), "spanish")
        self.assertEqual(engines.idioma_mayor([(0, "english", 100.0), (1, "spanish", 600.0)]), "spanish")
        self.assertIsNone(engines.idioma_mayor([]))


class TarjetaDosPestanasTests(unittest.TestCase):
    """«Cambiar» del aviso pide la tarjeta de Grabar; si dos pestañas la ven en el mismo sondeo, solo la primera que la
    atiende (`vista`) recibe abrir: true."""

    def app(self):
        return types.SimpleNamespace(tarjeta_pedida={"seq": 4, "at": time.time()})

    def test_solo_una_la_abre(self):
        a = self.app()
        r1 = server.App.rec_elegir(a, {"vista": 4})
        r2 = server.App.rec_elegir(a, {"vista": 4})
        self.assertEqual((r1["abrir"], r2["abrir"]), (True, False))
        self.assertFalse(server.App.rec_elegir(self.app(), {"vista": 3})["abrir"])  # una petición de antes
        self.assertFalse(server.App.rec_elegir(types.SimpleNamespace(), {"vista": 1})["abrir"])

    def test_a_la_vez(self):
        for _ in range(20):
            a, salida, barrera = self.app(), [], threading.Barrier(4)

            def ver():
                barrera.wait()
                salida.append(server.App.rec_elegir(a, {"vista": 4})["abrir"])
            hilos = [threading.Thread(target=ver) for _ in range(4)]
            for h in hilos:
                h.start()
            for h in hilos:
                h.join(5)
            self.assertEqual(sorted(salida), [False, False, False, True])


if __name__ == "__main__":
    unittest.main()
