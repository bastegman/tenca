# -*- coding: utf-8 -*-
"""Secretos en macOS (la API key de la nube y voces.json): lo que en Windows hace DPAPI (common.protect/unprotect).

Una clave aleatoria de 32 bytes vive en el Llavero de inicio de sesion (servicio «Tenca», cuenta «clave-datos», con
keyring: sin ningun aviso, medido el 04/12/2026) y cifra con AES-GCM (cryptography). En disco: «keychain:<base64>»,
con base64 de VERSION + nonce (12 bytes) + texto cifrado y su etiqueta (16 bytes). Lo que se copie a otro Mac u otra
cuenta no se descifra sin el Llavero de esta (como DPAPI). La clave se crea al primer secreto que se guarda; para leer
nunca se crea (un Llavero sin ella no descifra nada: crear otra no lo arreglaria y dejaria los datos sin su clave).

keyring y cryptography se importan al usarlos (solo macOS: mac/requirements-mac.txt). Los tests pasan dobles."""
import base64
import os
import threading

SERVICIO = "Tenca"
CUENTA = "clave-datos"
PREFIJO = "keychain:"
VERSION = b"\x01"
AAD = b"Tenca"  # datos asociados: un texto cifrado por otro programa con la misma clave no se acepta como nuestro
NONCE = 12
_LOCK = threading.Lock()  # dos hilos que guardan a la vez el primer secreto no crean dos claves distintas
_CLAVE = []  # la clave, una vez leida (el Llavero se consulta una vez por proceso)


def _keyring():
    import keyring
    return keyring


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


def clave(crear=False, keyring_mod=None):
    """Los 32 bytes de la clave. Con crear, si no esta en el Llavero, la crea y la guarda (y la vuelve a leer: si otro
    proceso la acaba de crear, vale la que quedo guardada). OSError si el Llavero no contesta o no esta la clave."""
    with _LOCK:
        if _CLAVE:
            return _CLAVE[0]
        kr = keyring_mod or _keyring()
        try:
            v = kr.get_password(SERVICIO, CUENTA)
            if not v and crear:
                kr.set_password(SERVICIO, CUENTA, base64.b64encode(os.urandom(32)).decode("ascii"))
                v = kr.get_password(SERVICIO, CUENTA)
        except Exception as e:  # noqa: BLE001 (keyring lanza sus propias excepciones; para common, un OSError)
            raise OSError(f"Llavero: {e.__class__.__name__}") from e
        if not v:
            raise OSError("Llavero: no está la clave de Tenca (¿datos de otro Mac o de otra cuenta?)")
        k = _de_texto(v)
        _CLAVE.append(k)
        return k


def proteger(data, keyring_mod=None):
    """bytes -> «keychain:<base64>». OSError si el Llavero no contesta; ImportError sin keyring o cryptography."""
    aes = _aesgcm()
    k = clave(crear=True, keyring_mod=keyring_mod)
    nonce = os.urandom(NONCE)
    blob = VERSION + nonce + aes(k).encrypt(nonce, bytes(data), AAD)
    return PREFIJO + base64.b64encode(blob).decode("ascii")


def desproteger(raw, keyring_mod=None):
    """Inverso de proteger, con los bytes ya sacados del base64. OSError si no se puede descifrar: otra clave (otro
    Mac, otra cuenta, el Llavero sin ella), fichero danado o una version del formato que no se conoce."""
    if len(raw) < 1 + NONCE + 16 or raw[:1] != VERSION:
        raise OSError("este secreto no tiene el formato del Llavero de Tenca")
    aes = _aesgcm()
    k = clave(crear=False, keyring_mod=keyring_mod)
    try:
        return aes(k).decrypt(raw[1:1 + NONCE], raw[1 + NONCE:], AAD)
    except Exception as e:  # noqa: BLE001 (cryptography: InvalidTag)
        raise OSError("este secreto no se puede descifrar con la clave del Llavero de este Mac") from e
