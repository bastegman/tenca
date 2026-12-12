# -*- coding: utf-8 -*-
"""El aviso «● Grabar» al empezar una llamada de cualquier app (no solo Teams), en Windows y en Mac (8/12/2026):
qué cuenta como llamada en cada sistema, el título del aviso sin reunión («Llamada de Zoom»), su sitio (arriba a la
derecha) y qué script lanza el vigilante en cada sistema. Nunca graba solo: solo abre el aviso. Con dobles; el aviso
nativo de Mac de verdad está en test_mac_aviso.py."""
import os
import sys
import types
import unittest
from unittest import mock

from support import server  # noqa: F401  (support prepara sys.path)

import aviso  # noqa: E402
import calendario  # noqa: E402
import mac_aviso  # noqa: E402
import recording  # noqa: E402
from test_arranque import filetime  # noqa: E402


class MacQueAppTests(unittest.TestCase):
    def test_apps_de_llamada_y_sus_ayudantes(self):
        casos = {"us.zoom.xos": "Zoom", "us.zoom.CptHost": "Zoom", "com.microsoft.teams2": "Teams",
                 "com.microsoft.teams2.helper": "Teams", "com.microsoft.teams": "Teams",
                 "com.cisco.webexmeetingsapp": "Webex", "com.apple.avconferenced": "FaceTime",
                 "com.tinyspeck.slackmacgap.helper": "Slack", "net.whatsapp.WhatsApp": "WhatsApp",
                 "com.google.Chrome.helper": "el navegador", "com.apple.WebKit.GPU": "el navegador",
                 "com.microsoft.edgemac.helper": "el navegador", "org.mozilla.plugincontainer": "el navegador"}
        for bid, app in casos.items():
            self.assertEqual(recording.mac_app_llamada(bid), app, bid)

    def test_lo_que_no_es_una_llamada(self):
        # Tenca (su grabadora es un Python), el dictado, Siri, una app de música; un id que solo empieza igual
        for bid in (None, "", "org.python.python", "com.apple.SpeechRecognitionCore.speechrecognitiond",
                    "com.apple.assistantd", "com.spotify.client", "us.zoom.xosfalso", "com.google.Chromeless"):
            self.assertIsNone(recording.mac_app_llamada(bid), bid)

    def test_scan_salta_los_propios_y_toma_la_primera_llamada(self):
        procesos = [(10, "org.python.python"), (11, "us.zoom.xos"), (12, "com.google.Chrome.helper")]
        self.assertEqual(recording.mac_scan(procesos), "Zoom")
        self.assertEqual(recording.mac_scan(procesos, propios={11}), "el navegador")
        self.assertIsNone(recording.mac_scan([]))
        self.assertIsNone(recording.mac_scan(None))

    def test_mic_meeting_app_en_mac_lee_core_audio_y_no_se_cae(self):
        falso = types.SimpleNamespace(procesos_con_micro=lambda: [(99, "us.zoom.xos")])
        with mock.patch.object(recording.sys, "platform", "darwin"), mock.patch.dict(sys.modules, {"mac_audio": falso}):
            self.assertEqual(recording.mic_meeting_app(), "Zoom")

        def rota():
            raise OSError("macOS 14.0: sin lista de procesos")
        with mock.patch.object(recording.sys, "platform", "darwin"), \
                mock.patch.dict(sys.modules, {"mac_audio": types.SimpleNamespace(procesos_con_micro=rota)}):
            self.assertIsNone(recording.mic_meeting_app())

    def test_la_propiedad_de_core_audio_es_la_de_entrada(self):
        import mac_audio
        self.assertEqual(mac_audio.P_ENTRADA_ACTIVA.to_bytes(4, "big"), b"piri")  # kAudioProcessPropertyIsRunningInput
        self.assertEqual(mac_audio.P_SALIDA_ACTIVA.to_bytes(4, "big"), b"piro")


class WindowsQueAppTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000.0
        recording._mic_logged.clear()
        p = mock.patch.object(recording, "log", lambda m: None)
        p.start()
        self.addCleanup(p.stop)

    def test_mas_apps_de_llamada(self):
        casos = {"5319275A.WhatsAppDesktop_cv1g1gvanyjgm": "WhatsApp",
                 "C:#Users#yo#AppData#Local#Discord#app-1.0.9#Discord.exe": "Discord",
                 "C:#Program Files#BraveSoftware#Brave-Browser#Application#brave.exe": "el navegador",
                 "C:#Users#yo#AppData#Local#GoTo#goto.exe": "GoTo",
                 "C:#Program Files#Cisco Spark#CiscoCollabHost.exe": "Webex"}
        for nombre, app in casos.items():
            recording._mic_logged.clear()
            with mock.patch.object(recording, "running_images", lambda: None):
                self.assertEqual(recording.mic_scan([(nombre, filetime(self.now - 30), 0)], self.now), app, nombre)

    def test_lo_de_antes_sigue_igual(self):
        e = [("MSTeams_8wekyb3d8bbwe", filetime(self.now - 120), 0)]
        self.assertEqual(recording.mic_scan(e, self.now, images={"ms-teams.exe"}), "Teams")
        e = [("Microsoft.WindowsCamera_8wekyb3d8bbwe", filetime(self.now - 5), 0)]
        self.assertIsNone(recording.mic_scan(e, self.now, images={"explorer.exe"}))


