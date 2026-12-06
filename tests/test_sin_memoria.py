# -*- coding: utf-8 -*-
"""«Sin memoria» que no se va (ronda del 29/11/2026, punto 6): lo que se paró por falta de memoria se retoma solo
cuando el PC vuelve a tenerla, sin cerrar y abrir Tenca:
- «Quién habla» que falló con «bad allocation» se vuelve a pedir (como mucho dos veces) en cuanto hay memoria libre;
- la tanda de huellas por rehacer que se dejó tras 1 h sin memoria se retoma pasados 30 min si ya la hay."""
import json
import os
import types
import unittest
from unittest import mock

from support import TempTree, bare_jobs, server  # noqa: F401  (pone _app en sys.path)
import app_voces  # noqa: E402
import trabajos  # noqa: E402


class SinMemoriaTests(unittest.TestCase):
    def test_que_es_sin_memoria(self):
        self.assertTrue(trabajos.sin_memoria(MemoryError()))
        self.assertTrue(trabajos.sin_memoria(RuntimeError("onnxruntime: bad allocation")))
        self.assertFalse(trabajos.sin_memoria(RuntimeError("HTTP 500")))

    def jobs(self):
        j = bare_jobs([])
        j.settings = types.SimpleNamespace(get=lambda: {"voices_enabled": True})
        self.pedidas = []
        j.submit_voices = lambda rel, auto=False: self.pedidas.append(rel)
        return j

    def test_se_reintenta_cuando_hay_memoria_y_no_para_siempre(self):
        j = self.jobs()
        sm = j._sin_memoria()
        sm["pend"].add("r.wav")
        with mock.patch.object(trabajos.carga, "poca_memoria", return_value=True), \
                mock.patch.object(trabajos, "log"):
            self.assertEqual(j.reintentar_sin_memoria(), 0)  # aún sin memoria: espera
        self.assertEqual(self.pedidas, [])
        with mock.patch.object(trabajos.carga, "poca_memoria", return_value=False), \
                mock.patch.object(trabajos, "log"):
            self.assertEqual(j.reintentar_sin_memoria(), 1)
            self.assertEqual(j.reintentar_sin_memoria(), 0)  # ya pedida: no otra vez
        self.assertEqual(self.pedidas, ["r.wav"])
        self.assertEqual(sm["intentos"], {"r.wav": 1})

    def test_la_espera_sobrevive_a_cerrar_tenca(self):
        """La espera del reintento se guarda en DATA_DIR (como resumen_espera.json): al cerrar y abrir Tenca la reunión
        sigue esperando; un reintento pedido y sin terminar al cerrar vuelve a esperar (reverificación de la
        integración del 29/11/2026: si no, con «Borrar al terminar» el audio iba a la papelera sin «Quién habla»)."""
        import os
        import shutil
        import tempfile
        datos = tempfile.mkdtemp(prefix="tenca-sin-memoria-")
        self.addCleanup(shutil.rmtree, datos, ignore_errors=True)
        with mock.patch.object(trabajos, "DATA_DIR", datos), mock.patch.object(trabajos, "log"):
            j = self.jobs()
            j._sin_memoria()["pend"].add("Alfa/r.wav")
            j._sin_memoria_guardar()
            j2 = self.jobs()  # Tenca otra vez
            self.assertEqual(j2._sin_memoria()["pend"], {"Alfa/r.wav"})
            with mock.patch.object(trabajos.carga, "poca_memoria", return_value=False):
                self.assertEqual(j2.reintentar_sin_memoria(), 1)
            j3 = self.jobs()  # cerrada con el reintento pedido y sin terminar: vuelve a esperar
            sm3 = j3._sin_memoria()
            self.assertEqual((sm3["pend"], sm3["intentos"]), ({"Alfa/r.wav"}, {"Alfa/r.wav": 1}))
            self.assertTrue(os.path.isfile(os.path.join(datos, trabajos.SIN_MEMORIA_JSON)))
            # un fichero roto no tumba nada: sin espera
            with open(os.path.join(datos, trabajos.SIN_MEMORIA_JSON), "w", encoding="utf-8") as f:
                f.write("{roto")
            self.assertEqual(self.jobs()._sin_memoria()["pend"], set())

    def test_el_fallo_por_memoria_lo_apunta_y_el_exito_lo_olvida(self):
        src = open(trabajos.__file__, encoding="utf-8").read()
        run = src[src.index("    def _run_voices"):src.index("    def cancel(self, job_id)")]
        self.assertIn("if sin_memoria(e):", run)
        self.assertIn('self._sin_memoria()["intentos"].pop(job.path, None)', run)


