# -*- coding: utf-8 -*-
"""El tema de Tenca y los avisos flotantes (ronda del 29/11/2026, petición 2: «todos con fondo negro o blanco
dependiendo de las preferencias de configuración»): un ajuste, «tema» («windows» de serie, «claro», «oscuro»), y los
tres avisos (llamada detectada, fin de la llamada y los demás, de notify) lo reciben igual: aviso.py --aspecto."""
import os
import types
import unittest
from unittest import mock

from support import TempTree, server  # noqa: F401  (pone _app en sys.path)
import aviso  # noqa: E402
import calendario  # noqa: E402
import recording  # noqa: E402


def aspecto_de(argv):
    return next((a.split("=", 1)[1] for a in argv if a.startswith("--aspecto=")), None)


class TresAvisosTests(TempTree):
    def lanzados(self, tema):
        """Los argv de los tres avisos con ese tema en Ajustes."""
        st = dict(server.DEFAULT_SETTINGS, tema=tema)
        cmds = []

        def popen(argv, **kw):
            cmds.append(argv)
            p = mock.Mock()
            p.poll.return_value = None
            return p
        # 1. el de la llamada detectada (y el de «Ya ha empezado»: el mismo abrir_aviso)
        v = calendario.Vigia()
        with mock.patch.object(calendario.subprocess, "Popen", popen):
            v.tic("Teams", False, st, lambda: {}, 8765, server.APP_DIR)
        # 2. el del fin de la llamada
        a = server.App.__new__(server.App)
        a.settings = types.SimpleNamespace(get=lambda: st)
        a._lanzar_vigia_fin = lambda p: None
        with mock.patch.object(server, "tk_disponible", lambda: True), \
                mock.patch.object(server.subprocess, "Popen", popen):
            self.assertTrue(a._aviso_fin_abrir("La llamada ha terminado"))
        # 3. los de notify, con lo que la app pone al arrancar o al guardar Ajustes
        recording.AVISO_ASPECTO[0] = server.tema_avisos(st)
        with mock.patch.object(recording, "_TK", [True]), mock.patch.object(recording, "_MENSAJE", [None]), \
                mock.patch.object(recording.subprocess, "Popen", popen):
            self.assertTrue(recording._aviso_de_tenca("■ Grabación parada", "x"))
        return cmds

    def tearDown(self):
        recording.AVISO_ASPECTO[0] = "windows"
        super().tearDown()

    def test_los_tres_leen_la_misma_preferencia(self):
        for tema in ("windows", "claro", "oscuro"):
            cmds = self.lanzados(tema)
            self.assertEqual(len(cmds), 3, tema)
            self.assertTrue(all(c[1].endswith("aviso.py") for c in cmds))
            self.assertEqual([aspecto_de(c) for c in cmds], [tema] * 3, tema)

    def test_lo_que_no_vale_es_como_windows(self):
        self.assertEqual(server.tema_avisos({"tema": "verde"}), "windows")
        self.assertEqual(server.tema_avisos({}), "windows")
        self.assertEqual(server.DEFAULT_SETTINGS["tema"], "windows")

    def test_guardar_el_tema_lo_cambia_tambien_para_notify(self):
        a = server.App.__new__(server.App)
        a.settings = server.Store(os.path.join(self.data_dir, "settings.json"), server.DEFAULT_SETTINGS)
        a.hotkey, a.meeting = mock.Mock(ok=True, error=None), None
        for tema in ("oscuro", "claro", "windows"):
            try:
                a.save_settings({"tema": tema})
            except AttributeError:  # save_settings devuelve /api/config: con esta App a medias puede faltar algo
                pass
            self.assertEqual((a.settings.get()["tema"], recording.AVISO_ASPECTO[0]), (tema, tema))
        try:
            a.save_settings({"tema": "verde"})
        except AttributeError:
            pass
        self.assertEqual(a.settings.get()["tema"], "windows")


class AvisoTemaTests(unittest.TestCase):
    def test_windows_sigue_al_de_las_aplicaciones(self):
        with mock.patch.object(aviso, "WINDOWS", False):
            self.assertEqual(aviso.tema_windows(), "oscuro")  # fuera de Windows, el de siempre
        aviso.usar_tema("claro")
        self.assertEqual(aviso.C["fondo"], aviso.C_CLARO["fondo"])
        aviso.usar_tema("oscuro")
        self.assertEqual(aviso.C["fondo"], aviso.C_OSCURO["fondo"])


if __name__ == "__main__":
    unittest.main()
