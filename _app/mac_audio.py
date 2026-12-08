# -*- coding: utf-8 -*-
"""
Audio del sistema en macOS (lo que suena por altavoces o cascos: Teams, Zoom, el navegador…) con los «process taps» de
Core Audio, el equivalente Mac del loopback de WASAPI que usa recorder.py en Windows (en Mac soundcard no hace
loopback).

Un tap global estereo y privado (lo que suenan todos los procesos, sin silenciarlo) se mete en un dispositivo agregado
privado (solo lo ve este proceso) y ese agregado se lee con soundcard como si fuera un micro de 2 canales a 48 kHz. El
agregado puede llevar la salida predeterminada como subdispositivo principal (AGREGADO = "con_salida": da el reloj) o
solo el tap ("solo_tap"). El resto no cambia: FuenteSistema es un recorder.Source y mete los bloques en la misma linea
de tiempo (push) que el micro.

Permisos: macOS pregunta («Grabación de pantalla y audio del sistema» > «Solo audio del sistema») al ARRANCAR la lectura
del agregado, no al crearlo. Sin permiso no hay error: llegan ceros exactos (o, en la CI sin nadie que conteste el
aviso, la lectura no da datos o no arranca). Ceros tambien llegan si no suena nada, y «un proceso con la salida
abierta» no quiere decir que suene algo (una llamada con todos callados, un AudioContext abierto). Asi que la prueba
definitiva es un tono propio: esta grabadora emite por la salida predeterminada un tono que no se oye (TONO_*) y, como
el tap global no excluye a Tenca, con permiso el tap lo ve. Si no ve ni ese tono, falta el permiso.

Los process taps existen desde macOS 14.2; Tenca promete 14.4 o posterior. En 13 y 14.0-14.3 se graba solo el micro y
el estado de «sys» dice por que.

Todos los imports de pyobjc, soundcard y cffi van dentro de las funciones: este modulo se importa tambien en Linux y
Windows (los tests) sin ellos.
"""
import math
import os
import subprocess
import sys
import threading
import time
import uuid

import recorder
from mac_sistema import ESTADOS_MICRO, estado_micro  # noqa: F401 (aqui los usan ci_tap.py y los tests)

SR = recorder.SR
VERSION_MIN = (14, 4)
MOTIVO_VERSION = "Tu macOS no permite grabar el audio del sistema: actualiza a macOS 14.4 o posterior"
NOTA_SIN_PERMISO = ("Sin permiso de audio del sistema: Ajustes del Sistema > Privacidad y seguridad > Grabación de "
                    "pantalla y audio del sistema > activa Tenca en \"Solo audio del sistema\"")
NOTA_NO_ARRANCA = ("El audio del sistema no arranca: si macOS ha preguntado por el permiso de audio del sistema, "
                   "contesta al aviso (o activa Tenca en Ajustes del Sistema > Privacidad y seguridad > Grabación de "
                   "pantalla y audio del sistema)")
NOTA_SIN_DATOS = "El audio del sistema no da datos: se vuelve a intentar solo"
URL_AJUSTES = "x-apple.systempreferences:com.apple.preference.security?Privacy_AudioCapture"
SIMBOLOS = ("CATapDescription", "AudioHardwareCreateProcessTap", "AudioHardwareDestroyProcessTap",
            "AudioHardwareCreateAggregateDevice", "AudioHardwareDestroyAggregateDevice")

# Propiedades de Core Audio (FourCC) que pyobjc no trae como constantes y se leen con soundcard (cffi)
SISTEMA = 1                      # kAudioObjectSystemObject
P_UID = 0x75696420               # 'uid '  kAudioDevicePropertyDeviceUID
P_PROCESOS = 0x70727323          # 'prs#'  kAudioHardwarePropertyProcessObjectList (macOS 14.2+)
P_PID = 0x70706964               # 'ppid'  kAudioProcessPropertyPID
P_BUNDLE = 0x70626964            # 'pbid'  kAudioProcessPropertyBundleID
P_SALIDA_ACTIVA = 0x7069726f     # 'piro'  kAudioProcessPropertyIsRunningOutput
P_ENTRADA_ACTIVA = 0x70697269    # 'piri'  kAudioProcessPropertyIsRunningInput (el micro u otra entrada)
P_CONF = 0x736c6179              # 'slay'  kAudioDevicePropertyStreamConfiguration
ENTRADA = 0x696e7074             # 'inpt'  kAudioObjectPropertyScopeInput
MUTE_NO = 0                      # CATapUnmuted: lo que suena se sigue oyendo mientras se graba

# Agregado que se lee. "con_salida": la salida predeterminada es su subdispositivo principal (da el reloj); leerlo
# arranca tambien las ENTRADAS de esa salida si las tiene (en la CI, una salida con entrada da streams [2, 2]), y con
# unos AirPods eso puede pasarlos a HFP (el perfil de llamada: peor sonido mientras se graba). "solo_tap": sin
# subdispositivos, el tap solo. Si el agregado solo con el tap no se puede crear o no da datos, FuenteSistema vuelve a
# "con_salida". Se queda en "con_salida" hasta que mac/ci_tap.py (que prueba los dos y dice cual ha usado) mida
# "solo_tap" en todas las imagenes de macOS de la CI.
AGREGADO = "con_salida"
MODOS = ("con_salida", "solo_tap")