class RehacerRendidaTests(unittest.TestCase):
    def app(self):
        a = server.App.__new__(server.App)
        a.rehacer_huellas = mock.Mock()
        return a

    def test_se_retoma_con_memoria_pasado_el_rato(self):
        a = self.app()
        a._rehacer_tanda = {"cpu": 0.0, "cpu_vencida": False, "mem": 3600.0, "rendida": True, "rendida_at": 1000.0}
        lanzados = []
        with mock.patch.object(app_voces, "_ahora", return_value=1000.0 + 60), \
                mock.patch.object(app_voces.carga, "poca_memoria", return_value=False):
            self.assertFalse(a.rehacer_si_toca())  # aún no ha pasado el rato
        with mock.patch.object(app_voces, "_ahora", return_value=1000.0 + app_voces.REHACER_REINTENTO_S + 1), \
                mock.patch.object(app_voces.carga, "poca_memoria", return_value=True):
            self.assertFalse(a.rehacer_si_toca())  # sigue sin memoria
        with mock.patch.object(app_voces, "_ahora", return_value=1000.0 + app_voces.REHACER_REINTENTO_S + 1), \
                mock.patch.object(app_voces.carga, "poca_memoria", return_value=False), \
                mock.patch.object(app_voces.threading, "Thread",
                                  side_effect=lambda **kw: types.SimpleNamespace(start=lambda: lanzados.append(kw))), \
                mock.patch.object(app_voces, "log"):
            self.assertTrue(a.rehacer_si_toca())
        self.assertFalse(a._rehacer_tanda.get("rendida"))
        self.assertEqual(len(lanzados), 1)

    def test_sin_tanda_rendida_nada(self):
        a = self.app()
        self.assertFalse(a.rehacer_si_toca())
        a._rehacer_tanda = {"cpu": 0.0, "cpu_vencida": False, "mem": 0.0}
        self.assertFalse(a.rehacer_si_toca())


if __name__ == "__main__":
    unittest.main()


class SinMemoriaMovidaTests(TempTree):
    """La espera del reintento sigue a la reunión movida o a su carpeta renombrada: con la ruta vieja ni se reintentaba
    (ya no está) ni frenaba «Borrar al terminar» (app_conservar._voces_por_reintentar)."""

    def setUp(self):
        super().setUp()
        from test_carpetas import make_app
        self.wav("Alfa/2026-11-07 10-05-09 - Comité.wav")
        self.write("Alfa/2026-11-07 10-05-09 - Comité.txt", "hola\n")
        os.makedirs(os.path.join(self.root, "Beta"))
        self.rel = "Alfa/2026-11-07 10-05-09 - Comité.wav"
        # el estado que dejó la versión anterior: en disco, con la ruta de entonces y un reintento a medias
        with open(os.path.join(self.data_dir, trabajos.SIN_MEMORIA_JSON), "w", encoding="utf-8") as f:
            json.dump({"pend": [self.rel], "reintentando": [], "intentos": {self.rel: 1, "Otra/x.wav": 2}}, f)
        self.a = make_app(self)

    def tearDown(self):
        server.ALIASES.clear()
        super().tearDown()

    def guardado(self):
        with open(os.path.join(self.data_dir, trabajos.SIN_MEMORIA_JSON), encoding="utf-8") as f:
            return json.load(f)

    def test_mover_la_reunion(self):
        with mock.patch.object(server, "log"):
            new = self.a.move({"path": self.rel, "folder": "Beta"})["path"]
        self.assertEqual(new, "Beta/2026-11-07 10-05-09 - Comité.wav")
        sm = self.a.jobs._sin_memoria()
        self.assertEqual(sm["pend"], {new})
        self.assertEqual(sm["intentos"], {new: 1, "Otra/x.wav": 2})
        self.assertEqual(self.guardado()["pend"], [new])  # al cerrar y abrir Tenca, también
        self.assertTrue(self.a._voces_por_reintentar(new))  # frena el borrado del audio en su sitio nuevo
        self.assertFalse(self.a._voces_por_reintentar(self.rel))

    def test_renombrar_su_carpeta(self):
        with mock.patch.object(server, "log"):
            self.a.rename_folder({"path": "Alfa", "name": "Gamma"})
        new = "Gamma/2026-11-07 10-05-09 - Comité.wav"
        self.assertEqual(self.a.jobs._sin_memoria()["pend"], {new})
        self.assertEqual(self.guardado()["intentos"], {new: 1, "Otra/x.wav": 2})
        self.assertTrue(self.a._voces_por_reintentar(new))

    def test_se_reintenta_con_la_ruta_nueva(self):
        pedidas = []
        self.a.jobs.submit_voices = lambda rel, auto=False: pedidas.append(rel)
        self.a.jobs.voices_on = lambda: True
        with mock.patch.object(server, "log"):
            new = self.a.move({"path": self.rel, "folder": "Beta"})["path"]
        with mock.patch.object(trabajos.carga, "poca_memoria", return_value=False), mock.patch.object(trabajos, "log"):
            self.assertEqual(self.a.jobs.reintentar_sin_memoria(), 1)
        self.assertEqual(pedidas, [new])
