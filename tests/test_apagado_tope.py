# -*- coding: utf-8 -*-
"""Apagar termina el proceso en pocos segundos pase lo que pase (lookfeel-e2e «e.apagar_proceso_muere_5s», que fallaba
de vez en cuando: el proceso seguia vivo a los 5 s de escribir «apagado»).

- shutdown(): cerrar la ventana y parar el servidor HTTP tienen un tope cada uno (apagado.SALIDA_TOPE_S): si se quedan
  colgados, el proceso termina igual.
- main(): cuando la ventana se cierra (o el servidor para) porque se apaga, el hilo principal no sale por su cuenta
  (la finalizacion de Python podia tardar y dejar a medias el hilo que llama a os._exit): espera y, si tarda, termina
  el proceso el.
"""
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from unittest import mock

from support import REPO, codigo_del_servidor, server

import apagado  # noqa: E402


class Colgado:
    def __init__(self):
        self.llamado = threading.Event()

    def __call__(self):
        self.llamado.set()
        time.sleep(30)


class TopeTests(unittest.TestCase):
    def apagar(self, win=None, srv=None):
        salida = threading.Event()
        exit_fn = mock.Mock(side_effect=lambda code: salida.set())
        t0 = time.monotonic()
        with mock.patch.object(server.Handler, "app", mock.Mock()), mock.patch.object(server, "SERVER", srv), \
                mock.patch.object(server, "WINDOW", win), mock.patch.object(logging, "shutdown"):
            hilo = threading.Thread(target=server.shutdown, args=("prueba",), kwargs={"exit_fn": exit_fn}, daemon=True)
            hilo.start()
            salida.wait(6)
        return salida.is_set(), time.monotonic() - t0, exit_fn

    def test_una_ventana_que_no_se_cierra_no_impide_salir(self):
        win = mock.Mock()
        win.destroy = Colgado()
        with mock.patch.object(apagado, "log") as log:
            ok, dura, exit_fn = self.apagar(win=win, srv=mock.Mock())
        self.assertTrue(ok, "no ha llegado a os._exit")
        self.assertTrue(win.destroy.llamado.is_set())
        self.assertLess(dura, apagado.SALIDA_TOPE_S + 1.5)
        exit_fn.assert_called_once_with(0)
        lineas = [c.args[0] for c in log.call_args_list]
        # el paso colgado, en el log; y «apagado» al final, justo antes de terminar (revision: si el proceso
        # sigue vivo con esa linea, lo lento es la salida misma)
        self.assertIn("   apagar: cerrar la ventana no ha terminado en 1.5 s; se sigue", lineas)
        self.assertEqual(lineas[-1], "apagado")

    def test_un_servidor_que_no_para_no_impide_salir(self):
        srv = mock.Mock()
        srv.shutdown = Colgado()
        ok, dura, _ = self.apagar(win=mock.Mock(), srv=srv)
        self.assertTrue(ok)
        self.assertLess(dura, apagado.SALIDA_TOPE_S + 1.5)

    def test_los_dos_colgados_como_mucho_dos_topes(self):
        win, srv = mock.Mock(), mock.Mock()
        win.destroy, srv.shutdown = Colgado(), Colgado()
        ok, dura, _ = self.apagar(win=win, srv=srv)
        self.assertTrue(ok)
        self.assertLess(dura, 2 * apagado.SALIDA_TOPE_S + 1.5)
        self.assertLessEqual(2 * apagado.SALIDA_TOPE_S + 0.5, 4.5)  # con el medio segundo de schedule_shutdown, < 5 s

    def test_sin_colgarse_sale_enseguida(self):
        ok, dura, _ = self.apagar(win=mock.Mock(), srv=mock.Mock())
        self.assertTrue(ok)
        self.assertLess(dura, 1.0)

    def test_el_error_de_un_paso_va_al_log_y_se_sigue(self):
        win = mock.Mock()
        win.destroy.side_effect = RuntimeError("x")
        with mock.patch.object(apagado, "log_exc") as le:
            ok, _, _ = self.apagar(win=win, srv=mock.Mock())
        self.assertTrue(ok)
        le.assert_called()


class HiloPrincipalTests(unittest.TestCase):
    def test_esperar_salida_termina_si_tarda(self):
        exit_fn = mock.Mock()
        t0 = time.monotonic()
        apagado.esperar_salida(0.2, exit_fn=exit_fn)
        # el reloj de Windows avanza a saltos de ~15,6 ms: 0,2 s puede medirse como 0,187 (CI windows 3.11)
        self.assertGreaterEqual(time.monotonic() - t0, 0.17)
        exit_fn.assert_called_once_with(0)

    def test_un_apagado_de_prueba_no_marca_el_proceso_y_arrancar_lo_limpia(self):
        with mock.patch.object(server.Handler, "app", None), mock.patch.object(server, "SERVER", None), \
                mock.patch.object(server, "WINDOW", None), mock.patch.object(logging, "shutdown"):
            server.shutdown("prueba", exit_fn=mock.Mock())
        self.assertFalse(apagado.apagando())  # con otro exit_fn (los tests) no es un apagado del proceso
        apagado._APAGANDO.set()
        apagado.arranca()
        self.assertFalse(apagado.apagando())

    def test_main_no_deja_salir_al_hilo_principal_mientras_se_apaga(self):
        src = codigo_del_servidor()
        main = src[src.index("def main():"):]
        self.assertIn("arranca()", main[:main.index("PORT = int(")])
        ventana = main[main.index("if WINDOW.quitting:"):main.index('log("la ventana se ha cerrado sin apagar')]
        self.assertIn("esperar_salida()", ventana)
        self.assertIn("esperar_salida()", main[main.index("srv.serve_forever()\n"):])