# Tono de prueba: 40 Hz a -60 dBFS durante 100 ms con fundidos de 25 ms. A 40 Hz los altavoces de un portatil no dan
# casi nada y el oido necesita ~50 dB SPL; -60 dBFS con el volumen al maximo se queda muy por debajo. Grave a proposito:
# unos cascos Bluetooth en modo llamada dejan la salida a 16 kHz, y un tono agudo no pasaria. El tap lo ve como
# muestras no nulas (en float, sin redondeo a cero). Se queda en la pista del sistema a -60 dBFS: no se oye.
TONO_HZ, TONO_DBFS, TONO_S, TONO_FUNDIDO_S = 40.0, -60.0, 0.1, 0.025
# Lo que llega al tap mientras puede estar llegando el tono y no pasa de aqui (12 dB por encima del tono) es el tono
# propio: prueba que el tap ve lo que suena, pero no que suene nada mas, y no se graba (FuenteSistema._es_tono)
TONO_TECHO = 4 * 10 ** (TONO_DBFS / 20)


def version_macos():
    """(mayor, menor, parche) de macOS; (0, 0, 0) fuera de Mac. Un Python enlazado con un SDK viejo ve «10.16» (modo
    de compatibilidad de Big Sur en adelante): entonces se pregunta a sw_vers una vez."""
    import platform
    v = platform.mac_ver()[0] or ""
    if v.startswith("10.16"):
        try:
            v = subprocess.run(["/usr/bin/sw_vers", "-productVersion"], capture_output=True, text=True,
                               timeout=5, env=dict(os.environ, SYSTEM_VERSION_COMPAT="0")).stdout.strip() or v
        except (OSError, subprocess.SubprocessError):
            pass
    partes = []
    for x in (v.split(".") + ["0", "0", "0"])[:3]:
        try:
            partes.append(int(x))
        except ValueError:
            partes.append(0)
    return tuple(partes)


def taps_disponibles():
    """(True, None) si se puede grabar el audio del sistema; si no, (False, motivo para la interfaz)."""
    if sys.platform != "darwin":
        return False, "el audio del sistema con process taps solo existe en macOS"
    if version_macos()[:2] < VERSION_MIN:
        return False, MOTIVO_VERSION
    try:
        import CoreAudio
    except Exception as e:  # pyobjc-framework-CoreAudio falta o no carga: se graba solo el micro
        return False, f"no se puede cargar Core Audio desde Python ({e.__class__.__name__}: {e})"[:200]
    faltan = [n for n in SIMBOLOS if not hasattr(CoreAudio, n)]
    if faltan:
        return False, f"esta version de pyobjc no trae {', '.join(faltan)}"
    return True, None


def _clave(k):
    # pyobjc da algunas claves del agregado como bytes (son #define de C): el diccionario las quiere como str
    return k.decode() if isinstance(k, bytes) else k


_CF = {}  # modulo cffi -> (ffi, CoreFoundation): CFRelease no esta en el cdef de soundcard


def _liberar_cf(n):
    """CFRelease de la direccion n. Las propiedades CFString de Core Audio siguen la regla «Copy»: quien las pide las
    libera, y soundcard no lo hace. Si no se puede (sin cffi), se pierde un CFString pequeño: mejor que romper."""
    try:
        import cffi
        if cffi not in _CF:
            ffi = cffi.FFI()
            ffi.cdef("void CFRelease(const void *cf);")
            _CF[cffi] = (ffi, ffi.dlopen("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"))
        ffi, cf = _CF[cffi]
        cf.CFRelease(ffi.cast("const void *", n))
    except Exception:
        pass


def _cfstring(ref):
    """str del CFStringRef que da soundcard.get_property (None si es NULL), y lo libera."""
    from soundcard import coreaudio as ca
    n = int(ca._ffi.cast("uintptr_t", ref[0]))
    if not n:  # un proceso sin bundle puede dar NULL: CFStringGetLength(NULL) tumbaria el proceso
        return None
    try:
        return ca._CoreAudio.CFString_to_str(ref)
    finally:
        _liberar_cf(n)


def salida_predeterminada():
    """(id, uid, nombre) de la salida predeterminada (soundcard por cffi, dentro de este proceso). Lanza si no hay."""
    from soundcard import coreaudio as ca
    spk = ca.default_speaker()
    uid = _cfstring(ca._CoreAudio.get_property(spk.id, P_UID, "CFStringRef"))
    return spk.id, uid, spk.name


def id_salida():
    """Solo el id de la salida predeterminada: lo que se mira cada CHECK_S (sin crear CFStrings)."""
    from soundcard import coreaudio as ca
    return ca.default_speaker().id


