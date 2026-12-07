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
  pudieron leer al arrancar.
"""
import base64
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
import common  # noqa: E402
import diagnostico  # noqa: E402
import mac_secretos  # noqa: E402
import voices  # noqa: E402
from test_mac_sistema import ConLlaveroFalso, LlaveroFalso  # noqa: E402

DEF = {"cloud": {"api_key": "", "extra_keys": []}, "tema": "claro"}


def leer(path):
    with open(path, "rb") as f:
        return f.read()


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
        """Con el Llavero sin contestar, la clave nueva no va a disco en claro: se queda la de antes, cifrada,
        y la interfaz lo dice (/api/config: secretos_sin_guardar). En memoria vale la nueva en esta sesion."""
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

    def test_windows_y_lo_ilegible_siguen_igual(self):
        """Un error que no es del Llavero (DPAPI, otra clave): "" como siempre, nada que conservar."""
        self.assertFalse(common.secreto_no_disponible(OSError("DPAPI: CryptUnprotectData fallo (13)")))
        with mock.patch.object(mac_secretos, "_keyring", lambda: LlaveroFalso()):
            s = ajustes.Store(self.p, DEF)
        self.assertEqual(s._cifrados, {})
        s.update(lambda x: x.__setitem__("tema", "oscuro"))
        self.assertEqual(self.recargar()["api_key"], "")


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
