# -*- coding: utf-8 -*-
"""Secretos en macOS (la API key de la nube y voces.json): lo que en Windows hace DPAPI (common.protect/unprotect).

Una clave aleatoria de 32 bytes vive en el Llavero de inicio de sesion (servicio «Tenca», cuenta «clave-datos», con
keyring: sin ningun aviso, medido el 04/12/2026) y cifra con AES-GCM (cryptography). En disco: «keychain:<base64>»,
con base64 de VERSION + nonce (12 bytes) + texto cifrado y su etiqueta (16 bytes). Lo que se copie a otro Mac u otra
cuenta no se descifra sin el Llavero de esta (como DPAPI). La clave se crea al primer secreto que se guarda; para leer
nunca se crea (un Llavero sin ella no descifra nada: crear otra no lo arreglaria y dejaria los datos sin su clave).

Dos fallos distintos al leer: el Llavero no contesta (bloqueado, un aviso denegado, sin keyring o cryptography) es
LlaveroNoDisponible y es pasajero: el secreto esta bien y quien llama no lo aparta ni lo pisa (voices.py, ajustes.py);
la clave no esta o no descifra (otro Mac, otra cuenta, fichero tocado) es un OSError normal, como con DPAPI.

El backend de keyring es siempre el del Llavero de macOS (keyring.backends.macOS), no el que elija la configuracion de
keyring del usuario: con un keyringrc.cfg que apunte al backend «null» la clave no se guardaria en ningun sitio.

keyring y cryptography se importan al usarlos (solo macOS: mac/requirements-mac.txt). Los tests pasan dobles."""
import base64
import os
import tempfile
import threading
import time

SERVICIO = "Tenca"
CUENTA = "clave-datos"
PREFIJO = "keychain:"
VERSION = b"\x01"
AAD = b"Tenca"  # datos asociados: un texto cifrado por otro programa con la misma clave no se acepta como nuestro
NONCE = 12
_LOCK = threading.Lock()  # dos hilos que guardan a la vez el primer secreto no crean dos claves distintas
_CLAVE = []  # la clave, una vez leida (el Llavero se consulta una vez por proceso)


class LlaveroNoDisponible(OSError):
    """El Llavero no contesta ahora (bloqueado, aviso denegado, sin keyring o cryptography): el secreto sigue bien y
    se podra leer mas tarde. Es un OSError para quien ya trataba asi los fallos de DPAPI."""


def _keyring():
    """El backend del Llavero de macOS, fijo. ImportError si no hay keyring o la API de Security no carga."""
    from keyring.backends import macOS
    try:
        macOS.Keyring.priority  # noqa: B018 (lanza RuntimeError fuera de macOS o sin la API de Security)
    except RuntimeError as e:
        raise ImportError(f"keyring: {e}") from e
    return macOS.Keyring()


def _aesgcm():
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    return AESGCM


def olvidar():
    """Olvida la clave leida (los tests, o tras cambiarla en el Llavero)."""
    with _LOCK:
        del _CLAVE[:]


def _de_texto(v):
    try:
        k = base64.b64decode(v, validate=True)
    except (ValueError, TypeError):
        k = b""
    if len(k) != 32:
        raise OSError("Llavero: la clave de Tenca no es válida")
    return k


class _Cerrojo:
    """Cerrojo entre procesos para crear la clave (flock sobre un fichero del TMPDIR del usuario): sin el, dos procesos
    que guardan su primer secreto a la vez leen los dos «no hay clave» y cada uno guarda la suya (set_password de
    keyring borra y anade), y lo cifrado con la primera ya no se descifra. Si no se puede abrir el fichero, sigue sin
    cerrojo: la comprobacion despues de escribir (clave y proteger) cubre ese caso."""

    ESPERA = 10  # s: otro proceso parado dentro (un aviso del Llavero sin contestar) no deja a este esperando siempre

    def __init__(self, ruta=None):
        self.ruta = ruta or os.path.join(tempfile.gettempdir(), f"tenca-{SERVICIO}-{CUENTA}.lock")
        self.fd = None

    def __enter__(self):
        try:
            import fcntl
            self.fd = os.open(self.ruta, os.O_RDWR | os.O_CREAT, 0o600)
            hasta = time.monotonic() + self.ESPERA
            while True:
                try:
                    fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > hasta:
                        raise
                    time.sleep(0.05)
        except (ImportError, OSError):
            self._cerrar()
        return self

    def _cerrar(self):
        if self.fd is not None:
            try:
                os.close(self.fd)  # cerrar el descriptor suelta el flock
            except OSError:
                pass
            self.fd = None

    def __exit__(self, *exc):
        self._cerrar()