def procesos_con_salida(excluir_pid=None):
    """[(pid, bundle_id)] de los procesos con la salida ABIERTA ahora (kAudioProcessPropertyIsRunningOutput: no quiere
    decir que suene algo). Se pregunta a Core Audio dentro de este proceso y no pide permisos. Nunca un proceso nuevo
    por consulta: sondear Core Audio lanzando un proceso cada pocos segundos dejo colgado powerd en macOS 15 (se vio en
    otra app)."""
    from soundcard import coreaudio as ca
    get = ca._CoreAudio.get_property
    out = []
    for p in list(get(SISTEMA, P_PROCESOS, "AudioObjectID")):
        try:
            if not get(p, P_SALIDA_ACTIVA, "UInt32")[0]:
                continue
            pid = int(get(p, P_PID, "SInt32")[0])
        except Exception:  # el proceso se ha ido entre la lista y la consulta
            continue
        if excluir_pid is not None and pid == excluir_pid:
            continue
        try:
            bid = _cfstring(get(p, P_BUNDLE, "CFStringRef")) or None
        except Exception:  # sin bundle (afplay, un binario suelto)
            bid = None
        out.append((pid, bid))
    return out


def procesos_con_micro(excluir_pid=None):
    """[(pid, bundle_id)] de los procesos con una ENTRADA de audio abierta ahora (el micro: una llamada de Zoom, Meet en
    el navegador…), para el aviso «● Grabar» (recording.mic_meeting_app). Lo mismo que procesos_con_salida con
    kAudioProcessPropertyIsRunningInput: Core Audio dentro de este proceso, sin permisos (medido el 04/12 y el
    08/12/2026 en macOS 26.5.1 Intel: la lectura no abre ningun aviso) y sin lanzar un proceso por consulta."""
    from soundcard import coreaudio as ca
    get = ca._CoreAudio.get_property
    out = []
    for p in list(get(SISTEMA, P_PROCESOS, "AudioObjectID")):
        try:
            if not get(p, P_ENTRADA_ACTIVA, "UInt32")[0]:
                continue
            pid = int(get(p, P_PID, "SInt32")[0])
        except Exception:  # el proceso se ha ido entre la lista y la consulta
            continue
        if excluir_pid is not None and pid == excluir_pid:
            continue
        try:
            bid = _cfstring(get(p, P_BUNDLE, "CFStringRef")) or None
        except Exception:
            bid = None
        out.append((pid, bid))
    return out


def canales_entrada(dev_id):
    """Canales de entrada de cada stream del dispositivo (soundcard solo mira el primer stream)."""
    from soundcard import coreaudio as ca
    bl = ca._CoreAudio.get_property(dev_id, P_CONF, "AudioBufferList", scope=ENTRADA)
    if not len(bl):
        return []
    b = bl[0]
    return [int(b.mBuffers[i].mNumberChannels) for i in range(b.mNumberBuffers)]


def canales_del_tap(agg_id):
    """Los canales del agregado que son el tap, para soundcard: 2 o [i, i + 1]. El agregado junta las entradas de su
    subdispositivo (la salida predeterminada) y detras las del tap. Con altavoces (sin entradas) o con el agregado solo
    del tap son los 2 unicos canales; con unos cascos con micro (AirPods, USB) o un dispositivo de loopback delante van
    las entradas de ese dispositivo, que no son lo que suena (el micro de los cascos, o una copia de lo que suena que no
    pasa por el permiso): se toman los 2 ultimos. El orden «subdispositivos y luego taps» lo comprueba mac/ci_tap.py."""
    total = sum(canales_entrada(agg_id))
    if total < 2:
        raise OSError(f"el agregado del tap tiene {total} canales de entrada")
    return 2 if total == 2 else [total - 2, total - 1]


