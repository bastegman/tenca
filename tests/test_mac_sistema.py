# -*- coding: utf-8 -*-
"""Piezas de sistema de macOS (_app/mac_sistema.py y _app/mac_secretos.py) y sus enganches en los modulos de siempre,
con dobles: un Llavero falso (nunca el de verdad), un AES-GCM de juguete si no esta cryptography, un Popen falso en
vez de caffeinate, un NSFileManager falso en vez de la Papelera. Corren igual en Linux, Windows y Mac. En macOS, ademas,
la memoria se lee de verdad (solo lectura) y caffeinate se arranca y se para al momento.

- DATA_DIR en ~/Library/Application Support/Tenca/datos (con LOCALAPPDATA puesta, la de los tests, manda esa).
- Secretos «keychain:»: ida y vuelta, la clave se crea una vez y solo al guardar, otra clave o un fichero tocado no se
  descifran, los «plain:» de antes se siguen leyendo (tambien un voces.json viejo) y sin Llavero se guarda en claro.
- Mac despierto: un solo caffeinate -i -w <pid> mientras haga falta, rearrancado si muere, y Despierto lo usa.
- Papelera: NSFileManager por cada ruta, «sin_papelera» si el volumen no tiene, y to_recycle_bin lo usa en macOS.
- Memoria: libres + inactivas; carga.memoria la pide en macOS.
- Claude Code: las rutas fijas de macOS (~/.local/bin, Homebrew) cuando el PATH de la app no lo tiene.
"""
import base64
import hashlib
import hmac
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

from support import APP  # noqa: F401 (prepara sys.path y LOCALAPPDATA e importa el servidor)

import carga  # noqa: E402
import carpetas  # noqa: E402
import common  # noqa: E402
import conservar  # noqa: E402
import despierto  # noqa: E402
import engines  # noqa: E402
import mac_secretos  # noqa: E402
import mac_sistema  # noqa: E402
import voices  # noqa: E402

DARWIN = sys.platform == "darwin"
CRYPTOGRAPHY = importlib.util.find_spec("cryptography") is not None


class LlaveroFalso:
    """keyring de mentira: un dict. `falla` hace que todo lance (el Llavero bloqueado o denegado)."""

    def __init__(self):
        self.guardado, self.falla, self.escrituras = {}, None, 0

    def get_password(self, servicio, cuenta):
        if self.falla:
            raise self.falla
        return self.guardado.get((servicio, cuenta))

    def set_password(self, servicio, cuenta, valor):
        if self.falla:
            raise self.falla
        self.escrituras += 1
        self.guardado[(servicio, cuenta)] = valor


class EtiquetaMala(Exception):
    pass


class AESGCMJuguete:
    """Un AEAD de juguete con la forma de cryptography.AESGCM (encrypt/decrypt con nonce y datos asociados) para
    cuando cryptography no esta: flujo de SHA-256 y etiqueta HMAC de 16 bytes. Solo para probar el formato."""

    def __init__(self, clave):
        assert len(clave) == 32
        self.k = clave

    def _flujo(self, nonce, n):
        out, i = b"", 0
        while len(out) < n:
            out += hashlib.sha256(self.k + nonce + i.to_bytes(4, "big")).digest()
            i += 1
        return out[:n]

    def _tag(self, nonce, ct, aad):
        return hmac.new(self.k, nonce + aad + ct, hashlib.sha256).digest()[:16]

    def encrypt(self, nonce, data, aad):
        ct = bytes(a ^ b for a, b in zip(data, self._flujo(nonce, len(data))))
        return ct + self._tag(nonce, ct, aad)

    def decrypt(self, nonce, data, aad):
        ct, tag = data[:-16], data[-16:]
        if not hmac.compare_digest(tag, self._tag(nonce, ct, aad)):
            raise EtiquetaMala()
        return bytes(a ^ b for a, b in zip(ct, self._flujo(nonce, len(ct))))


def aesgcm():
    if CRYPTOGRAPHY:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        return AESGCM
    return AESGCMJuguete