class AvisoTextosYSitioTests(unittest.TestCase):
    def test_titulo_sin_reunion(self):
        self.assertEqual(aviso.titulo_llamada("Zoom"), "Llamada de Zoom")
        self.assertEqual(aviso.titulo_llamada("el navegador"), "Llamada en el navegador")
        self.assertEqual(aviso.titulo_llamada(""), "Llamada en curso")
        self.assertEqual(aviso.titulo_llamada(None), "Llamada en curso")

    def test_la_de_llamada_arriba_a_la_derecha_y_las_demas_abajo_en_el_centro(self):
        area = (0, 0, 1920, 1040)  # sin la barra de tareas
        for modo in ("llamada", "siguiente"):
            self.assertEqual(aviso.posicion(modo, area, 380, 84, 1.0), (1920 - 380 - 16, 16))
            x, y = aviso.posicion(modo, area, 570, 126, 1.5)
            self.assertEqual((x + 570, y), (1920 - 24, 24))  # el margen escala con el monitor
        for modo in ("fin", "mensaje", "pregunta"):
            self.assertEqual(aviso.posicion(modo, area, 380, 84, 1.0), ((1920 - 380) // 2, 1040 - 84 - 24))
        # un segundo monitor a la izquierda (coordenadas negativas) y un área estrecha
        self.assertEqual(aviso.posicion("llamada", (-1280, 0, 0, 1000), 380, 84), (-380 - 16, 16))
        self.assertEqual(aviso.posicion("llamada", (0, 0, 300, 600), 380, 84), (0, 16))

    def test_mac_arriba_a_la_derecha_en_coordenadas_de_cocoa(self):
        # visibleFrame de un MacBook: el Dock abajo (74 pt) y la barra de menús arriba
        esperado = (1792 - mac_aviso.ANCHO - 16, 74 + 1016 - mac_aviso.ALTO - 16)
        self.assertEqual(mac_aviso.geometria((0, 74, 1792, 1016)), esperado)

    def test_mac_textos_como_los_de_windows(self):
        a = types.SimpleNamespace(titulo="", app="Zoom", tema="Alfa · General", sub="", siguiente="")
        self.assertEqual(mac_aviso.textos(a), ("Tenca · estás en una llamada", "Llamada de Zoom", "Alfa · General"))
        a = types.SimpleNamespace(titulo="Ya ha empezado «Daily»", app="", tema="", sub="10:00–10:15 · Pulsa Grabar",
                                  siguiente="Daily")
        self.assertEqual(mac_aviso.textos(a), ("Tenca · ya ha empezado", "Ya ha empezado «Daily»",
                                               "10:00–10:15 · Pulsa Grabar"))

    def test_mac_cambiar_o_elegir_como_en_windows(self):
        # «Cambiar» con proyecto; sin él, «Sin proyecto · Elegir»; en «Ya ha empezado «X»», ninguno (aviso.py igual)
        a = types.SimpleNamespace(titulo="", app="Zoom", tema="Alfa · General", sub="", siguiente="")
        self.assertEqual(mac_aviso.enlace(a), "Cambiar")
        a = types.SimpleNamespace(titulo="", app="Zoom", tema="", sub="", siguiente="")
        self.assertEqual((mac_aviso.enlace(a), mac_aviso.textos(a)[2]), ("Elegir", "Sin proyecto"))
        a = types.SimpleNamespace(titulo="", app="", tema="Alfa · General", sub="Ya ha empezado", siguiente="Daily")
        self.assertEqual(mac_aviso.enlace(a), "")

    def test_mac_aviso_fuera_de_mac_sale_sin_ruido(self):
        if sys.platform == "darwin":
            self.skipTest("en Mac abre el aviso de verdad (test_mac_aviso.py)")
        self.assertEqual(mac_aviso.main(["--puerto", "1"]), 2)


class FakeProc:
    spawned = []

    def __init__(self, cmd, **kw):
        self.cmd, self.kw, self.alive = cmd, kw, True
        FakeProc.spawned.append(self)

    def poll(self):
        return None if self.alive else 0

    def terminate(self):
        self.alive = False


class VigiaTests(unittest.TestCase):
    def setUp(self):
        FakeProc.spawned = []
        p = mock.patch.object(calendario.subprocess, "Popen", FakeProc)
        p.start()
        self.addCleanup(p.stop)

    def test_una_vez_por_llamada_con_la_app_y_nunca_graba(self):
        v = calendario.Vigia()
        st = {"rec_aviso": True}
        leer = lambda: {"sugerencia": {}}  # noqa: E731  Zoom, sin Teams ni cita
        self.assertTrue(v.tic("Zoom", False, st, leer, 8765, "/app"))
        cmd = FakeProc.spawned[0].cmd
        self.assertIn("--app=Zoom", cmd)
        self.assertEqual(cmd[cmd.index("--titulo") + 1], "")  # el aviso pone «Llamada de Zoom»
        self.assertFalse(any("auto-grabar" in c for c in cmd))  # nunca graba solo
        self.assertTrue(cmd[1].endswith(calendario.AVISO_SCRIPT))
        for _ in range(3):  # la misma llamada: no sale otra vez
            self.assertFalse(v.tic("Zoom", False, st, leer, 8765, "/app"))
        self.assertEqual(len(FakeProc.spawned), 1)
        self.assertFalse(v.tic(None, False, st, leer, 8765, "/app"))  # cuelga
        self.assertTrue(v.tic("el navegador", False, st, leer, 8765, "/app"))  # otra llamada (Meet): otra vez
        self.assertIn("--app=el navegador", FakeProc.spawned[1].cmd)

    def test_en_mac_el_nativo_y_en_windows_el_de_tk(self):
        self.assertEqual(calendario.AVISO_SCRIPT, "mac_aviso.py" if sys.platform == "darwin" else "aviso.py")
        with mock.patch.object(calendario, "AVISO_SCRIPT", "mac_aviso.py"):
            calendario.Vigia().tic("Zoom", False, {}, lambda: {}, 8765, "/app")
        self.assertEqual(FakeProc.spawned[-1].cmd[1], os.path.join("/app", "mac_aviso.py"))  # \\ en Windows

    def test_mac_aviso_entiende_los_argumentos_que_le_pasa_el_vigilante(self):
        v = calendario.Vigia()
        sug = {"sugerencia": {"name": "Daily", "vocab": "A/V/G.txt", "vocab_label": "A · G"}}
        v.tic("Zoom", False, {"tema": "oscuro", "ocultar_al_compartir": True}, lambda: sug, 8765, "/app")
        a = mac_aviso.argumentos().parse_args(FakeProc.spawned[0].cmd[2:])  # estricto: un argumento de más fallaría
        self.assertEqual((a.puerto, a.titulo, a.nombre, a.vocab, a.tema, a.app, a.segundos, a.aspecto,
                          a.ocultar_captura, a.auto_grabar_ms),
                         (8765, "Daily", "Daily", "A/V/G.txt", "A · G", "Zoom", 20.0, "oscuro", True, 0))


if __name__ == "__main__":
    unittest.main()
