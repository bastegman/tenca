# -*- coding: utf-8 -*-
"""Mac, lo que quedaba de la ronda M1 para el uso real:

- el micro sin permiso: /api/rec/status lo dice (micro_permiso, solo en Mac, mirado como mucho cada 5 s) y la franja
  del directo avisa ya, con «Abrir Ajustes» (/api/mac/ajustes), en vez de «¿Silenciado…?» al cabo de un minuto;
- «Salir» con trabajos en marcha pregunta en Mac (mac_ventana.pregunta: «display dialog» de osascript con los textos
  como argumentos); sin poder preguntar, sale como antes;
- las rutas de la carpeta de datos en los textos de error (common.ruta_datos): las de Windows fuera de Mac, la de
  verdad en Mac.

La pregunta de verdad (osascript ensena el dialogo y se rinde a los 1 s) solo corre en la CI de macOS: aqui no se
ensena nada en la pantalla de nadie."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import support  # noqa: F401  (prepara sys.path)
import apagado  # noqa: E402
import app_grabar  # noqa: E402
import common  # noqa: E402
import mac_audio  # noqa: E402
import mac_sistema  # noqa: E402
import mac_ventana  # noqa: E402
from common import ApiError  # noqa: E402
from support import STATIC  # noqa: E402
from test_frontend import js_defs  # noqa: E402

CI_MAC = sys.platform == "darwin" and bool(os.environ.get("GITHUB_ACTIONS"))


class RutaDatosTests(unittest.TestCase):
    def test_fuera_de_mac_la_de_windows_como_siempre(self):
        with mock.patch.object(common, "MAC", False):
            self.assertEqual(common.ruta_datos("recorder.log"), "%LOCALAPPDATA%\\AudiosApp\\recorder.log")
            self.assertEqual(common.ruta_datos(), "%LOCALAPPDATA%\\AudiosApp")

    @unittest.skipIf(sys.platform == "win32", "rutas de Mac: hacen falta las de POSIX (os.sep = /)")
    def test_en_mac_la_de_verdad_con_la_casa_abreviada(self):
        casa = os.path.expanduser("~")
        datos = os.path.join(casa, "Library", "Application Support", "Tenca", "datos")
        with mock.patch.object(common, "MAC", True), mock.patch.object(common, "data_dir_default", return_value=datos):
            self.assertEqual(common.ruta_datos("worker-local.log"),
                             "~/Library/Application Support/Tenca/datos/worker-local.log")
        with mock.patch.object(common, "MAC", True), \
                mock.patch.object(common, "data_dir_default", return_value="/Volumes/Otro/datos"):
            self.assertEqual(common.ruta_datos("voces.log"), "/Volumes/Otro/datos/voces.log")
        with mock.patch.object(common, "MAC", True), \
                mock.patch.object(common, "data_dir_default", return_value=casa + "-otra/datos"):
            self.assertFalse(common.ruta_datos().startswith("~"))  # «<casa>-otra» no está dentro de la casa

    def test_ningun_error_lleva_la_ruta_de_windows_escrita(self):
        for f in ("app_grabar.py", "engines.py", "trabajos.py"):
            with open(os.path.join(support.APP, f), encoding="utf-8") as fh:
                src = fh.read()
            self.assertNotIn("(ver %LOCALAPPDATA%", src, f)
            self.assertNotIn("(detalles en %LOCALAPPDATA%", src, f)
            self.assertIn("ruta_datos(", src, f)


class PermisoMicroTests(unittest.TestCase):
    def test_estado_micro_vive_en_mac_sistema_y_mac_audio_lo_reexporta(self):
        self.assertIs(mac_audio.estado_micro, mac_sistema.estado_micro)
        self.assertIs(mac_audio.ESTADOS_MICRO, mac_sistema.ESTADOS_MICRO)

    def test_abrir_ajustes(self):
        with mock.patch.object(mac_sistema.subprocess, "run") as run:
            run.return_value.returncode = 0
            self.assertTrue(mac_sistema.abrir_ajustes("micro"))
            self.assertEqual(run.call_args[0][0],
                             ["/usr/bin/open", "x-apple.systempreferences:com.apple.preference.security?"
                              "Privacy_Microphone"])
            self.assertTrue(mac_sistema.abrir_ajustes("sistema"))
            self.assertTrue(run.call_args[0][0][1].endswith("Privacy_AudioCapture"))
            self.assertFalse(mac_sistema.abrir_ajustes("camara"))  # nada de URLs que no sean las dos
            self.assertEqual(run.call_count, 2)
            run.side_effect = OSError("sin open")
            self.assertFalse(mac_sistema.abrir_ajustes("micro"))

    def grabar(self):
        g = app_grabar.Grabar.__new__(app_grabar.Grabar)
        g.rec = g.monitor = g.meeting = g.parada_auto = g.tarjeta_pedida = None
        g.cortes = mock.Mock(estado=mock.Mock(return_value=[]))
        g._siguiente_pub = lambda: None
        return g

    def test_rec_status_dice_el_permiso_solo_en_mac_y_con_cache(self):
        g = self.grabar()
        with mock.patch.object(app_grabar, "MAC", False), mock.patch.object(mac_sistema, "estado_micro") as em:
            self.assertNotIn("micro_permiso", g.rec_status({}))
            em.assert_not_called()
        g = self.grabar()
        with mock.patch.object(app_grabar, "MAC", True), \
                mock.patch.object(mac_sistema, "estado_micro", return_value="denegado") as em:
            for _ in range(5):
                self.assertEqual(g.rec_status({"ui": 1})["micro_permiso"], "denegado")
            self.assertEqual(em.call_count, 1)  # la interfaz sondea cada 0,3 s: se mira como mucho cada 5 s
            g._micro_cache = (time.monotonic() - g.MICRO_PERMISO_S - 1, "denegado")
            em.return_value = "autorizado"
            self.assertEqual(g.rec_status({})["micro_permiso"], "autorizado")
            self.assertEqual(em.call_count, 2)
        g = self.grabar()
        with mock.patch.object(app_grabar, "MAC", True), \
                mock.patch.object(mac_sistema, "estado_micro", side_effect=RuntimeError("x")):
            self.assertIsNone(g.rec_status({})["micro_permiso"])  # sin saberlo, el aviso de siempre

    def test_mac_ajustes(self):
        g = self.grabar()
        with mock.patch.object(app_grabar, "MAC", False):
            self.assertRaises(ApiError, g.mac_ajustes, {"que": "micro"})
        with mock.patch.object(app_grabar, "MAC", True), \
                mock.patch.object(mac_sistema, "abrir_ajustes", return_value=True) as ab:
            g._micro_cache = (time.monotonic(), "denegado")
            self.assertEqual(g.mac_ajustes({"que": "micro"}), {"ok": True})
            ab.assert_called_once_with("micro")
            self.assertIsNone(g._micro_cache)  # al volver de Ajustes se mira enseguida
            self.assertRaises(ApiError, g.mac_ajustes, {"que": "open /Applications/Calculator.app"})
            ab.return_value = False
            with self.assertRaises(ApiError) as cm:
                g.mac_ajustes({})
            self.assertIn("Privacidad y seguridad", cm.exception.msg)

    def test_la_ruta_existe(self):
        with open(os.path.join(support.APP, "api.py"), encoding="utf-8") as f:
            self.assertIn('"/api/mac/ajustes": a.mac_ajustes', f.read())


@unittest.skipUnless(shutil.which("node"), "node no instalado")
class AvisoMicroTests(unittest.TestCase):
    def avisos(self, rec, mine=True):
        with open(os.path.join(STATIC, "directo.js"), encoding="utf-8") as f:
            defs = js_defs(f.read(), ["directoMinTxt", "directoAvisos"])
        code = ("const APP_NAME = 'Tenca';\n" + defs +
                f"\nconsole.log(JSON.stringify(directoAvisos({json.dumps(rec)}, null, {json.dumps(mine)})));")
        r = subprocess.run(["node", "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_denegado_avisa_ya_con_abrir_ajustes(self):
        a = self.avisos({"micro_permiso": "denegado", "mic": {"db": -100}, "callada": {}})
        self.assertEqual([x["id"] for x in a], ["mic"])
        self.assertEqual(a[0]["texto"], "macOS no deja a Tenca usar el micro")
        self.assertIn("Privacidad y seguridad › Micrófono", a[0]["nota"])
        self.assertIn("vuelve a empezar la grabación", a[0]["nota"])  # la entrada abierta no se reabre sola
        self.assertEqual([(b["act"], b["label"]) for b in a[0]["botones"]], [("mac-ajustes-micro", "Abrir Ajustes")])
        # con la fuente callada también: un solo aviso del micro, el del permiso (no «¿silenciado?»)
        a = self.avisos({"micro_permiso": "denegado", "mic": {"db": -100}, "callada": {"mic": 90}})
        self.assertEqual([x["texto"] for x in a if x["id"] == "mic"], ["macOS no deja a Tenca usar el micro"])
        # grabando sin micro (solo el audio del sistema), el permiso del micro no importa: ningún aviso
        self.assertEqual(self.avisos({"micro_permiso": "denegado", "sys": {"db": -20}, "callada": {}}), [])

    def test_restringido_sin_boton_y_lo_demas_como_siempre(self):
        a = self.avisos({"micro_permiso": "restringido", "mic": {"db": -100}})
        self.assertEqual((a[0]["id"], a[0]["botones"]), ("mic", []))
        self.assertIn("perfil", a[0]["nota"])
        for permiso in ("autorizado", "sin_decidir", None):
            a = self.avisos({"micro_permiso": permiso, "callada": {"mic": 75}})
            self.assertEqual(a[0]["texto"], "El micro no recibe sonido desde hace 1 min")
        self.assertEqual(self.avisos({"micro_permiso": "denegado", "mic": {}}, mine=False), [])  # otra app graba

    def test_el_boton_llama_a_ajustes_y_el_medidor_lo_dice(self):
        with open(os.path.join(STATIC, "directo.js"), encoding="utf-8") as f:
            self.assertIn("api('/api/mac/ajustes', { que: 'micro' })", f.read())
        with open(os.path.join(STATIC, "app.js"), encoding="utf-8") as f:
            self.assertIn("'sin permiso de macOS'", f.read())


class PreguntaSalirTests(unittest.TestCase):
    def pregunta(self, entorno, salida="si", rc=0, **kw):
        run = mock.Mock(return_value=mock.Mock(returncode=rc, stdout=salida + "\n", stderr=""))
        with mock.patch.dict(os.environ, entorno, clear=False):
            for k in ("TENCA_LANZADOR", "TENCA_SIN_DIALOGO"):
                if k not in entorno:
                    os.environ.pop(k, None)
            return mac_ventana.pregunta('Salir de Tenca"; do shell script "x', "Hay 2 trabajos en marcha", run=run,
                                        **kw), run

    def test_desde_el_lanzador_pregunta_con_los_textos_como_argumentos(self):
        icns = os.path.join(support.REPO, "mac", "Tenca.icns")
        with mock.patch.object(mac_ventana, "ICONO", icns):
            r, run = self.pregunta({"TENCA_LANZADOR": "1"})
        self.assertIs(r, True)
        args = run.call_args[0][0]
        self.assertEqual(args[:2], ["/usr/bin/osascript", "-e"])
        self.assertEqual(args[3:7], ['Salir de Tenca"; do shell script "x', "Hay 2 trabajos en marcha", "Sí", "No"])
        self.assertNotIn("Salir de Tenca", args[2])  # el texto nunca entra en el script
        self.assertEqual(args[7], icns)  # el icono de Tenca, si está
        with mock.patch.object(mac_ventana, "ICONO", os.path.join("no", "existe.icns")):
            self.assertEqual(self.pregunta({"TENCA_LANZADOR": "1"})[1].call_args[0][0][7], "")  # si no, sin icono
        self.assertEqual(args[8], str(mac_ventana.PREGUNTA_S))
        self.assertIn("default button n cancel button n", args[2])  # «No» con Intro y con Escape
        self.assertIs(self.pregunta({"TENCA_LANZADOR": "1"}, "no")[0], False)

    def test_con_una_pregunta_abierta_no_se_apila_otra(self):
        self.assertTrue(mac_ventana._PREGUNTA.acquire(blocking=False))
        try:
            r, run = self.pregunta({"TENCA_LANZADOR": "1"})
        finally:
            mac_ventana._PREGUNTA.release()
        self.assertIs(r, False)
        run.assert_not_called()
        self.assertIs(self.pregunta({"TENCA_LANZADOR": "1"})[0], True)  # cerrada la anterior, se pregunta

    def test_sin_poder_preguntar_none(self):
        for entorno in ({}, {"TENCA_LANZADOR": "1", "TENCA_SIN_DIALOGO": "1"}):
            r, run = self.pregunta(entorno)
            self.assertIsNone(r)
            run.assert_not_called()
        self.assertIsNone(self.pregunta({"TENCA_LANZADOR": "1"}, "", rc=1)[0])  # osascript falla
        self.assertIsNone(self.pregunta({"TENCA_LANZADOR": "1"}, "quizá")[0])
        run = mock.Mock(side_effect=subprocess.TimeoutExpired("osascript", 150))
        with mock.patch.dict(os.environ, {"TENCA_LANZADOR": "1"}), mock.patch.object(mac_ventana, "log_exc"):
            os.environ.pop("TENCA_SIN_DIALOGO", None)
            self.assertIsNone(mac_ventana.pregunta("t", "x", run=run))

    def test_ask_yes_no_en_mac_usa_la_pregunta_y_sin_ella_sale(self):
        with mock.patch.object(apagado, "WINDOWS", False), mock.patch.object(common, "MAC", True):
            for r, esperado in ((True, True), (False, False), (None, True)):
                with mock.patch.object(mac_ventana, "pregunta", return_value=r) as p:
                    self.assertIs(apagado.ask_yes_no("Salir de Tenca", "Hay 1 trabajo"), esperado)
                    p.assert_called_once_with("Salir de Tenca", "Hay 1 trabajo")
        with mock.patch.object(apagado, "WINDOWS", False), mock.patch.object(common, "MAC", False), \
                mock.patch.object(mac_ventana, "pregunta") as p:
            self.assertIs(apagado.ask_yes_no("t", "x"), True)  # Linux: como antes
            p.assert_not_called()

    @unittest.skipUnless(CI_MAC, "solo en la CI de macOS: ensena un dialogo de verdad 3 s")
    def test_en_la_ci_el_dialogo_se_ve_delante(self):
        # medida (no rompe): ¿el dialogo de osascript queda delante aunque el clic lo recibiera otro proceso?
        res = {}
        with mock.patch.dict(os.environ, {"TENCA_LANZADOR": "1"}):
            os.environ.pop("TENCA_SIN_DIALOGO", None)
            h = threading.Thread(target=lambda: res.setdefault("r", mac_ventana.pregunta("Salir de Tenca", "Delante",
                                                                                         espera=3)))
            h.start()
            time.sleep(1.5)
            front = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True).stdout.strip()
            info = subprocess.run(["lsappinfo", "info", "-only", "name", front], capture_output=True,
                                  text=True).stdout.strip() if front else ""
            h.join(30)
        sys.stderr.write(f"\nMEDIDA DIALOGO_DELANTE: {info or front or '(nada)'} · respuesta {res.get('r')}\n")
        self.assertIs(res.get("r"), False)

    @unittest.skipUnless(CI_MAC, "solo en la CI de macOS: ensena un dialogo de verdad 1 s")
    def test_en_la_ci_el_dialogo_de_verdad_se_rinde_y_es_no(self):
        icns = os.path.join(support.REPO, "mac", "Tenca.icns")
        for icono in (icns, "/no/existe/Tenca.icns"):  # con el icono de Tenca y, si no está, sin icono
            with self.subTest(icono=icono), mock.patch.object(mac_ventana, "ICONO", icono), \
                    mock.patch.dict(os.environ, {"TENCA_LANZADOR": "1"}):
                os.environ.pop("TENCA_SIN_DIALOGO", None)
                t0 = time.monotonic()
                self.assertIs(mac_ventana.pregunta("Salir de Tenca", "Prueba de la CI", espera=1), False)
                self.assertGreaterEqual(time.monotonic() - t0, 0.9)  # se ha ensenado y se ha rendido


class PruebaAudioTests(unittest.TestCase):
    """mac_prueba_audio.py (la prueba del primer uso que pide comprobar_permisos.sh) con una FuenteSistema falsa, y el
    endpoint que la corre como hijo de Tenca."""

    def correr(self, comportamiento, entorno=None):
        import numpy as np
        import mac_prueba_audio as mpa

        class Falsa(threading.Thread):
            def __init__(self, modo=None, log=None):
                super().__init__(daemon=True)
                self.modo, self.stopping, self.permiso, self.sin_permiso = modo, False, None, False
                self.diag, self.tonos, self.error = None, [], None

            def push(self, d, end=None):
                pass

            def run(self):
                comportamiento(self, np)
                while not self.stopping:
                    time.sleep(0.01)

        falso = mock.Mock(FuenteSistema=Falsa, MODOS=("con_salida", "solo_tap"),
                          taps_disponibles=mock.Mock(return_value=(True, None)),
                          estado_micro=mock.Mock(return_value="autorizado"),
                          salida_predeterminada=mock.Mock(return_value=(1, "uid", "Altavoces del MacBook")))
        datos = tempfile.mkdtemp(prefix="prueba-audio-")
        self.addCleanup(shutil.rmtree, datos, True)

        class Fin(Exception):
            pass

        def salir(rc, motivo=None, d=None):
            mpa.RES.update(rc=rc, motivo=motivo)
            raise Fin
        mpa.RES.clear()
        with mock.patch.dict(sys.modules, {"mac_audio": falso}), mock.patch.object(mpa, "salir", salir), \
                mock.patch.dict(os.environ, entorno or {"TENCA_LANZADOR": "1"}):
            try:
                rc = mpa.main(["--datos", datos, "--segundos", "0.3", "--tope", "30"])
            except Fin:
                rc = mpa.RES["rc"]
        return rc, dict(mpa.RES)

    def test_con_permiso_los_dos_agregados(self):
        def bien(f, np):
            f.permiso = True
            f.tonos = [("inicio", True)]
            f.push(np.full(480, 0.01, dtype="float32"))
        rc, r = self.correr(bien)
        self.assertEqual(rc, 0)
        self.assertTrue(r["agregados"]["con_salida"]["ok"] and r["agregados"]["solo_tap"]["ok"])
        self.assertTrue(r["solo_tap_vale"])
        self.assertIn("solo el tap: llega audio (tono propio visto", r["texto"])
        self.assertEqual(r["micro"], "autorizado")

    def test_solo_tap_que_vuelve_a_la_salida_no_vale_y_sin_permiso_se_dice(self):
        def vuelve(f, np):
            if f.modo == "solo_tap":
                f.modo = "con_salida"
            f.permiso = True
        rc, r = self.correr(vuelve)
        self.assertEqual(rc, 0)
        self.assertTrue(r["agregados"]["con_salida"]["ok"])
        self.assertIn("con la salida: llega audio (audio de lo que suena)", r["texto"])  # sin tono visto: no lo dice
        self.assertFalse(r["solo_tap_vale"])
        self.assertIn("ha vuelto a «con_salida»", r["texto"])

        def sin(f, np):
            f.sin_permiso, f.permiso = True, False
        rc, r = self.correr(sin)
        self.assertEqual(rc, 0)
        self.assertFalse(r["agregados"]["con_salida"]["ok"])
        self.assertIn("con la salida: sin audio (sin permiso)", r["texto"])

    def test_fuera_de_tenca_y_de_la_ci_no_crea_taps(self):
        import mac_prueba_audio as mpa
        with mock.patch.dict(os.environ, {}, clear=False):
            for k in ("TENCA_LANZADOR", "GITHUB_ACTIONS"):
                os.environ.pop(k, None)
            with mock.patch.dict(sys.modules, {"mac_audio": None}):  # si llegara a importarlo, fallaria
                self.assertEqual(mpa.main(["--segundos", "0.1"]), 2)

    def test_el_endpoint_la_corre_como_hijo_y_no_grabando(self):
        g = PermisoMicroTests.grabar(self)
        with mock.patch.object(app_grabar, "MAC", False):
            self.assertRaises(ApiError, g.mac_probar_audio, {})
        with mock.patch.object(app_grabar, "MAC", True):
            g.rec = mock.Mock(alive=mock.Mock(return_value=True))
            with self.assertRaises(ApiError) as cm:
                g.mac_probar_audio({})
            self.assertIn("grabando", cm.exception.msg)
            g.rec = None
            g.PRUEBA_AUDIO.acquire()  # otra prueba en marcha: no se lanza otra
            try:
                with self.assertRaises(ApiError) as cm:
                    g.mac_probar_audio({})
                self.assertIn("en marcha", cm.exception.msg)
            finally:
                g.PRUEBA_AUDIO.release()
            salida = json.dumps({"rc": 0, "texto": "con la salida: llega audio", "solo_tap_vale": False})
            with mock.patch.object(app_grabar.subprocess, "run",
                                   return_value=mock.Mock(stdout="ruido\n" + salida + "\n")) as run:
                self.assertEqual(g.mac_probar_audio({})["texto"], "con la salida: llega audio")
            args = run.call_args[0][0]
            self.assertEqual(args[0], sys.executable)
            self.assertTrue(args[1].endswith("mac_prueba_audio.py"))
            self.assertEqual(args[2:4], ["--datos", app_grabar.DATA_DIR])
            self.assertEqual(run.call_args[1]["timeout"], g.PRUEBA_AUDIO_S)
            with mock.patch.object(app_grabar.subprocess, "run", return_value=mock.Mock(stdout="")):
                self.assertRaises(ApiError, g.mac_probar_audio, {})
            with mock.patch.object(app_grabar.subprocess, "run", side_effect=subprocess.TimeoutExpired("p", 90)):
                self.assertRaises(ApiError, g.mac_probar_audio, {})
        with open(os.path.join(support.APP, "api.py"), encoding="utf-8") as f:
            self.assertIn('"/api/mac/probar-audio": a.mac_probar_audio', f.read())

    def test_con_la_prueba_en_marcha_no_se_empieza_a_grabar(self):
        """El comentario de PRUEBA_AUDIO decia que mientras dura la prueba no se empieza a grabar,
        y rec_start no lo miraba: las dos abrian a la vez el tap del audio del sistema. La continuacion de una
        grabacion cortada no espera; en Windows (sin prueba) nada cambia."""
        g = PermisoMicroTests.grabar(self)
        with mock.patch.object(app_grabar.Grabar, "_rec_start", return_value={"ok": True}) as arranque:
            with mock.patch.object(app_grabar, "MAC", True):
                g.PRUEBA_AUDIO.acquire()
                try:
                    with self.assertRaises(ApiError) as cm:
                        g.rec_start({"mic": "default"})
                    self.assertIn("prueba del audio del sistema", cm.exception.msg)
                    arranque.assert_not_called()
                    self.assertEqual(g.rec_start({}, _cont="c", _de="cortada"), {"ok": True})  # la continuacion
                finally:
                    g.PRUEBA_AUDIO.release()
                self.assertEqual(g.rec_start({"mic": "default"}), {"ok": True})
                self.assertFalse(g.PRUEBA_AUDIO.locked())  # lo suelta al acabar el arranque
            with mock.patch.object(app_grabar, "MAC", False):
                g.PRUEBA_AUDIO.acquire()
                try:
                    self.assertEqual(g.rec_start({"mic": "default"}), {"ok": True})
                finally:
                    g.PRUEBA_AUDIO.release()

    def test_el_readme_dice_lo_que_hace_comprobar_permisos(self):
        """El README decia que la linea «solo lee: no graba ni pide nada», y su paso 5 pide a Tenca
        una prueba del audio del sistema que puede hacer que macOS pregunte."""
        with open(os.path.join(support.REPO, "README.md"), encoding="utf-8") as f:
            readme = f.read()
        i = readme.index("/mac/comprobar_permisos.sh")
        antes = readme[readme.rindex("**Permisos.**", 0, i):i]
        self.assertNotIn("no graba ni pide nada", antes)
        self.assertIn("hace que macOS lo pregunte", antes)

    def test_comprobar_permisos_pide_la_prueba_sin_poner_el_token_en_la_linea(self):
        with open(os.path.join(support.REPO, "mac", "comprobar_permisos.sh"), encoding="utf-8") as f:
            sh = f.read()
        self.assertIn("/api/mac/probar-audio", sh)
        self.assertIn("-H @-", sh)  # el token entra por la entrada estándar de curl
        self.assertNotRegex(sh, r"curl[^\n]*X-Chuleta-Token")
        self.assertNotIn("/usr/bin/python3", sh)  # sin las Command Line Tools pediría instalarlas


@unittest.skipIf(sys.platform == "win32", "en Windows el puerto no se comparte (sin SO_REUSEADDR)")
class PuertoReabrirTests(unittest.TestCase):
    """Salir y volver a abrir enseguida: las conexiones que cerró el servidor quedan en TIME_WAIT (30 s en macOS) y sin
    SO_REUSEADDR el puerto no se podía volver a abrir (la CI de macos-26 lo vio en el humo del instalador). Con él,
    dos servidores a la vez siguen sin poder."""

    def test_reabrir_tras_time_wait_y_nunca_dos_a_la_vez(self):
        import socket
        import api
        import movil
        for clase in (api.Server, movil._Servidor):
            with self.subTest(clase=clase.__name__):
                s = clase(("127.0.0.1", 0), api.Handler)
                port = s.server_address[1]
                c = socket.create_connection(("127.0.0.1", port))
                a, _ = s.socket.accept()
                a.close()  # el servidor cierra primero: su lado queda en TIME_WAIT
                c.recv(1)
                c.close()
                s.server_close()
                t = clase(("127.0.0.1", port), api.Handler)  # sin SO_REUSEADDR: [Errno 48] en macOS
                try:
                    self.assertRaises(OSError, clase, ("127.0.0.1", port), api.Handler)
                finally:
                    t.server_close()


if __name__ == "__main__":
    unittest.main()