class ConLlaveroFalso(unittest.TestCase):
    """Llavero falso, AES-GCM (el de verdad si esta), macOS fingido y sin LOCALAPPDATA (la de los tests aparta el
    Llavero, como en la app de verdad no pasa)."""

    def setUp(self):
        self.llavero = LlaveroFalso()
        mac_secretos.olvidar()
        self.addCleanup(mac_secretos.olvidar)
        sin_local = {k: v for k, v in os.environ.items() if k != "LOCALAPPDATA"}
        for p in (mock.patch.object(mac_secretos, "_keyring", lambda: self.llavero),
                  mock.patch.object(mac_secretos, "_aesgcm", aesgcm),
                  mock.patch.object(common, "MAC", True),
                  mock.patch.object(common, "_PLAIN_WARNED", []),
                  mock.patch.dict(os.environ, sin_local, clear=True)):
            p.start()
            self.addCleanup(p.stop)


# ----------------------------------------------------------------------------- carpeta de datos
class DatosTests(unittest.TestCase):
    def test_en_macos_application_support_salvo_con_localappdata(self):
        home = tempfile.mkdtemp(prefix="tenca-home-")
        self.addCleanup(shutil.rmtree, home, True)
        env = {k: v for k, v in os.environ.items() if k not in ("LOCALAPPDATA", "CHULETA_DATOS")}
        env.update(HOME=home, USERPROFILE=home)
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(common, "MAC", True):
                esperado = os.path.join(home, "Library", "Application Support", "Tenca", "datos")
                self.assertEqual(common.datos_base(), esperado)
                self.assertEqual(mac_sistema.datos_dir(), esperado)
                self.assertEqual(common.data_dir_default(), esperado)
                with mock.patch.dict(os.environ, {"CHULETA_DATOS": "/otra"}):
                    self.assertEqual(common.data_dir_default(), "/otra")
                with mock.patch.dict(os.environ, {"LOCALAPPDATA": os.path.join(home, "LA")}):
                    self.assertEqual(common.datos_base(), os.path.join(home, "LA", "AudiosApp"))
            with mock.patch.object(common, "MAC", False):  # Windows y Linux, como siempre
                self.assertEqual(common.datos_base(), os.path.join(home, "AudiosApp"))

    def test_los_tests_siguen_aislados(self):
        """support.py pone LOCALAPPDATA: en un Mac los tests no tocan ~/Library/Application Support/Tenca."""
        self.assertTrue(os.environ.get("LOCALAPPDATA"))
        self.assertEqual(common.datos_base(), os.path.join(os.environ["LOCALAPPDATA"], "AudiosApp"))


