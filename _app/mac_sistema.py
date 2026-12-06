# -*- coding: utf-8 -*-
"""Piezas de sistema de macOS que en Windows hacen %LOCALAPPDATA%, SetThreadExecutionState, la papelera del Shell y
GlobalMemoryStatusEx. Cada modulo compartido llama aqui solo en su rama de macOS (sys.platform == "darwin"); en
Windows y Linux solo lo importa mac_audio, y al importarlo no se ejecuta nada. Nada de esto pide permisos ni ensena
dialogos:

- datos_dir(): la carpeta de datos (ajustes, claves, huellas, registros): ~/Library/Application Support/Tenca/datos,
  junto al Python y el entorno que pone mac/instalar.sh (SOPORTE). Las reuniones siguen en ~/Tenca (ROOT).
- Cafeina: el Mac despierto mientras se graba o hay trabajos, con UN proceso `caffeinate -i -w <pid>` que se arranca
  al empezar y se mata al acabar (despierto.py). -w hace que se vaya solo si el servidor muere sin soltarlo.
- a_la_papelera(): a la Papelera con NSFileManager (se recupera con «Devolver»). No con osascript ni Finder: eso pide
  el permiso de Automatizacion.
- memoria(): (total, disponible) con sysctl hw.memsize y host_statistics64, por ctypes (lo mismo que leen vm_stat y
  el Monitor de Actividad, sin lanzar un proceso en cada consulta).
- estado_micro(): el permiso del micro de Tenca, solo consultado (no pregunta); abrir_ajustes(): Ajustes del Sistema
  en Privacidad > Micrófono o > Audio del sistema, cuando el usuario pulsa «Abrir Ajustes».
"""
import ctypes
import ctypes.util
import os
import subprocess
import sys
import threading

SOPORTE = os.path.join("~", "Library", "Application Support", "Tenca")  # el de mac/instalar.sh (contrato de M1)
CAFFEINATE = "/usr/bin/caffeinate"
# NSFileManager devuelve NSFeatureUnsupportedError (3328) en un volumen sin Papelera (de red, algunos USB): como en
# Windows, eso es «sin_papelera» y conservar.py no lo borra (nunca se borra en firme)
NS_FEATURE_UNSUPPORTED = 3328


def datos_dir():
    """~/Library/Application Support/Tenca/datos (expandido)."""
    return os.path.join(os.path.expanduser(SOPORTE), "datos")


