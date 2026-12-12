# -*- coding: utf-8 -*-
"""Secretos de macOS cuando el Llavero falla (_app/mac_secretos.py, voices.py y ajustes.py), con el Llavero falso de
test_mac_sistema (nunca el de verdad). Corren igual en Linux, Windows y Mac.

- Un fallo pasajero del Llavero (bloqueado, aviso denegado) es LlaveroNoDisponible: voces.json no se aparta ni se pisa
  (solo lectura hasta la siguiente carga, salvo «olvidar todas») y la API key cifrada se vuelve a escribir tal cual.
  Una clave que no esta (otro Mac) sigue siendo un fichero ilegible, como antes.
- Dos procesos que guardan su primer secreto a la vez acaban con una sola clave (cerrojo + releer).
- El backend es siempre el del Llavero de macOS, no el que diga la configuracion de keyring.
- Con el Llavero sin contestar al GUARDAR, nada en claro: protect lanza OSError, settings.json
  conserva el secreto de antes (y la interfaz lo dice), voces.json no se escribe con huellas (sin ninguna persona, si:
  no lleva nada personal) y el diagnostico dice «sin guardar». Añadir una clave adicional no borra las que no se
  pudieron leer al arrancar, y volver a pegar una de esas no la duplica.
- La interfaz lo ve: /api/config (secretos_sin_guardar) y su aviso en Ajustes; en Voces, voices_state (sin_guardar),
  su aviso en Ajustes › Voces y el de «Recordar». «Olvidar» una persona que no se puede guardar lo dice y no hace como
  que la ha olvidado.
"""
import base64
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import types
import unittest
from unittest import mock

from support import APP  # noqa: F401 (prepara sys.path y LOCALAPPDATA e importa el servidor)

import ajustes  # noqa: E402
import app_voces  # noqa: E402
import common  # noqa: E402
import diagnostico  # noqa: E402
import engines  # noqa: E402
import mac_secretos  # noqa: E402
import server  # noqa: E402
import voices  # noqa: E402
from support import bare_jobs  # noqa: E402
from test_frontend import js_defs  # noqa: E402  (ayudante, no tests)
from test_frontend import read as estatico  # noqa: E402
from test_mac_sistema import ConLlaveroFalso, LlaveroFalso  # noqa: E402

DEF = {"cloud": {"api_key": "", "extra_keys": []}, "tema": "claro"}


def leer(path):
    with open(path, "rb") as f:
        return f.read()


def node(codigo):
    """Lo que imprime node con ese codigo (las funciones de la interfaz, sacadas tal cual de los .js)."""
    r = subprocess.run(["node", "-e", codigo], capture_output=True, text=True, encoding="utf-8", timeout=30)
    if r.returncode:
        raise AssertionError(r.stderr)
    return r.stdout