# ----------------------------------------------------------------------------- secretos
@unittest.skipIf(sys.platform == "win32", "en Windows los secretos son DPAPI y las rutas llevan \\")
class SecretosTests(ConLlaveroFalso):
    def test_ida_y_vuelta_con_una_sola_clave(self):
        s1 = common.protect("gsk_secreto")
        s2 = common.protect(b"\x00\xffbinario")
        self.assertTrue(s1.startswith("keychain:") and s2.startswith("keychain:"))
        self.assertTrue(common.is_protected(s1))
        self.assertNotIn("gsk_secreto", base64.b64decode(s1[9:]).decode("latin-1"))
        self.assertEqual(common.unprotect(s1), b"gsk_secreto")
        self.assertEqual(common.unprotect(s2), b"\x00\xffbinario")
        self.assertNotEqual(common.protect("gsk_secreto"), s1)  # nonce nuevo cada vez
        self.assertEqual(self.llavero.escrituras, 1)
        self.assertEqual(list(self.llavero.guardado), [("Tenca", "clave-datos")])
        self.assertEqual(len(base64.b64decode(self.llavero.guardado[("Tenca", "clave-datos")])), 32)
        # otro proceso (sin la clave en memoria) la lee del Llavero y descifra lo mismo
        mac_secretos.olvidar()
        self.assertEqual(common.unprotect(s1), b"gsk_secreto")
        self.assertEqual(self.llavero.escrituras, 1)

    def test_leer_nunca_crea_la_clave(self):
        otro = LlaveroFalso()
        s = common.protect("x")
        mac_secretos.olvidar()
        with mock.patch.object(mac_secretos, "_keyring", lambda: otro):  # otro Mac u otra cuenta: sin la clave
            with self.assertRaises(OSError):
                common.unprotect(s)
        self.assertEqual(otro.guardado, {})

    def test_otra_clave_o_tocado_no_se_descifra(self):
        s = common.protect("hola")
        raw = bytearray(base64.b64decode(s[9:]))
        raw[-1] ^= 1
        with self.assertRaises(OSError):
            common.unprotect("keychain:" + base64.b64encode(bytes(raw)).decode())
        with self.assertRaises(OSError):  # version del formato desconocida
            common.unprotect("keychain:" + base64.b64encode(b"\x02" + bytes(raw[1:])).decode())
        with self.assertRaises(OSError):  # corto
            common.unprotect("keychain:" + base64.b64encode(b"\x01abc").decode())
        mac_secretos.olvidar()
        self.llavero.guardado[("Tenca", "clave-datos")] = base64.b64encode(os.urandom(32)).decode()
        with self.assertRaises(OSError):
            common.unprotect(s)
        mac_secretos.olvidar()
        self.llavero.guardado[("Tenca", "clave-datos")] = "no es base64 de 32 bytes"
        with self.assertRaises(OSError):
            common.unprotect(s)

    def test_lo_de_antes_se_sigue_leyendo(self):
        viejo = "plain:" + base64.b64encode(b"gsk_de_antes").decode()
        self.assertEqual(common.unprotect(viejo), b"gsk_de_antes")
        with self.assertRaises(OSError):  # DPAPI no se descifra fuera de Windows
            with mock.patch.object(common, "WINDOWS", False):
                common.unprotect("dpapi:" + base64.b64encode(b"x").decode())

    def test_sin_llavero_nada_en_claro_y_se_dice_una_vez(self):
        """Hasta el 07/12/2026 devolvia «plain:» (la API key y las huellas, en claro en disco y en
        la copia de Time Machine). Ahora OSError: quien guarda conserva lo de antes (test_mac_secretos)."""
        self.llavero.falla = RuntimeError("keychain bloqueado")
        with mock.patch.object(common, "log") as log:
            for texto in ("uno", "dos"):
                with self.assertRaises(OSError):
                    common.protect(texto)
        self.assertEqual(log.call_count, 1)
        self.assertIn("Llavero no disponible", log.call_args.args[0])
        with mock.patch.object(mac_secretos, "_aesgcm", mock.Mock(side_effect=ImportError("sin cryptography"))):
            with mock.patch.object(common, "log"), self.assertRaises(OSError):
                common.protect("tres")

    def test_con_localappdata_nunca_el_llavero(self):
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": tempfile.gettempdir()}), mock.patch.object(common, "log"):
            self.assertTrue(common.protect("x").startswith("plain:"))
        self.assertEqual(self.llavero.escrituras, 0)

    def test_fuera_de_macos_o_sin_cryptography_un_keychain_no_se_descifra(self):
        s = common.protect("x")
        with mock.patch.object(common, "MAC", False):
            with self.assertRaises(OSError):
                common.unprotect(s)
        with mock.patch.object(mac_secretos, "_aesgcm", mock.Mock(side_effect=ImportError("sin cryptography"))):
            with self.assertRaises(OSError):  # un OSError, como DPAPI: quien llama ya lo espera
                common.unprotect(s)

    def test_voces_json_viejo_en_claro_y_nuevo_cifrado(self):
        """El estado que dejaba el codigo de antes en un Mac (voces.json «plain:») se lee, y al guardar queda
        «keychain:» y se vuelve a leer (antes voices.py solo reconocia dpapi: y plain: y apartaba el fichero)."""
        d = tempfile.mkdtemp(prefix="tenca-voces-")
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "voces.json")
        datos = dict(voices.Voices.EMPTY, personas=[{"id": 1, "nombre": "Ana", "huellas": []}], contador=1)
        with open(path, "w", encoding="utf-8") as f:
            f.write("plain:" + base64.b64encode(json.dumps(datos).encode()).decode())
        with mock.patch.object(voices, "log"):
            v = voices.Voices(path)
            self.assertIsNone(v.error)
            self.assertEqual([p["nombre"] for p in v.data["personas"]], ["Ana"])
            v.save()
            with open(path, encoding="utf-8") as f:
                self.assertTrue(f.read().startswith("keychain:"))
            mac_secretos.olvidar()
            v2 = voices.Voices(path)
        self.assertIsNone(v2.error)
        self.assertEqual([p["nombre"] for p in v2.data["personas"]], ["Ana"])
        self.assertFalse(os.path.exists(path + ".ilegible"))

    @unittest.skipUnless(CRYPTOGRAPHY, "sin cryptography (va en mac/requirements-mac.txt)")
    def test_aes_gcm_de_verdad(self):
        self.assertIs(aesgcm(), __import__("cryptography.hazmat.primitives.ciphers.aead",
                                           fromlist=["AESGCM"]).AESGCM)
        s = mac_secretos.proteger(b"abc", keyring_mod=self.llavero)
        raw = base64.b64decode(s[len(mac_secretos.PREFIJO):])
        self.assertEqual(len(raw), 1 + 12 + 3 + 16)
        self.assertEqual(mac_secretos.desproteger(raw, keyring_mod=self.llavero), b"abc")