class Tap:
    """Tap global estereo privado + agregado privado que lo expone como entrada. Context manager: al salir (y si algo
    falla a medias al crear) se destruye en orden inverso: primero el agregado, luego el tap.

    tap = Tap(); with tap: soundcard.coreaudio._Microphone(id=tap.agg_id).recorder(…)

    modo: "con_salida" (la salida predeterminada como subdispositivo principal) o "solo_tap" (ver AGREGADO)."""

    def __init__(self, uid_salida=None, nombre="Tenca", modo="con_salida"):
        if modo not in MODOS:
            raise ValueError(f"modo de agregado desconocido: {modo}")
        self.uid_salida, self.nombre, self.modo = uid_salida, nombre, modo
        self.tap_id = self.agg_id = None
        self.tap_uid = self.agg_uid = None

    def __enter__(self):
        try:
            self._crear()
        except BaseException:
            self.cerrar()
            raise
        return self

    def __exit__(self, *a):
        self.cerrar()

    def _crear(self):
        import CoreAudio as C
        import Foundation
        if self.uid_salida is None and self.modo == "con_salida":
            self.uid_salida = salida_predeterminada()[1]
        desc = C.CATapDescription.alloc().initStereoGlobalTapButExcludeProcesses_([])
        desc.setName_(f"{self.nombre} (audio del sistema)")
        desc.setUUID_(Foundation.NSUUID.UUID())
        desc.setPrivate_(True)            # solo lo ve este proceso
        desc.setMuteBehavior_(MUTE_NO)    # quien escucha la reunion la sigue oyendo
        err, tap_id = C.AudioHardwareCreateProcessTap(desc, None)
        if err or not tap_id:
            raise OSError(f"AudioHardwareCreateProcessTap: OSStatus {err}")
        self.tap_id, self.tap_uid = tap_id, str(desc.UUID().UUIDString())
        self.agg_uid = f"tenca-tap-{uuid.uuid4()}"
        sub_tap = {_clave(C.kAudioSubTapUIDKey): self.tap_uid}
        conf = {
            _clave(C.kAudioAggregateDeviceNameKey): f"{self.nombre} (audio del sistema)",
            _clave(C.kAudioAggregateDeviceUIDKey): self.agg_uid,
            _clave(C.kAudioAggregateDeviceIsPrivateKey): True,
            _clave(C.kAudioAggregateDeviceIsStackedKey): False,
            # el tap empieza a dar audio en cuanto se lee el agregado (sin esto hay que arrancarlo aparte)
            _clave(C.kAudioAggregateDeviceTapAutoStartKey): True,
            _clave(C.kAudioAggregateDeviceTapListKey): [sub_tap],
        }
        if self.modo == "con_salida":
            # la salida predeterminada da el reloj: el tap va a su ritmo y su deriva se compensa
            conf[_clave(C.kAudioAggregateDeviceMainSubDeviceKey)] = self.uid_salida
            conf[_clave(C.kAudioAggregateDeviceSubDeviceListKey)] = [{_clave(C.kAudioSubDeviceUIDKey): self.uid_salida}]
            sub_tap[_clave(C.kAudioSubTapDriftCompensationKey)] = True
        err, agg_id = C.AudioHardwareCreateAggregateDevice(conf, None)
        if err or not agg_id:
            raise OSError(f"AudioHardwareCreateAggregateDevice: OSStatus {err}")
        self.agg_id = agg_id

    def cerrar(self):
        """Destruye lo que se haya creado, en orden inverso. Un fallo al destruir uno no deja vivo el otro."""
        import CoreAudio as C
        errores = []
        if self.agg_id:
            try:
                C.AudioHardwareDestroyAggregateDevice(self.agg_id)
            except Exception as e:
                errores.append(e)
            self.agg_id = None
        if self.tap_id:
            try:
                C.AudioHardwareDestroyProcessTap(self.tap_id)
            except Exception as e:
                errores.append(e)
            self.tap_id = None
        return errores


class DetectorCeros:
    """¿Hay que sospechar del permiso? Sin permiso, macOS no da error: el tap entrega ceros EXACTOS. Pero un sistema
    callado tambien da ceros exactos, asi que solo se sospecha con SEG segundos seguidos de ceros exactos mientras algun
    proceso tiene la salida abierta. Eso tampoco prueba nada (salida abierta no es «suena algo»): FuenteSistema lo
    confirma con el tono propio. Cualquier muestra no nula prueba que hay permiso: «ok» y la cuenta vuelve a cero. Si no
    se sabe si hay salidas abiertas (la consulta fallo), no se concluye nada.

    estado: None (aun no se sabe), "ok" o "sin_permiso" (sospecha)."""

    SEG = 4.0

    def __init__(self, seg=SEG):
        self.seg, self.ceros_s, self.estado = seg, 0.0, None

    def feed(self, pico, dur_s, suena):
        """pico: maximo absoluto del trozo; dur_s: su duracion; suena: True/False/None (algun proceso con la salida
        abierta, o no se sabe). Devuelve el estado."""
        if pico > 0.0:
            self.ceros_s, self.estado = 0.0, "ok"
        elif suena is True:
            self.ceros_s += dur_s
            if self.ceros_s >= self.seg:
                self.estado = "sin_permiso"
        elif suena is False:  # nadie suena: los ceros son lo normal; la cuenta exige ceros CON alguien sonando
            self.ceros_s = 0.0
        return self.estado


def senal_tono(sr=SR):
    """El tono de prueba (mono float32): TONO_HZ a TONO_DBFS, TONO_S con fundidos de coseno (sin chasquido)."""
    import numpy as np
    n, f = int(TONO_S * sr), int(TONO_FUNDIDO_S * sr)
    t = np.arange(n) / sr
    x = 10 ** (TONO_DBFS / 20) * np.sin(2 * math.pi * TONO_HZ * t)
    rampa = 0.5 - 0.5 * np.cos(math.pi * np.arange(f) / f)
    x[:f] *= rampa
    x[n - f:] *= rampa[::-1]
    return x.astype(np.float32)


