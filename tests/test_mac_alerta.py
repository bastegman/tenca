# -*- coding: utf-8 -*-
"""common.alert en Mac: abierta desde Tenca.app (sin Dock ni consola), un fallo al arrancar se ensena con
«display alert» de osascript, con los textos como argumentos (nunca dentro del script); fuera del lanzador, en los
tests o con TENCA_SIN_DIALOGO, solo al log."""
import os
import sys
import unittest
from unittest import mock

import support  # noqa: F401  (prepara sys.path)
import common  # noqa: E402


class AlertaMacTests(unittest.TestCase):
    def correr(self, plataforma, entorno):
        with mock.patch.object(common, "WINDOWS", False), mock.patch.object(sys, "platform", plataforma), \
                mock.patch.dict(os.environ, entorno, clear=False), \
                mock.patch("subprocess.run") as run:
            for k in ("TENCA_LANZADOR", "TENCA_SIN_DIALOGO"):
                if k not in entorno:
                    os.environ.pop(k, None)
            common.alert('Tenca no arranca"; do shell script "x', "El puerto 8765 está ocupado")
        return run

    def test_desde_el_lanzador_lo_ensena_con_los_textos_como_argumentos(self):
        run = self.correr("darwin", {"TENCA_LANZADOR": "1"})
        self.assertEqual(run.call_count, 1)
        args = run.call_args[0][0]
        self.assertEqual(args[0], "/usr/bin/osascript")
        self.assertEqual(args[-2:], ['Tenca no arranca"; do shell script "x', "El puerto 8765 está ocupado"])
        script = " ".join(a for a in args[1:-2] if a != "-e")
        self.assertNotIn("Tenca no arranca", script)  # el texto nunca entra en el script
        self.assertIn("display alert (item 1 of argv)", script)

    def test_sin_lanzador_o_sin_dialogo_o_fuera_de_mac_solo_el_log(self):
        for plataforma, entorno in (("darwin", {}), ("darwin", {"TENCA_LANZADOR": "1", "TENCA_SIN_DIALOGO": "1"}),
                                    ("linux", {"TENCA_LANZADOR": "1"})):
            with self.subTest(plataforma=plataforma, entorno=entorno):
                self.assertEqual(self.correr(plataforma, entorno).call_count, 0)


if __name__ == "__main__":
    unittest.main()