def _leer(kr):
    try:
        return kr.get_password(SERVICIO, CUENTA)
    except Exception as e:  # noqa: BLE001 (keyring lanza sus propias excepciones: KeyringLocked, KeyringError...)
        raise LlaveroNoDisponible(f"Llavero: {e.__class__.__name__}") from e


def _kr(keyring_mod):
    try:
        return keyring_mod or _keyring()
    except ImportError as e:
        raise LlaveroNoDisponible(f"sin el módulo del Llavero ({e})") from e


def _clave(crear, kr, cerrojo):
    """(clave, creada aqui). Ver clave()."""
    with _LOCK:
        if _CLAVE:
            return _CLAVE[0], False
        v, creada = _leer(kr), False
        if not v and crear:
            with cerrojo or _Cerrojo():
                v = _leer(kr)  # otro proceso pudo crearla mientras se esperaba el cerrojo
                if not v:
                    try:
                        kr.set_password(SERVICIO, CUENTA, base64.b64encode(os.urandom(32)).decode("ascii"))
                    except Exception as e:  # noqa: BLE001
                        raise LlaveroNoDisponible(f"Llavero: {e.__class__.__name__}") from e
                    v, creada = _leer(kr), True  # la que quedo guardada, sea la nuestra o la de otro proceso
        if not v:
            raise OSError("Llavero: no está la clave de Tenca (¿datos de otro Mac o de otra cuenta?)")
        k = _de_texto(v)
        _CLAVE.append(k)
        return k, creada


def clave(crear=False, keyring_mod=None, cerrojo=None):
    """Los 32 bytes de la clave. Con crear, si no esta en el Llavero, la crea y la guarda: con el cerrojo entre
    procesos, relee justo antes de escribir y, despues, vale la que quedo guardada (si otro proceso guardo la suya a la
    vez, se usa esa). LlaveroNoDisponible si el Llavero no contesta; OSError si no esta la clave (y no se crea) o no
    es valida."""
    return _clave(crear, _kr(keyring_mod), cerrojo)[0]


def _cifrar(aes, k, data):
    nonce = os.urandom(NONCE)
    return VERSION + nonce + aes(k).encrypt(nonce, bytes(data), AAD)


def proteger(data, keyring_mod=None):
    """bytes -> «keychain:<base64>». LlaveroNoDisponible (un OSError) si el Llavero no contesta; ImportError sin
    cryptography. Si la clave se acaba de crear aqui, se comprueba despues de cifrar que sigue siendo la del Llavero
    (otro proceso sin el cerrojo pudo pisarla): si no, se cifra otra vez con la que quedo."""
    aes = _aesgcm()
    kr = _kr(keyring_mod)
    k, creada = _clave(True, kr, None)
    blob = _cifrar(aes, k, data)
    if creada:
        try:
            quedo = _de_texto(_leer(kr) or "")
        except OSError:
            quedo = k  # no se puede comprobar: vale la que se acaba de leer
        if quedo != k:
            with _LOCK:
                _CLAVE[:] = [quedo]
            blob = _cifrar(aes, quedo, data)
    return PREFIJO + base64.b64encode(blob).decode("ascii")


def desproteger(raw, keyring_mod=None):
    """Inverso de proteger, con los bytes ya sacados del base64. LlaveroNoDisponible si el Llavero no contesta o
    falta cryptography (pasajero: el secreto esta bien); OSError si no se puede descifrar: otra clave (otro Mac, otra
    cuenta, el Llavero sin ella), fichero danado o una version del formato que no se conoce."""
    if len(raw) < 1 + NONCE + 16 or raw[:1] != VERSION:
        raise OSError("este secreto no tiene el formato del Llavero de Tenca")
    try:
        aes = _aesgcm()
    except ImportError as e:
        raise LlaveroNoDisponible(f"sin el módulo de cifrado ({e})") from e
    k = clave(crear=False, keyring_mod=keyring_mod)
    try:
        return aes(k).decrypt(raw[1:1 + NONCE], raw[1 + NONCE:], AAD)
    except Exception as e:  # noqa: BLE001 (cryptography: InvalidTag)
        raise OSError("este secreto no se puede descifrar con la clave del Llavero de este Mac") from e