# ----------------------------------------------------------------------------- Mac despierto (caffeinate)
class Cafeina:
    """Hace de SetThreadExecutionState para despierto.Despierto: se llama con los mismos flags y devuelve distinto de 0
    si lo ha hecho. Con ES_SYSTEM_REQUIRED arranca `caffeinate -i -w <pid>` (que el Mac no se duerma por inactividad;
    la pantalla si puede apagarse, y cerrar la tapa sigue durmiendolo, como en Windows); sin el, lo termina.
    Despierto solo llama al cambiar, asi que hay como mucho un proceso, y nunca uno por consulta. `caido` dice si el
    proceso se ha ido por su cuenta (lo han matado): Despierto lo vuelve a pedir."""
    ES_SYSTEM_REQUIRED = 0x00000001
    sistema = "macOS"

    def __init__(self, pid=None, popen=subprocess.Popen, exe=CAFFEINATE):
        self.pid = pid or os.getpid()
        self._popen, self._exe = popen, exe
        self.proc = None
        self._lock = threading.Lock()

    @property
    def caido(self):
        p = self.proc
        return p is not None and p.poll() is not None

    def __call__(self, flags):
        with self._lock:
            if flags & self.ES_SYSTEM_REQUIRED:
                return self._arrancar()
            return self._parar()

    def _arrancar(self):
        if self.proc is not None and self.proc.poll() is None:
            return 1
        try:
            self.proc = self._popen([self._exe, "-i", "-w", str(self.pid)], stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
        except OSError:
            self.proc = None
            return 0
        return 1

    def _parar(self):
        p, self.proc = self.proc, None
        if p is None or p.poll() is not None:
            return 1
        try:
            p.terminate()
            p.wait(timeout=2)
        except Exception:  # noqa: BLE001 (no se va con SIGTERM en 2 s: SIGKILL; si ni eso, -w lo acaba al salir)
            try:
                p.kill()
                p.wait(timeout=2)
            except Exception:  # noqa: BLE001
                pass
        return 1


# ----------------------------------------------------------------------------- Papelera
class PapeleraError(OSError):
    """sin_papelera: el volumen no tiene Papelera (en Windows, «sin_papelera» de conservar.py)."""

    def __init__(self, sin_papelera, texto):
        super().__init__(texto)
        self.sin_papelera = sin_papelera


def a_la_papelera(paths, file_manager=None, url_de=None):
    """Manda cada ruta a la Papelera del usuario (o a la .Trashes del volumen) con NSFileManager. PapeleraError (un
    OSError) si falla, con sin_papelera si el volumen no tiene Papelera; las rutas anteriores de la lista ya se han
    movido (las mira quien llama). file_manager/url_de: dobles de los tests."""
    if file_manager is None or url_de is None:
        from Foundation import NSURL, NSFileManager  # pyobjc-framework-Cocoa (mac/requirements-mac.txt)
        file_manager = file_manager or NSFileManager.defaultManager()
        url_de = url_de or NSURL.fileURLWithPath_
    for p in paths:
        ok, _destino, err = file_manager.trashItemAtURL_resultingItemURL_error_(url_de(os.path.abspath(p)), None,
                                                                                None)
        if ok:
            continue
        code = int(err.code()) if err is not None else 0
        texto = str(err.localizedDescription()) if err is not None else "sin detalle"
        raise PapeleraError(code == NS_FEATURE_UNSUPPORTED, f"{os.path.basename(p)}: {texto} ({code})")


# ----------------------------------------------------------------------------- memoria
class _VMStatistics64(ctypes.Structure):
    """struct vm_statistics64 de <mach/vm_statistics.h> (HOST_VM_INFO64)."""
    _fields_ = [("free_count", ctypes.c_uint32), ("active_count", ctypes.c_uint32),
                ("inactive_count", ctypes.c_uint32), ("wire_count", ctypes.c_uint32),
                ("zero_fill_count", ctypes.c_uint64), ("reactivations", ctypes.c_uint64),
                ("pageins", ctypes.c_uint64), ("pageouts", ctypes.c_uint64), ("faults", ctypes.c_uint64),
                ("cow_faults", ctypes.c_uint64), ("lookups", ctypes.c_uint64), ("hits", ctypes.c_uint64),
                ("purges", ctypes.c_uint64), ("purgeable_count", ctypes.c_uint32),
                ("speculative_count", ctypes.c_uint32), ("decompressions", ctypes.c_uint64),
                ("compressions", ctypes.c_uint64), ("swapins", ctypes.c_uint64), ("swapouts", ctypes.c_uint64),
                ("compressor_page_count", ctypes.c_uint32), ("throttled_count", ctypes.c_uint32),
                ("external_page_count", ctypes.c_uint32), ("internal_page_count", ctypes.c_uint32),
                ("total_uncompressed_pages_in_compressor", ctypes.c_uint64)]


HOST_VM_INFO64 = 4
_MACH = []  # (libSystem, puerto del host): mach_host_self() da un derecho de envio nuevo en cada llamada; uno basta


def _mach():
    if not _MACH:
        lib = ctypes.CDLL(ctypes.util.find_library("System") or "/usr/lib/libSystem.B.dylib", use_errno=True)
        lib.mach_host_self.restype = ctypes.c_uint32
        lib.host_statistics64.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_void_p,
                                          ctypes.POINTER(ctypes.c_uint32)]
        lib.host_statistics64.restype = ctypes.c_int
        lib.host_page_size.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_size_t)]
        lib.host_page_size.restype = ctypes.c_int
        lib.sysctlbyname.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t),
                                     ctypes.c_void_p, ctypes.c_size_t]
        lib.sysctlbyname.restype = ctypes.c_int
        _MACH.append((lib, lib.mach_host_self()))
    return _MACH[0]