# ----------------------------------------------------------------------------- Mac despierto
class ProcFalso:
    def __init__(self, args):
        self.args, self.codigo, self.terminado = args, None, False

    def poll(self):
        return self.codigo

    def terminate(self):
        self.terminado, self.codigo = True, -15

    def kill(self):
        self.codigo = -9

    def wait(self, timeout=None):
        return self.codigo


class CafeinaTests(unittest.TestCase):
    def setUp(self):
        self.procs = []

        def popen(args, **kw):
            self.assertIs(kw.get("stdin"), subprocess.DEVNULL)
            p = ProcFalso(args)
            self.procs.append(p)
            return p
        self.popen = popen

    def test_un_solo_proceso_mientras_haga_falta(self):
        c = mac_sistema.Cafeina(pid=4321, popen=self.popen)
        on, off = despierto.ES_CONTINUOUS | despierto.ES_SYSTEM_REQUIRED, despierto.ES_CONTINUOUS
        self.assertEqual(c(on), 1)
        self.assertEqual(c(on), 1)
        self.assertEqual([p.args for p in self.procs], [["/usr/bin/caffeinate", "-i", "-w", "4321"]])
        self.assertFalse(c.caido)
        self.assertEqual(c(off), 1)
        self.assertTrue(self.procs[0].terminado)
        self.assertEqual(c(off), 1)  # soltar sin nada pedido: nada
        self.assertEqual(len(self.procs), 1)

    def test_despierto_lo_usa_y_lo_rearranca_si_muere(self):
        d = despierto.Despierto(llamar=lambda: mac_sistema.Cafeina(pid=7, popen=self.popen))
        self.assertTrue(d.disponible)
        with mock.patch.object(despierto, "log") as log:
            for m in ("", "grabando", "grabando", "grabando y transcribiendo"):
                d.al_dia(m)
            self.assertEqual(len(self.procs), 1)
            self.procs[0].codigo = 1  # lo han matado
            d.al_dia("transcribiendo")
            self.assertEqual(len(self.procs), 2)
            self.assertIn("pedido a macOS (transcribiendo)", d.estado())
            d.al_dia("")
        self.assertTrue(self.procs[1].terminado)
        self.assertFalse(d.pedido)
        self.assertIn("   PC despierto: pedido a macOS (grabando)", [c.args[0] for c in log.call_args_list])

    def test_sin_caffeinate_lo_dice_y_reintenta(self):
        def popen(args, **kw):
            raise FileNotFoundError(args[0])
        d = despierto.Despierto(llamar=lambda: mac_sistema.Cafeina(pid=7, popen=popen))
        with mock.patch.object(despierto, "log") as log:
            self.assertFalse(d.al_dia("grabando"))
            self.assertFalse(d.al_dia("grabando"))
        self.assertEqual(log.call_count, 1)
        self.assertIn("macOS no lo acepta", d.estado())

    def test_windows_sigue_igual(self):
        d = despierto.Despierto(llamar=lambda: (lambda flags: 1))
        self.assertEqual(d.sistema, "Windows")

    @unittest.skipUnless(DARWIN and os.path.exists("/usr/bin/caffeinate"), "caffeinate solo en macOS")
    def test_caffeinate_de_verdad_un_instante(self):
        self.assertIsNone(despierto._set_thread_execution_state())  # con LOCALAPPDATA (support.py): nada
        sin_local = {k: v for k, v in os.environ.items() if k != "LOCALAPPDATA"}
        with mock.patch.dict(os.environ, sin_local, clear=True):
            self.assertIsInstance(despierto._set_thread_execution_state(), mac_sistema.Cafeina)
        c = mac_sistema.Cafeina()
        self.assertEqual(c(despierto.ES_CONTINUOUS | despierto.ES_SYSTEM_REQUIRED), 1)
        p = c.proc
        try:
            time.sleep(0.2)
            self.assertIsNone(p.poll(), "caffeinate no acepta -i -w <pid>")
        finally:
            self.assertEqual(c(despierto.ES_CONTINUOUS), 1)
        self.assertIsNotNone(p.poll())