class CierreDeConsolaTests(unittest.TestCase):
    """Cerrar la consola de Tenca.bat (modo diagnóstico) apaga en orden, como Ajustes > Apagar: si no, Windows mataba
    el proceso a medias y la sesión siguiente decía «terminó sin apagar». Ctrl+C y lo demás, como siempre."""

    def test_cerrar_la_consola_apaga_en_orden(self):
        apagar = mock.Mock()
        with mock.patch.object(apagado, "log"):
            self.assertTrue(apagado.cierre_de_consola(apagado.CTRL_CLOSE_EVENT, apagar))
        apagar.assert_called_once_with("consola cerrada")

    def test_ctrl_c_y_los_demas_como_siempre(self):
        apagar = mock.Mock()
        for ev in (0, 1, 5, 6):  # Ctrl+C, Ctrl+Pausa, cerrar sesión, apagar (estos dos llegan por la ventana)
            self.assertFalse(apagado.cierre_de_consola(ev, apagar))
        apagar.assert_not_called()

    def test_si_ya_se_apagaba_no_se_apaga_otra_vez(self):
        apagar = mock.Mock()
        apagado._APAGANDO.set()
        self.addCleanup(apagado._APAGANDO.clear)
        with mock.patch.object(apagado.time, "sleep") as dormir:
            self.assertTrue(apagado.cierre_de_consola(apagado.CTRL_CLOSE_EVENT, apagar))
        apagar.assert_not_called()
        dormir.assert_called_once()

    def test_un_error_al_apagar_no_se_escapa(self):
        with mock.patch.object(apagado, "log"), mock.patch.object(apagado, "log_exc") as log_exc:
            self.assertTrue(apagado.cierre_de_consola(apagado.CTRL_CLOSE_EVENT, mock.Mock(side_effect=OSError)))
        log_exc.assert_called_once()

    def test_sin_consola_o_fuera_de_windows_no_se_pone(self):
        if not apagado.WINDOWS:
            self.assertFalse(apagado.poner_cierre_de_consola())
        src = codigo_del_servidor()
        main = src[src.index("def main():"):]
        self.assertIn("poner_cierre_de_consola()", main[:main.index("WINDOW.run()")])


class ProcesoDeVerdadTests(unittest.TestCase):
    """main() en su propio proceso (server.py de verdad, sin ventana): «Apagar» lo termina con código 0 y antes del
    tope total, pasando por serve_forever, shutdown() y esperar_salida() como en la app (los demás, en este proceso)."""

    def test_apagar_termina_el_proceso(self):
        tmp = tempfile.mkdtemp(prefix="tenca-apagar-")
        self.addCleanup(shutil.rmtree, tmp, True)
        root = os.path.join(tmp, "Tenca")
        shutil.copytree(os.path.join(REPO, "_app"), os.path.join(root, "_app"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        datos = os.path.join(tmp, "datos")
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        salida = open(os.path.join(tmp, "salida.log"), "w", encoding="utf-8")
        self.addCleanup(salida.close)
        p = subprocess.Popen([sys.executable, os.path.join(root, "_app", "server.py"), "--port", str(port), "--data",
                              datos, "--no-browser"], cwd=root, stdout=salida, stderr=subprocess.STDOUT,
                             env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        self.addCleanup(lambda: p.poll() is None and p.kill())
        abrir = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
        base, token, fin = f"http://127.0.0.1:{port}", None, time.monotonic() + 90
        while time.monotonic() < fin and p.poll() is None and token is None:
            try:
                with open(os.path.join(datos, "sesion.token"), encoding="utf-8") as f:
                    t = f.read().strip()
                req = urllib.request.Request(base + "/api/ping", headers={"X-Chuleta-Token": t})
                with abrir(req, timeout=5) as r:
                    if json.load(r).get("app") == "audios":
                        token = t
            except (OSError, ValueError):
                time.sleep(0.3)
        self.assertIsNotNone(token, "el servidor no arrancó")
        req = urllib.request.Request(base + "/api/apagar", data=b"{}", method="POST",
                                     headers={"X-Chuleta-Token": token, "X-Audios": "1",
                                              "Content-Type": "application/json"})
        t0 = time.monotonic()
        with abrir(req, timeout=10) as r:
            self.assertEqual(r.status, 200)
        rc = p.wait(apagado.SALIDA_TOTAL_S + 10)
        self.assertEqual(rc, 0)
        self.assertLess(time.monotonic() - t0, apagado.SALIDA_TOTAL_S)
        with open(os.path.join(datos, "server.log"), encoding="utf-8", errors="replace") as f:
            self.assertIn("apagando", f.read())


if __name__ == "__main__":
    unittest.main()