def disponible_de(pagina, libres, inactivas):
    """Lo disponible en bytes: las paginas libres (host_statistics64 ya cuenta las especulativas como libres: vm_stat
    las resta para su «Pages free») mas las inactivas, que macOS reutiliza sin escribir nada en disco. Es el criterio
    de psutil y de Zabbix en macOS. Las «Pages free» solas de vm_stat son casi siempre muy pocas (macOS usa la memoria
    libre como cache) y diria «poca memoria» a todas horas."""
    return int(pagina) * (int(libres) + int(inactivas))


def memoria():
    """(total, disponible) en bytes, o None si macOS no contesta."""
    try:
        lib, host = _mach()
        total = ctypes.c_uint64(0)
        n = ctypes.c_size_t(ctypes.sizeof(total))
        if lib.sysctlbyname(b"hw.memsize", ctypes.byref(total), ctypes.byref(n), None, 0) != 0:
            return None
        pagina = ctypes.c_size_t(0)
        if lib.host_page_size(host, ctypes.byref(pagina)) != 0 or not pagina.value:
            return None
        st = _VMStatistics64()
        cuenta = ctypes.c_uint32(ctypes.sizeof(st) // 4)  # HOST_VM_INFO64_COUNT, en integer_t
        if lib.host_statistics64(host, HOST_VM_INFO64, ctypes.byref(st), ctypes.byref(cuenta)) != 0:
            return None
        return int(total.value), min(int(total.value), disponible_de(pagina.value, st.free_count, st.inactive_count))
    except Exception:  # noqa: BLE001 (sin datos, el trabajo de fondo sigue como antes: no cede)
        return None


# ----------------------------------------------------------------------------- permisos de privacidad
ESTADOS_MICRO = {0: "sin_decidir", 1: "restringido", 2: "denegado", 3: "autorizado"}  # AVAuthorizationStatus
AJUSTES = {"micro": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
           "sistema": "x-apple.systempreferences:com.apple.preference.security?Privacy_AudioCapture"}


def estado_micro():
    """Permiso del micro para este proceso: "autorizado", "denegado", "sin_decidir" o "restringido" (None fuera de Mac o
    si no se puede saber). Es el de Tenca.app, que lanza Python como hijo (TCC lo atribuye al responsable). Solo
    consulta: authorizationStatusForMediaType no ensena ningun aviso (eso lo hace requestAccess). AVFoundation se
    carga con loadBundle y la clase por nombre: «import AVFoundation» de pyobjc falla con Python 3.12 (su framework
    de CoreMedia no carga)."""
    if sys.platform != "darwin":
        return None
    try:
        import objc
        objc.loadBundle("AVFoundation", {}, bundle_path="/System/Library/Frameworks/AVFoundation.framework")
        st = objc.lookUpClass("AVCaptureDevice").authorizationStatusForMediaType_("soun")  # AVMediaTypeAudio
        return ESTADOS_MICRO.get(int(st))
    except Exception:  # noqa: BLE001
        return None


def abrir_ajustes(que="micro"):
    """Ajustes del Sistema en el permiso `que` ("micro" o "sistema"). True si `open` lo ha aceptado. No pide nada: solo
    abre la pagina, donde el usuario activa Tenca."""
    try:
        return subprocess.run(["/usr/bin/open", AJUSTES[que]], timeout=10, capture_output=True).returncode == 0
    except (KeyError, OSError, subprocess.SubprocessError):
        return False