# ----------------------------------------------------------------------------- Papelera
class NSErrorFalso:
    def __init__(self, code, texto):
        self._c, self._t = code, texto

    def code(self):
        return self._c

    def localizedDescription(self):
        return self._t


class FileManagerFalso:
    def __init__(self, fallos=None):
        self.llamadas, self.fallos = [], fallos or {}

    def trashItemAtURL_resultingItemURL_error_(self, url, resultado, error):
        assert resultado is None and error is None  # los dos son de salida (o^@ en los metadatos de pyobjc)
        self.llamadas.append(url)
        if url in self.fallos:
            return False, None, NSErrorFalso(*self.fallos[url])
        return True, "file:///papelera/" + os.path.basename(url), None


class PapeleraTests(unittest.TestCase):
    def test_cada_ruta_a_la_papelera(self):
        fm = FileManagerFalso()
        mac_sistema.a_la_papelera(["a.wav", "/x/b.srt"], file_manager=fm, url_de=lambda p: p)
        self.assertEqual(fm.llamadas, [os.path.abspath("a.wav"), os.path.abspath("/x/b.srt")])

    def test_sin_papelera_y_otros_fallos(self):
        fm = FileManagerFalso({os.path.abspath("/red/a.wav"): (3328, "no hay papelera")})
        with self.assertRaises(mac_sistema.PapeleraError) as cm:
            mac_sistema.a_la_papelera(["/red/a.wav"], file_manager=fm, url_de=lambda p: p)
        self.assertTrue(cm.exception.sin_papelera)
        self.assertIsInstance(cm.exception, OSError)
        fm = FileManagerFalso({os.path.abspath("/b.wav"): (513, "sin permiso")})
        with self.assertRaises(mac_sistema.PapeleraError) as cm:
            mac_sistema.a_la_papelera(["/a.wav", "/b.wav", "/c.wav"], file_manager=fm, url_de=lambda p: p)
        self.assertFalse(cm.exception.sin_papelera)
        self.assertIn("sin permiso", str(cm.exception))
        self.assertEqual(len(fm.llamadas), 2)  # para en el que falla

    def test_to_recycle_bin_en_macos(self):
        sin_local = {k: v for k, v in os.environ.items() if k != "LOCALAPPDATA"}
        with mock.patch.object(carpetas, "MAC", True), mock.patch.dict(os.environ, sin_local, clear=True):
            with mock.patch.object(mac_sistema, "a_la_papelera") as papelera:
                carpetas.to_recycle_bin(["/r/a.wav"])
            papelera.assert_called_once_with(["/r/a.wav"])
            for aviso, esperado in ((True, "sin_papelera"), (False, "No se pudo mandar a la papelera")):
                with mock.patch.object(mac_sistema, "a_la_papelera",
                                       side_effect=mac_sistema.PapeleraError(True, "a.wav: no (3328)")):
                    with self.assertRaises(common.ApiError) as cm:
                        carpetas.to_recycle_bin(["/r/a.wav"], aviso_firme=aviso)
                self.assertIn(esperado, cm.exception.msg)

    def test_con_localappdata_la_de_desarrollo(self):
        d = tempfile.mkdtemp(prefix="tenca-pap-")
        self.addCleanup(shutil.rmtree, d, True)
        f = os.path.join(d, "a.wav")
        open(f, "w").close()
        with mock.patch.object(carpetas, "MAC", True), mock.patch.object(carpetas, "WINDOWS", False), \
                mock.patch.object(carpetas, "DATA_DIR", d), \
                mock.patch.object(mac_sistema, "a_la_papelera", side_effect=AssertionError("la de verdad no")):
            carpetas.to_recycle_bin([f])
        self.assertFalse(os.path.exists(f))
        self.assertTrue(any("a.wav" in fs for _, _, fs in os.walk(os.path.join(d, "papelera"))))

    def test_el_mensaje_no_dice_windows_en_macos(self):
        d = tempfile.mkdtemp(prefix="tenca-marca-")
        self.addCleanup(shutil.rmtree, d, True)
        audio = os.path.join(d, "r.wav")
        with open(conservar.marca_de(audio), "w", encoding="utf-8") as f:
            json.dump({"fase": "borrado", "borrado": "2026-12-01T10:00:00"}, f)
        with mock.patch.object(conservar, "MAC", True):
            self.assertNotIn("Windows", conservar.error_sin_audio(audio).msg)
        with mock.patch.object(conservar, "MAC", False):
            self.assertIn("papelera de Windows el 01/12/2026", conservar.error_sin_audio(audio).msg)