@unittest.skipIf(sys.platform == "win32", "simula macOS; en Windows protect va por DPAPI")
class LlaveroTransitorioVocesTests(ConLlaveroFalso):
    def setUp(self):
        super().setUp()
        self.d = tempfile.mkdtemp(prefix="tenca-secretos-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.path = os.path.join(self.d, "voces.json")
        p = mock.patch.object(voices, "log")
        self.log = p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(common, "log")  # el Llavero caido al guardar: lo dice el log
        p.start()
        self.addCleanup(p.stop)
        v = voices.Voices(self.path)
        v.data["personas"] = [{"id": 1, "nombre": "Ana", "huellas": []}]
        v.data["contador"] = 1
        v.save()
        v.save()  # con su .bak
        self.antes, self.bak = leer(self.path), leer(self.path + ".bak")
        self.assertTrue(self.antes.startswith(b"keychain:"))
        mac_secretos.olvidar()  # otro arranque

    def caido(self):
        self.llavero.falla = RuntimeError("errSecInteractionNotAllowed")
        v = voices.Voices(self.path)
        self.assertTrue(v.solo_lectura)
        self.assertIn("LlaveroNoDisponible", v.error)
        self.assertEqual(v.data["personas"], [])
        return v

    def vuelve(self):
        self.llavero.falla = None
        mac_secretos.olvidar()
        return voices.Voices(self.path)

    def test_no_se_aparta_ni_se_pisa_y_vuelve(self):
        v = self.caido()
        self.assertEqual(sorted(os.listdir(self.d)), ["voces.json", "voces.json.bak"])  # sin .ilegible
        pid = v.create("Berta")["id"]
        v.rename(pid, "Bea")
        try:
            v.forget(pid)  # olvidar una creada despues no deja voces.json vacio ni borra las copias
        except KeyError:
            pass
        v.save()
        v.save(backup=False)
        self.assertEqual(leer(self.path), self.antes)
        self.assertEqual(leer(self.path + ".bak"), self.bak)
        self.assertTrue(any("no se guarda" in c.args[0] for c in self.log.call_args_list))
        v2 = self.vuelve()
        self.assertIsNone(v2.error)
        self.assertFalse(v2.solo_lectura)
        self.assertEqual([p["nombre"] for p in v2.data["personas"]], ["Ana"])

    def test_desde_la_copia_tambien(self):
        os.remove(self.path)  # una escritura que se corto: solo queda el .bak
        v = self.caido()
        v.save()
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(leer(self.path + ".bak"), self.bak)
        self.assertEqual([p["nombre"] for p in self.vuelve().data["personas"]], ["Ana"])

    def test_olvidar_todas_si_borra(self):
        v = self.caido()
        v.forget_all()
        self.assertFalse(os.path.exists(self.path + ".bak"))
        self.assertNotIn(b"Ana", leer(self.path))  # sin cifrar, pero sin nada personal (ni huellas ni nombres)
        self.assertEqual(json.loads(leer(self.path))["personas"], [])
        self.assertEqual(self.vuelve().data["personas"], [])

    def test_la_primera_persona_con_el_llavero_caido_no_se_guarda_en_claro(self):
        """Sin voces.json y con el Llavero sin contestar (el aviso «python3 quiere usar…» denegado), crear la
        primera persona escribia sus huellas y su nombre en «plain:base64»."""
        nuevo = os.path.join(self.d, "otro", "voces.json")
        os.makedirs(os.path.dirname(nuevo))
        self.llavero.falla = RuntimeError("errSecAuthFailed")
        v = voices.Voices(nuevo)
        self.assertFalse(v.solo_lectura)
        v.create("Berta")
        self.assertEqual(os.listdir(os.path.dirname(nuevo)), [])  # ni voces.json ni un .tmp
        self.assertIn("LlaveroNoDisponible", v.sin_guardar)
        self.assertEqual([p["nombre"] for p in v.data["personas"]], ["Berta"])  # sigue en memoria
        self.llavero.falla = None
        v.save()  # el Llavero vuelve: se guarda cifrado
        self.assertTrue(leer(nuevo).startswith(b"keychain:"))
        self.assertIsNone(v.sin_guardar)

    def test_olvidar_con_el_llavero_caido_no_hace_como_que_olvida(self):
        """Con otras personas en la lista no se puede escribir sin cifrar: la olvidada seguiria en disco y volveria al
        arrancar (y se la volveria a reconocer por la voz). Se queda como estaba y lo dice (NoSeGuarda)."""
        v = voices.Voices(self.path)  # se lee bien
        bea = v.create("Bea")["id"]  # con el Llavero bien: en disco, Ana y Bea
        antes = leer(self.path)
        mac_secretos.olvidar()
        self.llavero.falla = RuntimeError("errSecInteractionNotAllowed")
        with self.assertRaises(voices.NoSeGuarda) as cm:
            v.forget(1)
        self.assertIn("LlaveroNoDisponible", str(cm.exception))
        self.assertEqual([p["nombre"] for p in v.data["personas"]], ["Ana", "Bea"])  # en memoria, como en disco
        self.assertEqual(leer(self.path), antes)
        self.assertEqual(sorted(os.listdir(self.d)), ["voces.json", "voces.json.bak"])  # ni .tmp ni nada en claro
        self.assertIn("LlaveroNoDisponible", v.sin_guardar)
        self.assertEqual([p["nombre"] for p in self.vuelve().data["personas"]], ["Ana", "Bea"])
        v.forget(bea)  # con el Llavero de vuelta, si
        self.assertIsNone(v.sin_guardar)
        self.assertEqual([p["nombre"] for p in self.vuelve().data["personas"]], ["Ana"])

    def test_fusionar_con_el_llavero_caido_no_hace_como_que_fusiona(self):
        """Como olvidar: la fusion no llegaria a disco (la que desaparece volveria al arrancar, y las huellas que se
        lleva la que se queda se perderian). Se queda todo como estaba, en memoria y en disco, y lo dice
        (NoSeGuarda)."""
        v = voices.Voices(self.path)
        bea = v.create("Bea")["id"]
        v.find(bea).update(huellas=[{"fecha": "2026-12-01", "reunion": "x.wav", "modelo": voices.MODEL_ID}],
                           consentimiento="2026-12-01")
        v.save()
        antes, disco = v.personas(), leer(self.path)
        mac_secretos.olvidar()
        self.llavero.falla = RuntimeError("errSecInteractionNotAllowed")
        with self.assertRaises(voices.NoSeGuarda) as cm:
            v.merge(1, bea)
        self.assertIn("LlaveroNoDisponible", str(cm.exception))
        self.assertEqual(v.personas(), antes)  # Ana sin las huellas de Bea, y Bea sigue
        self.assertEqual(leer(self.path), disco)
        self.assertEqual(sorted(os.listdir(self.d)), ["voces.json", "voces.json.bak"])
        self.llavero.falla = None
        self.assertEqual(v.merge(1, bea), bea)  # con el Llavero de vuelta, si
        ana = self.vuelve().personas()
        self.assertEqual([(p["nombre"], len(p["huellas"])) for p in ana], [("Ana", 1)])

    def test_olvidar_a_la_ultima_con_el_llavero_caido_si(self):
        """Sin nadie mas no queda nada personal que cifrar: se olvida de verdad (y no vuelve al arrancar)."""
        v = voices.Voices(self.path)
        mac_secretos.olvidar()
        self.llavero.falla = RuntimeError("errSecInteractionNotAllowed")
        v.forget(1)
        self.assertEqual(json.loads(leer(self.path))["personas"], [])
        self.assertFalse(os.path.exists(self.path + ".bak"))
        self.assertEqual(self.vuelve().data["personas"], [])

    def test_sin_la_clave_se_aparta_como_siempre(self):
        """Otro Mac u otra cuenta (el Llavero contesta, pero sin la clave): no es pasajero, se aparta."""
        with mock.patch.object(mac_secretos, "_keyring", lambda: LlaveroFalso()):
            v = voices.Voices(self.path)
        self.assertFalse(v.solo_lectura)
        self.assertNotIn("LlaveroNoDisponible", v.error)
        self.assertTrue(os.path.exists(self.path + ".ilegible"))


@unittest.skipIf(sys.platform == "win32", "simula macOS; en Windows protect va por DPAPI")
class LlaveroTransitorioAjustesTests(ConLlaveroFalso):
    def setUp(self):
        super().setUp()
        d = tempfile.mkdtemp(prefix="tenca-ajustes-")
        self.addCleanup(shutil.rmtree, d, True)
        self.p = os.path.join(d, "settings.json")
        for p in (mock.patch.object(ajustes, "log"), mock.patch.object(common, "log"),
                  mock.patch.object(common, "SIN_GUARDAR", []), mock.patch.object(common, "EN_CLARO", [])):
            p.start()
            self.addCleanup(p.stop)
        s = ajustes.Store(self.p, DEF)
        s.update(lambda x: x["cloud"].update(api_key="gsk_SECRETA", extra_keys=["gsk_otra"]))
        with open(self.p, encoding="utf-8") as f:
            self.disco = json.load(f)["cloud"]
        self.assertTrue(self.disco["api_key"].startswith("keychain:"))
        mac_secretos.olvidar()

    def recargar(self):
        self.llavero.falla = None
        mac_secretos.olvidar()
        return ajustes.Store(self.p, DEF).get()["cloud"]

    def test_un_cambio_de_ajustes_no_la_pierde(self):
        self.llavero.falla = RuntimeError("errSecAuthFailed")
        s = ajustes.Store(self.p, DEF)
        self.assertEqual(s.get()["cloud"]["api_key"], "")
        self.assertEqual(sorted(s.lost), ["cloud.api_key", "cloud.extra_keys"])
        s.update(lambda x: x.__setitem__("tema", "oscuro"))
        with open(self.p, encoding="utf-8") as f:
            guardado = json.load(f)
        self.assertEqual(guardado["cloud"]["api_key"], self.disco["api_key"])  # lo de disco, tal cual
        self.assertEqual(guardado["cloud"]["extra_keys"], self.disco["extra_keys"])
        self.assertEqual(guardado["tema"], "oscuro")
        c = self.recargar()
        self.assertEqual((c["api_key"], c["extra_keys"]), ("gsk_SECRETA", ["gsk_otra"]))

    def test_si_se_pega_otra_manda_la_nueva(self):
        self.llavero.falla = RuntimeError("errSecAuthFailed")
        s = ajustes.Store(self.p, DEF)
        self.llavero.falla = None  # el Llavero vuelve antes de pegarla
        s.update(lambda x: x["cloud"].__setitem__("api_key", "gsk_NUEVA"))
        s.update(lambda x: x.__setitem__("tema", "oscuro"))
        c = self.recargar()
        self.assertEqual((c["api_key"], c["extra_keys"]), ("gsk_NUEVA", ["gsk_otra"]))

    def en_disco(self):
        with open(self.p, encoding="utf-8") as f:
            texto = f.read()
        self.assertNotIn("plain:", texto)
        self.assertNotIn("gsk_", texto)
        return json.loads(texto)["cloud"]

    def test_pegar_otra_con_el_llavero_caido_conserva_la_de_antes(self):
        """Con el Llavero sin contestar, la clave nueva no va a disco en claro: se queda la de antes, cifrada, y
        sin_guardar_texto lo cuenta (lo que /api/config lleva a la interfaz: AvisoDeAjustesTests). En memoria vale la
        nueva en esta sesion."""
        self.llavero.falla = RuntimeError("errSecAuthFailed")
        s = ajustes.Store(self.p, DEF)
        s.update(lambda x: x["cloud"].__setitem__("api_key", "gsk_NUEVA"))
        self.assertEqual(self.en_disco()["api_key"], self.disco["api_key"])
        self.assertEqual(s.get()["cloud"]["api_key"], "gsk_NUEVA")
        self.assertIn("cloud.api_key", s.sin_guardar)
        self.assertIn("la API key", s.sin_guardar_texto())
        self.assertIn("sin guardar", common.estado_secretos())
        self.assertEqual(common.EN_CLARO, [])
        self.assertEqual(self.recargar()["api_key"], "gsk_SECRETA")

    def test_se_conserva_lo_ultimo_guardado_no_lo_del_arranque(self):
        """Lo de antes es lo ultimo escrito: arranque con la de setUp, se guarda otra con el Llavero bien, el Llavero
        cae y se pega una tercera. En disco tiene que quedar la segunda, no volver a la del arranque."""
        s = ajustes.Store(self.p, DEF)  # se lee bien
        s.update(lambda x: x["cloud"].__setitem__("api_key", "gsk_SEGUNDA"))
        segunda = self.en_disco()["api_key"]
        self.assertNotEqual(segunda, self.disco["api_key"])
        mac_secretos.olvidar()
        self.llavero.falla = RuntimeError("errSecInteractionNotAllowed")
        s.update(lambda x: x["cloud"].__setitem__("api_key", "gsk_TERCERA"))
        self.assertEqual(self.en_disco()["api_key"], segunda)
        self.assertEqual(self.recargar()["api_key"], "gsk_SEGUNDA")

    def test_volver_a_pegar_la_que_no_se_pudo_leer_no_la_duplica(self):
        """El Llavero no contesta al arrancar (la interfaz pide volver a pegar las claves: lost), vuelve, y el usuario
        pega la misma adicional: una sola vez, en disco y en Ajustes."""
        self.llavero.falla = RuntimeError("errSecAuthFailed")
        s = ajustes.Store(self.p, DEF)
        self.assertIn("cloud.extra_keys", s.lost)
        self.llavero.falla = None
        s.update(lambda x: x["cloud"].__setitem__("extra_keys", ["gsk_otra"]))
        self.assertEqual(len(self.en_disco()["extra_keys"]), 1)
        s.update(lambda x: x.__setitem__("tema", "oscuro"))  # ni con otro cambio despues
        self.assertEqual(len(self.en_disco()["extra_keys"]), 1)
        self.assertEqual(self.recargar()["extra_keys"], ["gsk_otra"])

    def test_una_repetida_de_antes_se_ve_una_vez(self):
        """El settings.json que dejaba la version anterior al volver a pegarla: la misma clave adicional dos veces,
        cifrada dos veces. En Ajustes, una; y al guardar, una en disco."""
        with open(self.p, encoding="utf-8") as f:
            data = json.load(f)
        data["cloud"]["extra_keys"] = [self.disco["extra_keys"][0], common.protect("gsk_otra")]
        with open(self.p, "w", encoding="utf-8") as f:
            json.dump(data, f)
        mac_secretos.olvidar()
        s = ajustes.Store(self.p, DEF)
        self.assertEqual(s.get()["cloud"]["extra_keys"], ["gsk_otra"])
        s.update(lambda x: x.__setitem__("tema", "oscuro"))
        self.assertEqual(len(self.en_disco()["extra_keys"]), 1)
        self.assertEqual(self.recargar()["extra_keys"], ["gsk_otra"])

    def test_con_el_llavero_bien_al_abrir_y_caido_al_guardar(self):
        s = ajustes.Store(self.p, DEF)  # se lee bien (la clave queda en memoria)
        mac_secretos.olvidar()
        self.llavero.falla = RuntimeError("errSecInteractionNotAllowed")
        s.update(lambda x: x["cloud"].update(api_key="gsk_NUEVA", extra_keys=["gsk_otra", "gsk_mas"]))
        c = self.en_disco()
        self.assertEqual((c["api_key"], c["extra_keys"]), (self.disco["api_key"], self.disco["extra_keys"]))
        self.assertEqual(sorted(s.sin_guardar), ["cloud.api_key", "cloud.extra_keys"])
        self.llavero.falla = None  # vuelve: el siguiente guardado ya lo cifra, y deja de avisarse
        s.update(lambda x: x.__setitem__("tema", "oscuro"))
        self.assertEqual(s.sin_guardar, {})
        self.assertIsNone(s.sin_guardar_texto())
        c = self.recargar()
        self.assertEqual((c["api_key"], c["extra_keys"]), ("gsk_NUEVA", ["gsk_otra", "gsk_mas"]))

    def test_anadir_una_clave_adicional_no_borra_las_de_antes(self):
        """Las adicionales que no se pudieron leer al arrancar se quedaban en memoria como [] y, al añadir una,
        se escribia solo la nueva: las de antes se perdian. Ahora siguen, cifradas, y se leen en el proximo arranque."""
        self.llavero.falla = RuntimeError("errSecAuthFailed")
        s = ajustes.Store(self.p, DEF)
        self.assertEqual(s.get()["cloud"]["extra_keys"], [])
        s.update(lambda x: x["cloud"].__setitem__("extra_keys", ["gsk_tercera"]))  # el Llavero sigue sin contestar
        self.assertEqual(self.en_disco()["extra_keys"], self.disco["extra_keys"])
        self.llavero.falla = None  # vuelve en la misma sesion
        s.update(lambda x: x["cloud"].__setitem__("extra_keys", ["gsk_tercera", "gsk_cuarta"]))
        self.assertEqual(len(self.en_disco()["extra_keys"]), 3)
        s.update(lambda x: x.__setitem__("tema", "oscuro"))  # otro cambio no las vuelve a perder
        self.assertEqual(self.recargar()["extra_keys"], ["gsk_otra", "gsk_tercera", "gsk_cuarta"])

    def test_vaciar_la_que_no_se_pudo_leer_la_borra(self):
        """Arranque con el Llavero sin contestar: la API key queda "" en memoria y, mientras no se toque, se conserva
        la de disco. Vaciarla («clear_key») tambien es tocarla, aunque en memoria ya fuera "": al recargar ya no esta,
        con el Llavero de vuelta o sin el. Un cambio de otra cosa, en cambio, la sigue conservando."""
        original = leer(self.p)
        for vuelve in (True, False):
            with self.subTest(vuelve=vuelve):
                with open(self.p, "wb") as f:
                    f.write(original)
                mac_secretos.olvidar()
                self.llavero.falla = RuntimeError("errSecAuthFailed")
                s = ajustes.Store(self.p, DEF)
                if vuelve:
                    self.llavero.falla = None
                s.update(lambda x: x.__setitem__("tema", "oscuro"))  # sin tocarla: se conserva
                self.assertEqual(self.en_disco()["api_key"], self.disco["api_key"])
                s.update(lambda x: x["cloud"].__setitem__("api_key", ""))  # lo que hace «clear_key»
                self.assertEqual(self.en_disco()["api_key"], "")
                s.update(lambda x: x.__setitem__("tema", "claro"))  # y no vuelve con el siguiente cambio
                self.assertEqual(self.en_disco()["api_key"], "")
                self.assertEqual(s.sin_guardar, {})
                c = self.recargar()
                self.assertEqual((c["api_key"], c["extra_keys"]), ("", ["gsk_otra"]))

    def test_pegada_con_el_llavero_caido_se_guarda_cuando_vuelve(self):
        """Pegada con el Llavero sin contestar desde el arranque: cuenta como tocada tambien en los cambios siguientes,
        asi que, cuando el Llavero vuelve, el siguiente guardado la cifra (no vuelve a escribir la del arranque)."""
        self.llavero.falla = RuntimeError("errSecAuthFailed")
        s = ajustes.Store(self.p, DEF)
        s.update(lambda x: x["cloud"].__setitem__("api_key", "gsk_NUEVA"))
        s.update(lambda x: x.__setitem__("tema", "oscuro"))
        self.assertEqual(self.en_disco()["api_key"], self.disco["api_key"])
        self.llavero.falla = None
        s.update(lambda x: x.__setitem__("tema", "claro"))
        self.assertEqual(s.sin_guardar, {})
        self.assertEqual(self.recargar()["api_key"], "gsk_NUEVA")

    def test_vaciar_con_update_de_varias_claves_tambien(self):
        """Lo mismo si se escribe con dict.update (no pasa por __setitem__ del diccionario)."""
        self.llavero.falla = RuntimeError("errSecAuthFailed")
        s = ajustes.Store(self.p, DEF)
        self.llavero.falla = None
        s.update(lambda x: x["cloud"].update(api_key="", provider="groq"))
        self.assertEqual(self.recargar()["api_key"], "")

    def test_windows_y_lo_ilegible_siguen_igual(self):
        """Un error que no es del Llavero (DPAPI, otra clave): "" como siempre, nada que conservar."""
        self.assertFalse(common.secreto_no_disponible(OSError("DPAPI: CryptUnprotectData fallo (13)")))
        with mock.patch.object(mac_secretos, "_keyring", lambda: LlaveroFalso()):
            s = ajustes.Store(self.p, DEF)
        self.assertEqual(s._cifrados, {})
        s.update(lambda x: x.__setitem__("tema", "oscuro"))
        self.assertEqual(self.recargar()["api_key"], "")


def en_claro(texto):
    """Como guardaban los secretos las versiones de Mac anteriores al Llavero: «plain:<base64>»."""
    return "plain:" + base64.b64encode(texto.encode("utf-8")).decode("ascii")


@unittest.skipIf(sys.platform == "win32", "simula macOS; en Windows protect va por DPAPI")
class EnClaroDeAntesTests(ConLlaveroFalso):
    """settings.json y voces.json con «plain:» de una version de Mac anterior al Llavero: al arrancar, si el Llavero
    contesta, se cifran sin que haya que tocar nada (tambien la copia .bak de voces.json). Si no contesta, se dejan
    como estan, sin avisos de «sin guardar» (no se ha cambiado nada), y el primer guardado en que conteste los cifra."""

    def setUp(self):
        super().setUp()
        self.d = tempfile.mkdtemp(prefix="tenca-en-claro-")
        self.addCleanup(shutil.rmtree, self.d, True)
        for p in (mock.patch.object(ajustes, "log"), mock.patch.object(common, "log"), mock.patch.object(voices, "log"),
                  mock.patch.object(common, "SIN_GUARDAR", []), mock.patch.object(common, "EN_CLARO", [])):
            p.start()
            self.addCleanup(p.stop)
        self.p = os.path.join(self.d, "settings.json")
        with open(self.p, "w", encoding="utf-8") as f:
            json.dump({"cloud": {"api_key": en_claro("gsk_VIEJA"), "extra_keys": [en_claro("gsk_otra"), "gsk_suelta"]},
                       "tema": "oscuro"}, f)
        self.v = os.path.join(self.d, "voces.json")
        datos = dict(voices.Voices.EMPTY, contador=1, personas=[{"id": 1, "nombre": "Ana", "huellas": []}])
        for ruta in (self.v, self.v + ".bak"):
            with open(ruta, "w", encoding="utf-8") as f:
                f.write(en_claro(json.dumps(datos)))

    def cloud(self):
        mac_secretos.olvidar()
        return ajustes.Store(self.p, DEF).get()["cloud"]

    def test_ajustes_se_cifran_al_arrancar(self):
        s = ajustes.Store(self.p, DEF)
        texto = leer(self.p).decode("utf-8")
        self.assertNotIn("plain:", texto)
        self.assertNotIn("gsk_", texto)
        disco = json.loads(texto)
        self.assertTrue(disco["cloud"]["api_key"].startswith("keychain:"))
        self.assertTrue(all(k.startswith("keychain:") for k in disco["cloud"]["extra_keys"]))
        self.assertEqual(disco["tema"], "oscuro")
        self.assertEqual((s.sin_guardar, s.lost), ({}, []))
        c = self.cloud()
        self.assertEqual((c["api_key"], c["extra_keys"]), ("gsk_VIEJA", ["gsk_otra", "gsk_suelta"]))

    def test_ajustes_con_el_llavero_caido_se_dejan_y_se_cifran_al_volver(self):
        antes = leer(self.p)
        self.llavero.falla = RuntimeError("errSecInteractionNotAllowed")
        s = ajustes.Store(self.p, DEF)
        self.assertEqual(leer(self.p), antes)
        self.assertEqual(s.get()["cloud"]["api_key"], "gsk_VIEJA")  # en claro se lee sin el Llavero
        self.assertEqual((s.sin_guardar, common.SIN_GUARDAR), ({}, []))  # nada que avisar: no se ha cambiado nada
        self.llavero.falla = None
        s.update(lambda x: x.__setitem__("tema", "claro"))
        self.assertNotIn("plain:", leer(self.p).decode("utf-8"))
        self.assertEqual(self.cloud()["api_key"], "gsk_VIEJA")

    def test_ajustes_con_un_llavero_que_lee_pero_no_deja_guardar(self):
        """El Llavero contesta (aun sin la clave de la app) pero no deja crearla: se quedan como estaban, sin aviso de
        «sin guardar» (no se ha cambiado nada) y sin un log que diga que quedan cifradas."""
        antes = json.loads(leer(self.p))["cloud"]
        llavero = self.llavero

        class SoloLee:
            def get_password(self, servicio, cuenta):
                return llavero.get_password(servicio, cuenta)

            def set_password(self, servicio, cuenta, valor):
                raise RuntimeError("errSecInteractionNotAllowed")
        with mock.patch.object(mac_secretos, "_keyring", lambda: SoloLee()):
            s = ajustes.Store(self.p, DEF)
        disco = json.loads(leer(self.p))["cloud"]
        self.assertEqual({k: disco[k] for k in antes}, antes)  # en disco, lo de antes
        self.assertEqual((s.sin_guardar, s.sin_guardar_texto(), common.SIN_GUARDAR), ({}, None, []))
        logs = " | ".join(str(c.args[0]) for c in ajustes.log.call_args_list)
        self.assertNotIn("quedan cifradas", logs)
        self.assertIn("no se pudieron cifrar", logs)
        self.assertEqual(s.get()["cloud"]["api_key"], "gsk_VIEJA")
        s.update(lambda x: x.__setitem__("tema", "claro"))  # con el Llavero bien, el primer guardado las cifra
        self.assertNotIn("plain:", leer(self.p).decode("utf-8"))
        self.assertEqual(self.cloud()["api_key"], "gsk_VIEJA")

    def test_una_clave_de_windows_no_se_pisa_al_arrancar(self):
        """Un settings.json traído de Windows: las claves «dpapi:» no se leen en el Mac, pero cifrar al arrancar las
        que estaban en claro no las pisa con "" (no se ha tocado nada); las que estaban en claro, sí se cifran."""
        with open(self.p, "w", encoding="utf-8") as f:
            json.dump({"cloud": {"api_key": "dpapi:QUJD", "extra_keys": [en_claro("gsk_otra"), "dpapi:REVG"]},
                       "tema": "oscuro"}, f)
        s = ajustes.Store(self.p, DEF)
        disco = json.loads(leer(self.p))["cloud"]
        self.assertEqual(disco["api_key"], "dpapi:QUJD")
        self.assertEqual(disco["extra_keys"][0], "dpapi:REVG")
        self.assertEqual(len(disco["extra_keys"]), 2)
        self.assertTrue(disco["extra_keys"][1].startswith("keychain:"))
        self.assertNotIn("plain:", leer(self.p).decode("utf-8"))
        self.assertEqual(sorted(s.lost), ["cloud.api_key", "cloud.extra_keys"])  # la interfaz pide pegarlas
        self.assertEqual((s.get()["cloud"]["api_key"], s.get()["cloud"]["extra_keys"]), ("", ["gsk_otra"]))
        self.assertEqual(self.cloud()["extra_keys"], ["gsk_otra"])

    def test_ya_cifrados_no_se_reescriben(self):
        ajustes.Store(self.p, DEF)  # los cifra
        os.utime(self.p, (1, 1))
        self.cloud()
        self.assertEqual(os.stat(self.p).st_mtime, 1)

    def test_voces_se_cifra_al_arrancar_con_su_copia(self):
        v = voices.Voices(self.v)
        self.assertEqual([p["nombre"] for p in v.data["personas"]], ["Ana"])
        self.assertIsNone(v.sin_guardar)
        for ruta in (self.v, self.v + ".bak"):
            self.assertTrue(leer(ruta).startswith(b"keychain:"), ruta)
        mac_secretos.olvidar()
        self.assertEqual([p["nombre"] for p in voices.Voices(self.v).data["personas"]], ["Ana"])

    def test_voces_ya_cifradas_no_se_reescriben(self):
        """Abrir un voces.json ya cifrado no lo vuelve a guardar: ni lo reescribe ni pisa su copia .bak (que es la
        del estado anterior)."""
        voices.Voices(self.v)  # lo cifra, con su copia
        antes = (leer(self.v), leer(self.v + ".bak"))
        for ruta in (self.v, self.v + ".bak"):
            os.utime(ruta, (1, 1))
        mac_secretos.olvidar()  # otro arranque
        self.assertEqual([p["nombre"] for p in voices.Voices(self.v).data["personas"]], ["Ana"])
        self.assertEqual((leer(self.v), leer(self.v + ".bak")), antes)
        self.assertEqual([os.stat(r).st_mtime for r in (self.v, self.v + ".bak")], [1, 1])

    def test_voces_con_el_llavero_caido_se_deja_y_se_cifra_al_volver(self):
        antes = leer(self.v)
        self.llavero.falla = RuntimeError("errSecInteractionNotAllowed")
        v = voices.Voices(self.v)
        self.assertEqual(leer(self.v), antes)
        self.assertEqual([p["nombre"] for p in v.data["personas"]], ["Ana"])
        self.assertEqual((v.sin_guardar, v.solo_lectura), (None, None))  # nada que avisar
        self.llavero.falla = None
        v.rename(1, "Ana María")
        self.assertTrue(leer(self.v).startswith(b"keychain:"))

    def test_fuera_del_mac_de_verdad_no_cambia_nada(self):
        """Windows y Linux (y los tests aislados, con LOCALAPPDATA): protect no usa el Llavero; nada se reescribe al
        arrancar."""
        antes = (leer(self.p), leer(self.v), leer(self.v + ".bak"))
        for parche in (mock.patch.object(common, "MAC", False),
                       mock.patch.dict(os.environ, {"LOCALAPPDATA": self.d})):
            with self.subTest(parche=parche), parche:
                ajustes.Store(self.p, DEF)
                voices.Voices(self.v)
                self.assertEqual((leer(self.p), leer(self.v), leer(self.v + ".bak")), antes)


@unittest.skipIf(sys.platform == "win32", "simula macOS; en Windows protect va por DPAPI")
class AvisoDeAjustesTests(ConLlaveroFalso):
    """El aviso de Ajustes, sin navegador: lo que lleva /api/config (el handler de verdad, App.config) y la plantilla
    del aviso (sinGuardarHtml de app.js, ejecutada con node)."""

    def setUp(self):
        super().setUp()
        d = tempfile.mkdtemp(prefix="tenca-aviso-")
        self.addCleanup(shutil.rmtree, d, True)
        for p in (mock.patch.object(ajustes, "log"), mock.patch.object(common, "log"),
                  mock.patch.object(common, "SIN_GUARDAR", []), mock.patch.object(common, "EN_CLARO", [])):
            p.start()
            self.addCleanup(p.stop)
        self.st = ajustes.Store(os.path.join(d, "settings.json"), copy.deepcopy(ajustes.DEFAULT_SETTINGS))
        self.st.update(lambda x: x["cloud"].__setitem__("api_key", "gsk_SECRETA"))
        mac_secretos.olvidar()

    def config(self):
        a = server.App.__new__(server.App)
        a.settings = self.st
        a.jobs = bare_jobs([])
        a.jobs.settings = self.st
        a.jobs.cloud = None
        a.hotkey = types.SimpleNamespace(ok=True, error=None)
        with mock.patch.object(engines, "model_cached", lambda m: False):
            return a.config({})

    def test_api_config_lo_lleva_y_deja_de_llevarlo(self):
        self.assertIsNone(self.config()["secretos_sin_guardar"])
        self.llavero.falla = RuntimeError("errSecAuthFailed")
        self.st.update(lambda x: x["cloud"].__setitem__("api_key", "gsk_NUEVA"))
        texto = self.config()["secretos_sin_guardar"]
        self.assertEqual(texto, self.st.sin_guardar_texto())
        self.assertIn("No se ha podido guardar la API key en el Llavero de macOS", texto)
        self.llavero.falla = None  # vuelve: el siguiente guardado la cifra y el aviso se va
        self.st.update(lambda x: x.__setitem__("tema", "oscuro"))
        self.assertIsNone(self.config()["secretos_sin_guardar"])

    @unittest.skipUnless(shutil.which("node"), "node no instalado")
    def test_la_plantilla_del_aviso(self):
        app = estatico("app.js")
        defs = "const I = {info: '[i]'};\n" + js_defs(app, ["esc", "sinGuardarHtml"])
        out = node(defs + "\nconsole.log(JSON.stringify([sinGuardarHtml({secretos_sin_guardar: 'No <b>'}), "
                          "sinGuardarHtml({secretos_sin_guardar: null}), sinGuardarHtml(undefined)]))")
        con, sin, nada = json.loads(out)
        self.assertEqual(con, '<div class="notice" data-sin-guardar>[i]No &lt;b&gt;</div>')
        self.assertEqual((sin, nada), ("", ""))
        # se pinta arriba de Ajustes y, al llegar uno nuevo con /api/config, sale tambien como aviso
        self.assertIn("    ${sinGuardarHtml(S.config)}\n    <section data-secc=\"algrabar\"", app)
        self.assertIn("const sinGuardar = c.secretos_sin_guardar && c.secretos_sin_guardar !== "
                      "S.config?.secretos_sin_guardar;", app)
        self.assertIn("if (sinGuardar) toast(I.info + esc(c.secretos_sin_guardar), 'err', openSettings", app)


@unittest.skipIf(sys.platform == "win32", "simula macOS; en Windows protect va por DPAPI")
class AvisoDeVocesTests(ConLlaveroFalso):
    """Voces con el Llavero sin contestar, desde la interfaz: voices_state y «Recordar» llevan sin_guardar, «Olvidar»
    da un error que lo explica, y voces.js lo pinta (vzSinGuardarHtml, ejecutada con node)."""

    def setUp(self):
        super().setUp()
        self.d = tempfile.mkdtemp(prefix="tenca-aviso-voces-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.path = os.path.join(self.d, "voces.json")
        for p in (mock.patch.object(voices, "log"), mock.patch.object(common, "log"),
                  mock.patch.object(app_voces, "log"), mock.patch.object(voices, "available", lambda: (True, None))):
            p.start()
            self.addCleanup(p.stop)
        v = voices.Voices(self.path)
        self.ana, self.bea = v.create("Ana")["id"], v.create("Bea")["id"]
        mac_secretos.olvidar()  # otro arranque

    def app(self):
        a = app_voces.Voces.__new__(app_voces.Voces)
        a.jobs = types.SimpleNamespace(voices=voices.Voices(self.path), voices_on=lambda: True,
                                       outputs_for_persona=lambda pid: None)
        a.settings = types.SimpleNamespace(get=lambda: {"voices_enabled": True})
        a.voices_dl, a.library = None, types.SimpleNamespace(at=1)
        return a

    def test_con_el_llavero_bien_nada(self):
        a = self.app()
        st = a.voices_state()
        self.assertEqual((st["sin_guardar"], st["store_error"], len(st["personas"])), (None, None, 2))
        self.assertIsNone(a.voices_person({"id": self.bea, "nombre": "Beatriz"})["sin_guardar"])

    def test_caido_al_guardar(self):
        a = self.app()  # se lee bien
        mac_secretos.olvidar()
        self.llavero.falla = RuntimeError("errSecInteractionNotAllowed")
        with self.assertRaises(common.ApiError) as cm:
            a.voices_forget({"id": self.ana})
        self.assertIn("No se ha podido olvidar a esta persona: el Llavero de macOS no contesta", str(cm.exception))
        self.assertIn("Sigue en la lista y se la sigue reconociendo", str(cm.exception))
        st = a.voices_state()
        self.assertEqual(len(st["personas"]), 2)  # la interfaz la sigue enseñando: no se ha olvidado
        self.assertIn("No se han podido guardar los últimos cambios de Voces: el Llavero de macOS no contesta",
                      st["sin_guardar"])
        r = a.voices_person({"id": self.bea, "nombre": "Beatriz"})  # otro cambio: tampoco llega a disco
        self.assertEqual(r["sin_guardar"], st["sin_guardar"])
        self.llavero.falla = None  # vuelve: el siguiente cambio se guarda y el aviso se va
        r = a.voices_person({"id": self.bea, "nombre": "Bea"})
        self.assertIsNone(r["sin_guardar"])
        a.voices_forget({"id": self.ana})
        self.assertIsNone(a.voices_state()["sin_guardar"])
        mac_secretos.olvidar()
        self.assertEqual([p["nombre"] for p in voices.Voices(self.path).data["personas"]], ["Bea"])

    def test_fusionar_caido_al_guardar(self):
        """«Fusionar» con el Llavero sin contestar: un error que lo explica antes de tocar ninguna reunion, y las dos
        personas siguen (en la lista y en disco). Cuando vuelve, si."""
        a = self.app()  # se lee bien
        a.library = types.SimpleNamespace(at=1, flat=[], refresh=lambda max_age=0: None)
        mac_secretos.olvidar()
        self.llavero.falla = RuntimeError("errSecInteractionNotAllowed")
        with self.assertRaises(common.ApiError) as cm:
            a.voices_merge({"id_a": self.ana, "id_b": self.bea})
        self.assertIn("No se ha podido fusionar a estas dos personas: el Llavero de macOS no contesta",
                      str(cm.exception))
        self.assertIn("No se ha cambiado ninguna reunión", str(cm.exception))
        self.assertEqual(len(a.voices_state()["personas"]), 2)
        self.llavero.falla = None
        mac_secretos.olvidar()
        self.assertEqual(len(voices.Voices(self.path).data["personas"]), 2)
        self.assertEqual(len(a.voices_merge({"id_a": self.ana, "id_b": self.bea})["personas"]), 1)
        mac_secretos.olvidar()
        self.assertEqual([p["nombre"] for p in voices.Voices(self.path).data["personas"]], ["Ana"])

    def test_caido_al_abrir(self):
        self.llavero.falla = RuntimeError("errSecInteractionNotAllowed")
        a = self.app()
        st = a.voices_state()
        self.assertIn("No se han podido abrir las personas guardadas: el Llavero de macOS no ha contestado",
                      st["sin_guardar"])
        self.assertIsNone(st["store_error"])  # no es «no se pudo leer y se apartó»: sigue en disco
        pid = a.voices_person({"nombre": "Carla"})["id"]  # creada despues: no esta en disco
        a.voices_forget({"id": pid})  # olvidarla si se aplica (no hay nada en disco que la traiga de vuelta)
        self.assertEqual(a.voices_state()["personas"], [])

    @unittest.skipUnless(shutil.which("node"), "node no instalado")
    def test_voces_js_lo_pinta(self):
        js = estatico("voces.js")
        defs = js_defs(estatico("app.js"), ["esc"]) + "\n" + js_defs(js, ["vzSinGuardarHtml"])
        out = node(defs + "\nconsole.log(JSON.stringify([vzSinGuardarHtml({sin_guardar: 'No <b>'}), "
                          "vzSinGuardarHtml({sin_guardar: null}), vzSinGuardarHtml(undefined)]))")
        con, sin, nada = json.loads(out)
        self.assertEqual(con, '<div class="notice vz-sin-guardar" data-vz-sin-guardar>⚠ No &lt;b&gt;</div>')
        self.assertEqual((sin, nada), ("", ""))
        for s in ("p.innerHTML = `${vzSinGuardarHtml(st)}${ps.length ?",  # arriba de la lista, tambien vacia
                  "if (r?.sin_guardar) return `🗣 ${esc(nombre)}: ⚠ ${esc(r.sin_guardar)}",  # «Recordar»
                  "if (r?.sin_guardar) { toast('⚠ ' + esc(r.sin_guardar), 'err'); poll(); }",  # el nombre
                  "} catch (err) { toast(esc(err.message), 'err'); poll(); }\n  });\n}"):  # «Olvidar» que falla
            self.assertIn(s, js, s)


@unittest.skipIf(sys.platform == "win32", "simula macOS; en Windows protect va por DPAPI")
class MacSecretosTests(ConLlaveroFalso):
    def test_excepciones(self):
        s = common.protect("x")
        raw = base64.b64decode(s[len(mac_secretos.PREFIJO):])
        mac_secretos.olvidar()
        self.llavero.falla = RuntimeError("bloqueado")
        with self.assertRaises(mac_secretos.LlaveroNoDisponible) as cm:
            common.unprotect(s)
        self.assertIsInstance(cm.exception, OSError)
        self.assertTrue(common.secreto_no_disponible(cm.exception))
        self.llavero.falla = None
        with mock.patch.object(mac_secretos, "_aesgcm", mock.Mock(side_effect=ImportError("sin cryptography"))):
            with self.assertRaises(mac_secretos.LlaveroNoDisponible):
                mac_secretos.desproteger(raw)
        with mock.patch.object(mac_secretos, "_keyring", mock.Mock(side_effect=ImportError("sin keyring"))):
            with self.assertRaises(mac_secretos.LlaveroNoDisponible):
                mac_secretos.desproteger(raw)
        mac_secretos.olvidar()
        with mock.patch.object(mac_secretos, "_keyring", lambda: LlaveroFalso()):
            with self.assertRaises(OSError) as cm:
                mac_secretos.desproteger(raw)
        self.assertNotIsInstance(cm.exception, mac_secretos.LlaveroNoDisponible)  # sin la clave: no es pasajero

    def test_otro_proceso_la_crea_mientras_se_espera(self):
        class Otro(LlaveroFalso):  # la crea otro proceso entre la primera lectura y la de dentro del cerrojo
            lecturas = 0

            def get_password(self, s, c):
                self.lecturas += 1
                if self.lecturas == 2:
                    self.guardado[(s, c)] = base64.b64encode(b"o" * 32).decode()
                return super().get_password(s, c)
        kr = Otro()
        self.assertEqual(mac_secretos.clave(crear=True, keyring_mod=kr), b"o" * 32)
        self.assertEqual(kr.escrituras, 0)

    def test_si_otro_la_pisa_vale_la_que_quedo_y_se_cifra_con_ella(self):
        class Pisa(LlaveroFalso):  # otro proceso (sin cerrojo) guarda la suya justo despues de la nuestra
            def set_password(self, s, c, v):
                super().set_password(s, c, v)
                self.guardado[(s, c)] = base64.b64encode(b"p" * 32).decode()
        kr = Pisa()
        self.assertEqual(mac_secretos.clave(crear=True, keyring_mod=kr), b"p" * 32)

        class PisaTarde(LlaveroFalso):  # ... o justo despues de que la leyeramos: proteger cifra otra vez
            lecturas = 0

            def get_password(self, s, c):
                self.lecturas += 1
                if self.lecturas == 4:  # 1-2 antes de escribir, 3 la que quedo, 4 la comprobacion
                    self.guardado[(s, c)] = base64.b64encode(b"t" * 32).decode()
                return super().get_password(s, c)
        mac_secretos.olvidar()
        kr = PisaTarde()
        s = mac_secretos.proteger(b"hola", keyring_mod=kr)
        mac_secretos.olvidar()
        raw = base64.b64decode(s[len(mac_secretos.PREFIJO):])
        self.assertEqual(mac_secretos.desproteger(raw, keyring_mod=kr), b"hola")

    @unittest.skipIf(sys.platform == "win32", "flock: macOS y Linux")
    def test_el_cerrojo_no_espera_siempre(self):
        """Otro proceso parado con el cerrojo (un aviso del Llavero sin contestar): se sigue sin el, con tope."""
        import fcntl
        d = tempfile.mkdtemp(prefix="tenca-cerrojo-")
        self.addCleanup(shutil.rmtree, d, True)
        ruta = os.path.join(d, "c.lock")
        fd = os.open(ruta, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        with mock.patch.object(mac_secretos._Cerrojo, "ESPERA", 0.2):
            t0 = time.monotonic()
            with mac_secretos._Cerrojo(ruta) as c:
                self.assertIsNone(c.fd)
            self.assertLess(time.monotonic() - t0, 5)
            fcntl.flock(fd, fcntl.LOCK_UN)
            with mac_secretos._Cerrojo(ruta) as c:
                self.assertIsNotNone(c.fd)

    @unittest.skipIf(sys.platform == "win32", "flock: macOS y Linux")
    def test_dos_procesos_a_la_vez_una_sola_clave(self):
        """Dos procesos de verdad con un Llavero falso en un fichero cuyo set borra, espera y escribe (como keyring):
        con el cerrojo, los dos cifran con la clave que queda."""
        d = tempfile.mkdtemp(prefix="tenca-carrera-")
        self.addCleanup(shutil.rmtree, d, True)
        guion = os.path.join(d, "p.py")
        with open(guion, "w", encoding="utf-8") as f:
            f.write(textwrap.dedent("""
                import base64, os, sys, time
                sys.path.insert(0, sys.argv[1])
                import mac_secretos
                F = os.path.join(sys.argv[2], "llavero")
                class KR:
                    def get_password(self, s, c):
                        try:
                            with open(F) as f:
                                return f.read() or None
                        except FileNotFoundError:
                            return None
                    def set_password(self, s, c, v):
                        try:
                            os.remove(F)
                        except FileNotFoundError:
                            pass
                        time.sleep(0.2)
                        with open(F + ".tmp" + str(os.getpid()), "w") as f:
                            f.write(v)
                        os.replace(F + ".tmp" + str(os.getpid()), F)
                hasta = time.time() + 20
                while not os.path.exists(os.path.join(sys.argv[2], "ya")) and time.time() < hasta:
                    time.sleep(0.01)
                print(base64.b64encode(mac_secretos.clave(crear=True, keyring_mod=KR())).decode())
            """))
        env = dict(os.environ, TMPDIR=d)
        app = os.path.dirname(os.path.abspath(mac_secretos.__file__))
        procs = [subprocess.Popen([sys.executable, guion, app, d], stdout=subprocess.PIPE, env=env, text=True)
                 for _ in range(2)]
        for p in procs:
            self.addCleanup(p.kill)
        open(os.path.join(d, "ya"), "w").close()
        outs = [p.communicate(timeout=30)[0].strip() for p in procs]
        with open(os.path.join(d, "llavero")) as f:
            quedo = f.read()
        self.assertEqual(outs, [quedo, quedo])


class BackendFijoTests(unittest.TestCase):
    def falso(self, viable=True):
        """Un paquete keyring de mentira: get_keyring() daria el backend «null» de un keyringrc.cfg. Sin viable, la
        priority del backend lanza RuntimeError, como keyring fuera de macOS o sin la API de Security."""
        class Meta(type):
            @property
            def priority(cls):
                if not viable:
                    raise RuntimeError("macOS required")
                return 5

        Keyring = Meta("Keyring", (), {"get_password": lambda self, s, c: "del-llavero-de-macos"})
        kr = types.ModuleType("keyring")
        kr.get_keyring = mock.Mock(side_effect=AssertionError("no se usa la configuracion del usuario"))
        backends = types.ModuleType("keyring.backends")
        mac = types.ModuleType("keyring.backends.macOS")
        mac.Keyring = Keyring
        kr.backends, backends.macOS = backends, mac
        return {"keyring": kr, "keyring.backends": backends, "keyring.backends.macOS": mac}

    def test_siempre_el_del_llavero_de_macos(self):
        with mock.patch.dict(sys.modules, self.falso()):
            k = mac_secretos._keyring()
            self.assertEqual(k.get_password("Tenca", "clave-datos"), "del-llavero-de-macos")
            sys.modules["keyring"].get_keyring.assert_not_called()

    def test_sin_la_api_de_security_es_que_no_hay_llavero(self):
        with mock.patch.dict(sys.modules, self.falso(viable=False)):
            with self.assertRaises(ImportError):
                mac_secretos._keyring()


@unittest.skipIf(sys.platform == "win32", "simula macOS; en Windows protect va por DPAPI")
class DiagnosticoTests(ConLlaveroFalso):
    def test_con_el_llavero_caido_nada_en_claro_y_el_diagnostico_lo_dice(self):
        """Antes protect() devolvia «plain:» si el Llavero no contestaba; en Mac ahora lanza OSError (tambien
        sin keyring ni cryptography: una instalacion rota) y el diagnostico dice que algo quedo sin guardar."""
        with mock.patch.object(common, "EN_CLARO", []), mock.patch.object(common, "SIN_GUARDAR", []):
            self.assertIn("ninguno", common.estado_secretos())
            self.llavero.falla = RuntimeError("bloqueado")
            with mock.patch.object(common, "log"):
                with self.assertRaises(OSError):
                    common.protect("x")
            self.assertEqual(common.EN_CLARO, [])
            self.assertIn("sin guardar", common.estado_secretos())
            self.assertIn("Llavero no disponible (LlaveroNoDisponible)", common.estado_secretos())
            self.llavero.falla = None
            with mock.patch.object(mac_secretos, "_aesgcm", mock.Mock(side_effect=ImportError("cryptography"))):
                with mock.patch.object(common, "log"), self.assertRaises(OSError):
                    common.protect("x")

    def test_las_lineas_nuevas_tienen_plantilla(self):
        for msg in ("   Llavero no disponible (LlaveroNoDisponible: Llavero: KeyringLocked): los secretos se guardan "
                    "en claro (plain:base64)",
                    "   no se pudo descifrar cloud.api_key de settings.json ahora (LlaveroNoDisponible: Llavero: "
                    "KeyringLocked): se conserva cifrada hasta el próximo arranque",
                    "   voces.json no se pudo descifrar ahora (LlaveroNoDisponible: Llavero: KeyringLocked); se deja "
                    "como está y sin guardar cambios hasta el próximo arranque",
                    "   voces.json no se guarda: no se pudo descifrar al abrirlo (LlaveroNoDisponible: Llavero: "
                    "KeyringLocked); se conserva el de disco",
                    "   Llavero no disponible (LlaveroNoDisponible: Llavero: KeyringLocked): los secretos no se "
                    "guardan; se conserva lo de antes",
                    "   cloud.api_key no se guarda en settings.json: el Llavero no contesta (LlaveroNoDisponible: "
                    "Llavero: KeyringLocked); se conserva la de antes",
                    "   voces.json no se guarda: el Llavero no contesta (LlaveroNoDisponible: Llavero: KeyringLocked); "
                    "se conserva el de disco"):
            linea = diagnostico.diag_line(msg)  # el hueco {e}: «<texto>» y los nombres de excepcion que lleve
            self.assertTrue(linea.startswith(msg.split("(")[0]), linea)
            self.assertTrue(linea.endswith(msg.split(")")[-1]), linea)
            self.assertIn("LlaveroNoDisponible", linea)


if __name__ == "__main__":
    unittest.main()