class Tono:
    """Emite el tono de prueba una vez por la salida predeterminada desde ESTE proceso (no afplay: seria otro proceso,
    y lo que se prueba es que el tap ve lo que suena; el tap global no excluye a Tenca). En un hilo aparte: abrir la
    salida es Core Audio y puede tardar o colgarse; quien lo usa solo mira inicio (monotonic en que empezo a sonar) y
    error. Se puede repetir: un objeto por tono."""

    def __init__(self):
        self.pedido, self.inicio, self.error, self.fin = time.monotonic(), None, None, False
        threading.Thread(target=self._emitir, daemon=True, name="tenca-tono").start()

    def _emitir(self):
        try:
            from soundcard import coreaudio as ca
            x = senal_tono()
            with ca.default_speaker().player(samplerate=SR, blocksize=FuenteSistema.BLOQUE) as p:
                # inicio antes de play: el tap podria entregar el tono antes de que este hilo vuelva de play(), y quien
                # lee necesita inicio para reconocerlo como el tono propio
                self.inicio = time.monotonic()
                p.play(x, wait=False)  # wait=True espera sin tope a que la unidad se lo lleve
                time.sleep(TONO_S + 0.2)  # que suene entero antes de parar la unidad
        except Exception as e:
            self.error = f"{e.__class__.__name__}: {e}"[:200]
        finally:
            self.fin = True

    def puede_llegar(self, ahora, margen):
        """¿Puede estar llegando ahora este tono al tap? Desde que empieza a sonar hasta TONO_S + margen despues (lo
        que tarde el tap en entregarlo)."""
        return self.inicio is not None and ahora - self.inicio <= TONO_S + margen


def _hay_datos(r):
    """¿Tiene el recorder de soundcard algun bloque esperando? En Mac, record() espera SIN TOPE a que Core Audio
    entregue el siguiente (un Event sin timeout): si la lectura se para (se quita la salida que da el reloj al agregado,
    unos AirPods que se duermen), no vuelve nunca y el hilo ya no puede ni pararse. Asi que solo se llama a record()
    cuando hay algo en su cola (el callback de Core Audio solo añade; quien saca es este hilo). Con otra version de
    soundcard sin esa cola, se llama como siempre."""
    q = getattr(r, "_queue", None)
    return q is None or len(q) > 0