# ----------------------------------------------------------------------------- memoria
class MemoriaTests(unittest.TestCase):
    def test_libres_mas_inactivas(self):
        self.assertEqual(mac_sistema.disponible_de(16384, 1000, 500), 16384 * 1500)

    def test_carga_la_pide_en_macos(self):
        with mock.patch.object(carga, "sys", types.SimpleNamespace(platform="darwin")), \
                mock.patch.object(mac_sistema, "memoria", return_value=(8 << 30, 512 << 20)):
            self.assertEqual(carga.memoria(), (8 << 30, 512 << 20))
            self.assertTrue(carga.poca_memoria())
        with mock.patch.object(carga, "sys", types.SimpleNamespace(platform="linux")), \
                mock.patch.object(carga, "WINDOWS", False):
            self.assertIsNone(carga.memoria())

    @unittest.skipUnless(DARWIN, "solo macOS")
    def test_de_verdad(self):
        total, libre = mac_sistema.memoria()
        r = subprocess.run(["/usr/sbin/sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=10)
        self.assertEqual(total, int(r.stdout))
        self.assertGreater(libre, 0)
        self.assertLessEqual(libre, total)
        self.assertEqual(carga.memoria()[0], total)


# ----------------------------------------------------------------------------- Claude Code
@unittest.skipIf(sys.platform == "win32", "en Windows los secretos son DPAPI y las rutas llevan \\")
class ClaudeMacTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="tenca-claude-")
        self.addCleanup(shutil.rmtree, self.home, True)
        for p in (mock.patch.dict(os.environ, {"HOME": self.home, "USERPROFILE": self.home}),
                  mock.patch.object(engines.shutil, "which", return_value=None),
                  mock.patch.object(engines.ClaudeCode, "win_paths", ()),
                  mock.patch.object(engines, "_NT", False)):
            p.start()
            self.addCleanup(p.stop)

    def exe(self, rel, modo=0o755):
        p = os.path.join(self.home, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(p, modo)
        return p

    def test_rutas_de_macos_aunque_el_path_no_las_tenga(self):
        self.assertEqual(engines.ClaudeCode.mac_paths[0], "~/.local/bin/claude")
        self.assertIn("/opt/homebrew/bin/claude", engines.ClaudeCode.mac_paths)
        self.assertIn("/usr/local/bin/claude", engines.ClaudeCode.mac_paths)
        exe = self.exe(os.path.join(".local", "bin", "claude"))
        rutas = ("~/.local/bin/claude", os.path.join(self.home, "brew", "claude"))
        with mock.patch.object(engines.ClaudeCode, "mac_paths", rutas):
            with mock.patch.object(engines, "sys", types.SimpleNamespace(platform="darwin")):
                self.assertEqual(engines.ClaudeCode.find(), exe)
                os.remove(exe)
                self.assertIsNone(engines.ClaudeCode.find())
                otro = self.exe(os.path.join("brew", "claude"))
                self.assertEqual(engines.ClaudeCode.find(), otro)
            if os.name == "posix":  # en Windows no hay bit de ejecucion
                os.chmod(otro, 0o644)
                with mock.patch.object(engines, "sys", types.SimpleNamespace(platform="darwin")):
                    self.assertIsNone(engines.ClaudeCode.find())
            os.chmod(otro, 0o755)
            with mock.patch.object(engines, "sys", types.SimpleNamespace(platform="linux")):
                self.assertIsNone(engines.ClaudeCode.find())  # fuera de macOS no mira esas rutas

    def test_el_path_va_primero(self):
        self.exe(os.path.join(".local", "bin", "claude"))
        with mock.patch.object(engines, "sys", types.SimpleNamespace(platform="darwin")), \
                mock.patch.object(engines.ClaudeCode, "mac_paths", ("~/.local/bin/claude",)), \
                mock.patch.object(engines.shutil, "which", return_value="/en/el/path/claude"):
            self.assertEqual(engines.ClaudeCode.find(), "/en/el/path/claude")


if __name__ == "__main__":
    unittest.main()