class FuenteSistema(recorder.Source):
    """El audio del sistema en Mac como una fuente mas de la grabadora: un tap global (en Mac no hay «todas las
    salidas» ni una salida concreta: el tap capta lo que suena salga por donde salga). Cada CHECK_S mira si ha cambiado
    la salida predeterminada (cascos que se conectan o se quitan) y rehace tap y agregado, porque el agregado toma el
    reloj de la salida con la que se creo.

    Permiso (permiso: None = aun no se sabe, True = visto audio en esta grabacion, False = falta seguro). Mientras no se
    sepa, al empezar a leer cada tap suena el tono propio: si el tap lo ve (o cualquier otra muestra no nula), hay
    permiso y ya no se sospecha mas en esta grabacion. Si no lo ve en VENTANA_S, se rehace el tap una vez (un tap
    tambien puede quedarse dando ceros con permiso: visto en macOS 26) y se prueba otra vez; si tampoco, falta el
    permiso, y se rehace el tap cada REINTENTO_S (el doble cada vez, hasta REINTENTO_MAX_S) por si el usuario lo
    concede: asi se recupera sin perder la grabacion. Si el tono no se puede emitir, se decide como antes: ceros con
    alguna salida abierta (DetectorCeros), rehacer una vez y concluir.

    Ninguna llamada a Core Audio que pueda colgarse (abrir y cerrar la lectura del agregado) para el hilo: van en otro
    hilo con espera vigilada, y si no vuelven el estado lo dice y la parada se atiende igual."""

    DETECTOR_S = 1.0
    BLOQUE = 480  # 10 ms a 48 kHz, como en Windows
    # Con el agregado en marcha llegan bloques cada 10 ms aunque no suene nada (ceros): tanto sin ninguno es que la
    # lectura se ha atascado y se rehace el tap. Si vuelve a pasar se espera el doble cada vez (hasta SIN_DATOS_MAX_S).
    SIN_DATOS_S, SIN_DATOS_MAX_S = 10.0, 60.0
    VENTANA_S = 1.5         # desde que empieza a sonar el tono, lo que se espera a verlo en el tap
    MIN_PRUEBA_S = 0.5      # audio leido en esa ventana para que «no lo ha visto» valga
    TONO_TOPE_S = 3.0       # si el tono no empieza a sonar en este tiempo, la prueba no vale
    REINTENTO_S, REINTENTO_MAX_S = 15.0, 60.0
    ARRANQUE_S = 5.0        # la lectura no arranca en este tiempo: el estado lo dice (y se sigue esperando)
    CIERRE_S = 5.0          # parar la lectura y destruir el tap: si no vuelve, se deja en su hilo

    def __init__(self, log=None, modo=None):
        super().__init__("sys", "default")
        self.log = log or (lambda msg: None)
        self.modo = modo or AGREGADO
        self.detector = DetectorCeros()
        self.permiso = None
        self.sin_permiso = False
        self.diag = None     # None, "no_arranca", "sin_datos" o "datos": lo ultimo que se sabe de la lectura
        self.rehechos = 0    # veces que se ha rehecho el tap por un cambio de salida (para el log y los tests)
        self.suena = []      # ultimos procesos con salida abierta vistos (para el log)
        self.canales = 2     # canales del agregado que son el tap (canales_del_tap)
        self.prueba = None   # {"tono": Tono, "motivo": "inicio"/"sospecha"/"atasco", "n": muestras leidas}
        self.ultimo_tono = None  # el ultimo Tono emitido (su cola sigue llegando al tap despues de resolver la prueba)
        self.tono_ok_tap = False  # este tap ya ha visto el tono propio: en este tap no hacen falta mas tonos
        self.tonos = []      # (motivo, visto o None si no valio) de cada prueba, para el log y la CI
        self.tono_roto = False
        self.rehecho_por_ceros = False  # una vez por episodio: el tap se rehace antes de concluir «sin permiso»
        # con permiso ya visto: tap atascado, una vez por episodio. El episodio solo lo cierra el audio de verdad (o un
        # tap nuevo por cambio de salida), nunca el tono propio
        self.atasco_probado = self.atasco_rehecho = False
        self.reintento_s, self.proximo_reintento = self.REINTENTO_S, None
        self.sin_datos_s = self.SIN_DATOS_S

    def run(self):
        from soundcard import coreaudio as ca
        while not self.stopping:
            tap = r = None
            fallo = False
            try:
                salida, uid, nombre = salida_predeterminada()
                tap = self._crear_tap(uid)
                self.canales = canales_del_tap(tap.agg_id)
                r = self._abrir(ca._Microphone(id=tap.agg_id), tap)
                if r is None:  # parada mientras esperaba: el hilo que abre se queda el tap y lo cierra si vuelve
                    tap = None
                    break
                self.name, self.error = nombre, None
                por = self._leer(r, salida)
                if por == "sin datos":
                    self.diag = "sin_datos"
                    self.log(f"audio del sistema: {self.sin_datos_s:.0f} s sin ningun bloque del agregado: se "
                             "rehace el tap")
                    self.sin_datos_s = min(self.sin_datos_s * 2, self.SIN_DATOS_MAX_S)
                    if self.modo == "solo_tap":
                        self.modo = "con_salida"
                        self.log("audio del sistema: el agregado solo con el tap no da datos: se usa el de la salida")
                elif por == "reintento":
                    self.log("audio del sistema: sigue sin permiso: se rehace el tap por si se ha concedido")
            except Exception as e:  # sin salida de audio, un fallo de Core Audio…: se reintenta
                self.error = f"{e.__class__.__name__}: {e}"[:200]
                fallo = True
            finally:
                self._cerrar(r, tap)
            if fallo:
                time.sleep(1.0)

    def _crear_tap(self, uid):
        try:
            return Tap(uid_salida=uid, modo=self.modo).__enter__()
        except Exception as e:
            if self.modo != "solo_tap":
                raise
            self.modo = "con_salida"
            self.log(f"audio del sistema: no se puede crear el agregado solo con el tap ({e}): se usa el de la salida")
            return Tap(uid_salida=uid, modo=self.modo).__enter__()

    def _abrir(self, mic, tap):
        """Abre y arranca la lectura del agregado en otro hilo (Core Audio puede quedarse esperando: en la CI, sin nadie
        que conteste el aviso de permiso, no vuelve). Devuelve el recorder, None si se ha pedido parar mientras
        esperaba (entonces ese hilo, si algun dia vuelve, cierra la lectura y destruye el tap), o lanza su error."""
        caja, lock = {}, threading.Lock()

        def abrir():
            try:
                rec = mic.recorder(samplerate=SR, channels=self.canales, blocksize=self.BLOQUE)
                res = ("r", rec.__enter__())
            except BaseException as e:  # noqa: BLE001 (se relanza en el hilo de la fuente)
                res = ("e", e)
            with lock:
                caja["res"] = res
                abandonado = caja.get("abandonado")
            if abandonado:
                self._cerrar_ya(res[1] if res[0] == "r" else None, tap)

        h = threading.Thread(target=abrir, daemon=True, name="tenca-abrir-tap")
        h.start()
        t0 = time.monotonic()
        while True:
            h.join(0.05)
            with lock:
                res = caja.get("res")
                if res is None and self.stopping:
                    caja["abandonado"] = True
                    self.log("audio del sistema: se para con la lectura del agregado sin arrancar")
                    return None
            if res is not None:
                break
            if time.monotonic() - t0 > self.ARRANQUE_S and self.diag != "no_arranca":
                self.diag = "no_arranca"
                self.log(f"⚠ audio del sistema: la lectura del agregado no arranca en {self.ARRANQUE_S:.0f} s "
                         "(¿un aviso de permiso esperando?): se sigue esperando")
        if res[0] == "e":
            raise res[1]
        if self.diag == "no_arranca":
            self.diag = None
            self.log("audio del sistema: la lectura del agregado ha arrancado")
        return res[1]

    @staticmethod
    def _cerrar_ya(r, tap):
        # orden de cierre: primero se para la lectura y luego se destruyen agregado y tap
        try:
            if r is not None:
                r.__exit__(None, None, None)
        except Exception:
            pass
        finally:
            if tap is not None:
                tap.cerrar()

    def _cerrar(self, r, tap):
        """Para la lectura y destruye el tap en otro hilo con tope (CIERRE_S): si Core Audio no vuelve, se queda ahi
        (en orden: no se destruye el tap con la lectura a medio parar) y la fuente sigue."""
        if r is None and tap is None:
            return
        h = threading.Thread(target=self._cerrar_ya, args=(r, tap), daemon=True, name="tenca-cerrar-tap")
        h.start()
        h.join(self.CIERRE_S)
        if h.is_alive():
            self.log(f"⚠ audio del sistema: parar la lectura del agregado no vuelve en {self.CIERRE_S:.0f} s: se "
                     "deja en su hilo")

    def _leer(self, r, salida):
        """Lee del agregado y empuja a la linea de tiempo hasta que se pare, cambie la salida predeterminada ("salida"),
        haya que rehacer el tap por ceros ("ceros"), toque reintentar sin permiso ("reintento") o deje de llegar audio
        ("sin datos")."""
        import numpy as np
        checked = ultimo = time.monotonic()
        pico, n = 0.0, 0
        self.prueba = None  # una prueba es de un tap: la de uno anterior (p. ej. sin datos) ya no vale
        self.tono_ok_tap = False
        if self.permiso is not True and not self.tono_roto:
            self._probar("inicio")
        while not self.stopping:
            d = r.record(numframes=None) if _hay_datos(r) else None
            ahora = time.monotonic()
            if ahora - checked > self.CHECK_S:
                checked = ahora
                if id_salida() != salida:
                    self.rehechos += 1
                    self.tono_roto = False  # el tono pudo fallar por la salida de antes: con la nueva se reintenta
                    self.atasco_probado = self.atasco_rehecho = False  # el tap nuevo tambien se puede atascar
                    self.log("audio del sistema: ha cambiado la salida predeterminada, se rehace el tap")
                    return "salida"
            por = self._vigilar(ahora)
            if por:
                return por
            if d is None or not len(d):
                if ahora - ultimo > self.sin_datos_s:
                    return "sin datos"
                if ahora - ultimo > self.ARRANQUE_S:  # el estado lo dice antes de rehacer el tap
                    self.diag = "sin_datos"
                time.sleep(0.005)
                continue
            ultimo, self.sin_datos_s, self.diag = ahora, self.SIN_DATOS_S, "datos"
            d = np.asarray(d, np.float32)
            if d.ndim == 1:
                d = d[:, None]
            d = np.repeat(d, 2, axis=1) if d.shape[1] == 1 else d[:, :2]
            pk = float(np.abs(d).max())
            if pk > 0.0 and self._es_tono(pk, ahora):
                # el tono propio: no se graba (el bloque solo lleva el tono y, como mucho, algo por debajo de
                # TONO_TECHO) y para el detector de ceros cuenta como silencio. Bajo audio de verdad mas fuerte se
                # queda, tapado: -60 dBFS a 40 Hz
                d, pk = np.zeros_like(d), 0.0
                self._tono_visto()
            self.push(d)
            if self.prueba is not None and self.prueba["tono"].inicio is not None:
                self.prueba["n"] += len(d)
            if pk > 0.0:
                self._hay_audio()
            pico, n = max(pico, pk), n + len(d)
            if n >= self.DETECTOR_S * SR:
                if self._detectar(pico, n / SR):
                    return "ceros"
                pico, n = 0.0, 0
        return None

    def _probar(self, motivo):
        self.ultimo_tono = Tono()
        self.prueba = {"tono": self.ultimo_tono, "motivo": motivo, "n": 0}

    def _es_tono(self, pk, ahora):
        """¿Es el tono propio lo que acaba de llegar? Mientras puede estar llegando y sin pasar de TONO_TECHO."""
        t = self.ultimo_tono
        return t is not None and pk <= TONO_TECHO and t.puede_llegar(ahora, self.VENTANA_S)

    def _tono_visto(self):
        """El tap ve el tono propio: hay permiso y este tap no esta atascado, pero eso no dice que suene nada mas. Asi
        que no cierra el episodio de ceros: si lo cerrara, cada prueba dejaria lista la siguiente (en una llamada con
        todos callados, un tono cada DetectorCeros.SEG sin fin). Y en este tap ya no se emiten mas tonos."""
        self.tono_ok_tap = True
        self._permiso_visto()

    def _hay_audio(self):
        """Audio de verdad (una muestra no nula que no es el tono propio): hay permiso y el tap no esta atascado.
        Resuelve la prueba que hubiera y cierra los episodios de ceros."""
        self._permiso_visto()
        self.rehecho_por_ceros = self.atasco_probado = self.atasco_rehecho = False

    def _permiso_visto(self):
        if self.prueba is not None:
            self.tonos.append((self.prueba["motivo"], True))
            self.prueba = None
        antes = self.sin_permiso
        self.permiso, self.sin_permiso = True, False
        self.reintento_s, self.proximo_reintento = self.REINTENTO_S, None
        if antes:
            self.log("audio del sistema: vuelve a llegar audio (hay permiso)")

    def _vigilar(self, ahora):
        """Resuelve la prueba del tono cuando toca y, sin permiso, dice cuando rehacer el tap. Devuelve el motivo para
        salir de _leer o None."""
        p = self.prueba
        if p is not None:
            t = p["tono"]
            if t.error is not None or (t.inicio is None and ahora - t.pedido > self.TONO_TOPE_S):
                self.prueba, self.tono_roto = None, True
                self.tonos.append((p["motivo"], None))
                self.log(f"audio del sistema: no se puede emitir el tono de prueba ({t.error or 'no empieza a sonar'})"
                         ": se decide solo por los ceros")
                if p["motivo"] == "sospecha":
                    return self._no_visto("sospecha")
            elif (t.inicio is not None and ahora - t.inicio > self.VENTANA_S
                  and p["n"] >= self.MIN_PRUEBA_S * SR):
                self.prueba = None
                self.tonos.append((p["motivo"], False))
                return self._no_visto(p["motivo"])
        if self.sin_permiso and self.proximo_reintento is not None and ahora >= self.proximo_reintento:
            self.reintento_s = min(self.reintento_s * 2, self.REINTENTO_MAX_S)
            self.proximo_reintento = ahora + self.reintento_s
            return "reintento"
        return None

    def _no_visto(self, motivo):
        """El tap no ha visto el tono propio (o, sin tono, ceros con salidas abiertas). "ceros" si hay que rehacer el
        tap; None si no."""
        if motivo == "atasco":  # con permiso ya visto en esta grabacion: no es el permiso, es el tap
            if self.atasco_rehecho:
                return None
            self.atasco_rehecho = True
            self.log("audio del sistema: el tap no ve el tono de prueba: se rehace el tap por si se ha atascado")
            return "ceros"
        if not self.rehecho_por_ceros:
            self.rehecho_por_ceros = True
            self.log("audio del sistema: el tap no ve ni el tono de prueba: se rehace el tap por si se ha atascado "
                     "(antes de concluir que falta el permiso)")
            return "ceros"
        if not self.sin_permiso:
            self.permiso, self.sin_permiso = False, True
            self.reintento_s = self.REINTENTO_S
            self.proximo_reintento = time.monotonic() + self.reintento_s
            quien = ", ".join(b or f"pid {p}" for p, b in self.suena[:5])
            como = f"mientras suena {quien or 'algo'}" if self.tono_roto else "tambien con el tono de prueba sonando"
            self.log(f"⚠ audio del sistema: solo ceros, {como}: falta el permiso de audio del sistema")
        return None

    def _detectar(self, pico, dur_s):
        """Alimenta el detector de ceros; si sospecha, lanza la prueba del tono (o, sin tono, decide como antes). True
        si hay que rehacer el tap ya."""
        suena = None
        if pico == 0.0:  # solo hace falta saber quien suena cuando llegan ceros
            try:
                self.suena = procesos_con_salida(excluir_pid=os.getpid())
                suena = bool(self.suena)
            except Exception:
                suena = None
        if self.detector.feed(pico, dur_s, suena) != "sin_permiso":
            return False
        self.detector = DetectorCeros(self.detector.seg)  # se vuelve a contar
        if self.sin_permiso or self.prueba is not None:
            return False
        if self.permiso is True:  # el permiso ya se vio: solo puede ser un tap atascado (una prueba por episodio, y
            if not (self.atasco_probado or self.tono_ok_tap):  # ninguna en un tap que ya ha visto el tono propio)
                self.atasco_probado = True
                self._probar("atasco")
            return False
        if self.tono_roto:
            return self._no_visto("sospecha") == "ceros"
        self._probar("sospecha")
        return False

    def status(self):
        st = super().status()
        nota = None
        if self.sin_permiso:
            st["sin_permiso"] = True
            nota = NOTA_SIN_PERMISO
        elif self.diag == "no_arranca":
            nota = NOTA_NO_ARRANCA
        elif self.diag == "sin_datos":
            nota = NOTA_SIN_DATOS
        if nota:
            st["note"] = f"{nota} · {st['note']}" if st.get("note") else nota
        return st


def estado_sin_sistema(motivo):
    """Estado de «sys» cuando no se puede grabar el audio del sistema (macOS viejo): solo se graba el micro."""
    return {"name": None, "db": -100, "error": motivo, "note": None, "lost": 0}


def abrir_ajustes_audio():
    """Abre Ajustes del Sistema en el permiso de audio del sistema. True si `open` lo ha aceptado."""
    try:
        return subprocess.run(["/usr/bin/open", URL_AJUSTES], timeout=10, capture_output=True).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
