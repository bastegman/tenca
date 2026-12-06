# -*- coding: utf-8 -*-
"""
Audio del sistema en macOS (lo que suena por altavoces o cascos: Teams, Zoom, el navegador…) con los «process taps» de
Core Audio, el equivalente Mac del loopback de WASAPI que usa recorder.py en Windows (en Mac soundcard no hace
loopback).

Un tap global estereo y privado (lo que suenan todos los procesos, sin silenciarlo) se mete en un dispositivo agregado
privado (solo lo ve este proceso) con la salida predeterminada como subdispositivo principal, y ese agregado se lee
con soundcard como si fuera un micro de 2 canales a 48 kHz. El resto no cambia: FuenteSistema es un recorder.Source y
mete los bloques en la misma linea de tiempo (push) que el micro.

Permisos: macOS pregunta («Grabación de pantalla y audio del sistema» > «Solo audio del sistema») al ARRANCAR la lectura
del agregado, no al crearlo. Sin permiso no hay error: llegan ceros exactos. Pero tambien llegan ceros si no suena nada,
asi que «ceros» solo quiere decir «sin permiso» si a la vez algun proceso tiene la salida activa (DetectorCeros).

Los process taps existen desde macOS 14.2; Tenca promete 14.4 o posterior. En 13 y 14.0-14.3 se graba solo el micro y
el estado de «sys» dice por que.

Todos los imports de pyobjc y soundcard van dentro de las funciones: este modulo se importa tambien en Linux y Windows
(los tests) sin ellos.
"""
import os
import subprocess
import sys
import time
import uuid

import recorder

SR = recorder.SR
VERSION_MIN = (14, 4)
MOTIVO_VERSION = "Tu macOS no permite grabar el audio del sistema: actualiza a macOS 14.4 o posterior"
NOTA_SIN_PERMISO = ("Sin permiso de audio del sistema: Ajustes del Sistema > Privacidad y seguridad > Grabación de "
                    "pantalla y audio del sistema > activa Tenca en \"Solo audio del sistema\"")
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
P_CONF = 0x736c6179              # 'slay'  kAudioDevicePropertyStreamConfiguration
ENTRADA = 0x696e7074             # 'inpt'  kAudioObjectPropertyScopeInput
MUTE_NO = 0                      # CATapUnmuted: lo que suena se sigue oyendo mientras se graba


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


def salida_predeterminada():
    """(id, uid, nombre) de la salida predeterminada (soundcard por cffi, dentro de este proceso). Lanza si no hay."""
    from soundcard import coreaudio as ca
    spk = ca.default_speaker()
    uid = ca._CoreAudio.CFString_to_str(ca._CoreAudio.get_property(spk.id, P_UID, "CFStringRef"))
    return spk.id, uid, spk.name


def id_salida():
    """Solo el id de la salida predeterminada: lo que se mira cada CHECK_S (sin crear CFStrings que soundcard no
    libera)."""
    from soundcard import coreaudio as ca
    return ca.default_speaker().id


def procesos_con_salida(excluir_pid=None):
    """[(pid, bundle_id)] de los procesos que estan sacando audio ahora (kAudioProcessPropertyIsRunningOutput).
    Se pregunta a Core Audio dentro de este proceso y no pide permisos. Nunca un proceso nuevo por consulta: sondear
    Core Audio lanzando un proceso cada pocos segundos dejo colgado powerd en macOS 15 (se vio en otra app)."""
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
            bid = ca._CoreAudio.CFString_to_str(get(p, P_BUNDLE, "CFStringRef")) or None
        except Exception:  # sin bundle (afplay, un binario suelto)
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
    subdispositivo (la salida predeterminada) y detras las del tap. Con altavoces (sin entradas) el tap son los 2 unicos
    canales; con unos cascos con micro (AirPods, USB) o un dispositivo de loopback delante van las entradas de ese
    dispositivo, que no son lo que suena (el micro de los cascos, o una copia de lo que suena que no pasa por el
    permiso): se toman los 2 ultimos. El orden «subdispositivos y luego taps» lo comprueba mac/ci_tap.py en la CI."""
    total = sum(canales_entrada(agg_id))
    if total < 2:
        raise OSError(f"el agregado del tap tiene {total} canales de entrada")
    return 2 if total == 2 else [total - 2, total - 1]


class Tap:
    """Tap global estereo privado + agregado privado que lo expone como entrada. Context manager: al salir (y si algo
    falla a medias al crear) se destruye en orden inverso: primero el agregado, luego el tap.

    tap = Tap(); with tap: soundcard.coreaudio._Microphone(id=tap.agg_id).recorder(…)"""

    def __init__(self, uid_salida=None, nombre="Tenca"):
        self.uid_salida, self.nombre = uid_salida, nombre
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
        if self.uid_salida is None:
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
        conf = {
            _clave(C.kAudioAggregateDeviceNameKey): f"{self.nombre} (audio del sistema)",
            _clave(C.kAudioAggregateDeviceUIDKey): self.agg_uid,
            # la salida predeterminada da el reloj: el tap va a su ritmo y la deriva del tap se compensa (abajo)
            _clave(C.kAudioAggregateDeviceMainSubDeviceKey): self.uid_salida,
            _clave(C.kAudioAggregateDeviceIsPrivateKey): True,
            _clave(C.kAudioAggregateDeviceIsStackedKey): False,
            # el tap empieza a dar audio en cuanto se lee el agregado (sin esto hay que arrancarlo aparte)
            _clave(C.kAudioAggregateDeviceTapAutoStartKey): True,
            _clave(C.kAudioAggregateDeviceSubDeviceListKey): [{_clave(C.kAudioSubDeviceUIDKey): self.uid_salida}],
            _clave(C.kAudioAggregateDeviceTapListKey): [{_clave(C.kAudioSubTapDriftCompensationKey): True,
                                                         _clave(C.kAudioSubTapUIDKey): self.tap_uid}],
        }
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
    """¿Falta el permiso del audio del sistema? Sin permiso, macOS no da error: el tap entrega ceros EXACTOS. Pero un
    sistema callado tambien da ceros exactos, asi que solo se concluye «sin_permiso» con SEG segundos seguidos de ceros
    exactos mientras algun proceso tiene la salida activa. Cualquier muestra no nula prueba que hay permiso: «ok» y la
    cuenta vuelve a cero. Si no se sabe si suena algo (la consulta fallo), no se concluye nada.

    estado: None (aun no se sabe), "ok" o "sin_permiso"."""

    SEG = 4.0

    def __init__(self, seg=SEG):
        self.seg, self.ceros_s, self.estado = seg, 0.0, None

    def feed(self, pico, dur_s, suena):
        """pico: maximo absoluto del trozo; dur_s: su duracion; suena: True/False/None (algun proceso con la salida
        activa, o no se sabe). Devuelve el estado."""
        if pico > 0.0:
            self.ceros_s, self.estado = 0.0, "ok"
        elif suena is True:
            self.ceros_s += dur_s
            if self.ceros_s >= self.seg:
                self.estado = "sin_permiso"
        elif suena is False:  # nadie suena: los ceros son lo normal; la cuenta exige ceros CON alguien sonando
            self.ceros_s = 0.0
        return self.estado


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
    reloj de la salida con la que se creo. Cada DETECTOR_S de audio alimenta el detector de ceros."""

    DETECTOR_S = 1.0
    BLOQUE = 480  # 10 ms a 48 kHz, como en Windows
    # Con el agregado en marcha llegan bloques cada 10 ms aunque no suene nada (ceros): tanto sin ninguno es que la
    # lectura se ha atascado y se rehace el tap. Si vuelve a pasar se espera el doble cada vez (hasta SIN_DATOS_MAX_S):
    # no se sabe si mientras macOS enseña el aviso de permiso la lectura da ceros o nada, y rehacer el tap en bucle
    # durante ese aviso no ayudaria.
    SIN_DATOS_S, SIN_DATOS_MAX_S = 10.0, 60.0

    def __init__(self, log=None):
        super().__init__("sys", "default")
        self.log = log or (lambda msg: None)
        self.detector = DetectorCeros()
        self.sin_permiso = False
        self.rehechos = 0  # veces que se ha rehecho el tap por un cambio de salida (para el log y los tests)
        self.suena = []    # ultimos procesos con salida activa vistos (para el log)
        self.canales = 2   # canales del agregado que son el tap (canales_del_tap)
        # Un tap tambien puede quedarse dando ceros exactos con permiso y con audio sonando (visto en macOS 26: solo lo
        # arregla rehacer tap y agregado). Asi que la primera vez que el detector concluye «sin_permiso» se rehace el
        # tap y se vuelve a contar; si siguen los ceros, entonces si falta el permiso. Una vez por episodio: hasta que
        # vuelva a llegar audio no se rehace mas (sin permiso, rehacerlo cada 4 s no serviria de nada).
        self.rehecho_por_ceros = False
        self.sin_datos_s = self.SIN_DATOS_S

    def run(self):
        from soundcard import coreaudio as ca
        while not self.stopping:
            try:
                salida, uid, nombre = salida_predeterminada()
                # orden de cierre: primero se para la lectura (with interior) y luego se destruyen agregado y tap
                with Tap(uid_salida=uid) as tap:
                    mic, self.canales = ca._Microphone(id=tap.agg_id), canales_del_tap(tap.agg_id)
                    with mic.recorder(samplerate=SR, channels=self.canales, blocksize=self.BLOQUE) as r:
                        self.name, self.error = nombre, None
                        por = self._leer(r, salida)
                        if por == "ceros":
                            self.log("audio del sistema: solo ceros con algo sonando: se rehace el tap por si se ha "
                                     "atascado (antes de concluir que falta el permiso)")
                        elif por == "sin datos":
                            self.log(f"audio del sistema: {self.sin_datos_s:.0f} s sin ningun bloque del agregado: se "
                                     "rehace el tap")
                            self.sin_datos_s = min(self.sin_datos_s * 2, self.SIN_DATOS_MAX_S)
            except Exception as e:  # sin salida de audio, un fallo de Core Audio…: se reintenta
                self.error = f"{e.__class__.__name__}: {e}"[:200]
                time.sleep(1.0)

    def _leer(self, r, salida):
        """Lee del agregado y empuja a la linea de tiempo hasta que se pare, cambie la salida predeterminada ("salida"),
        haya que rehacer el tap por ceros ("ceros") o deje de llegar audio ("sin datos")."""
        import numpy as np
        checked = ultimo = time.monotonic()
        pico, n = 0.0, 0
        while not self.stopping:
            d = r.record(numframes=None) if _hay_datos(r) else None
            ahora = time.monotonic()
            if ahora - checked > self.CHECK_S:
                checked = ahora
                if id_salida() != salida:
                    self.rehechos += 1
                    self.log("audio del sistema: ha cambiado la salida predeterminada, se rehace el tap")
                    return "salida"
            if d is None or not len(d):
                if ahora - ultimo > self.sin_datos_s:
                    return "sin datos"
                time.sleep(0.005)
                continue
            ultimo, self.sin_datos_s = ahora, self.SIN_DATOS_S
            d = np.asarray(d, np.float32)
            if d.ndim == 1:
                d = d[:, None]
            d = np.repeat(d, 2, axis=1) if d.shape[1] == 1 else d[:, :2]
            self.push(d)
            pico, n = max(pico, float(np.abs(d).max())), n + len(d)
            if n >= self.DETECTOR_S * SR:
                if self._detectar(pico, n / SR):
                    return "ceros"
                pico, n = 0.0, 0
        return None

    def _detectar(self, pico, dur_s):
        """Alimenta el detector; True si hay que rehacer el tap antes de concluir que falta el permiso."""
        suena = None
        if pico == 0.0:  # solo hace falta saber quien suena cuando llegan ceros
            try:
                self.suena = procesos_con_salida(excluir_pid=os.getpid())
                suena = bool(self.suena)
            except Exception:
                suena = None
        antes = self.sin_permiso
        estado = self.detector.feed(pico, dur_s, suena)
        if estado == "ok":
            self.rehecho_por_ceros = False
        elif estado == "sin_permiso" and not antes and not self.rehecho_por_ceros:
            self.rehecho_por_ceros = True
            self.detector = DetectorCeros(self.detector.seg)  # se vuelve a contar con el tap nuevo
            return True
        self.sin_permiso = estado == "sin_permiso"
        if self.sin_permiso and not antes:
            quien = ", ".join(b or f"pid {p}" for p, b in self.suena[:5])
            self.log(f"⚠ audio del sistema: solo ceros mientras suena {quien}: falta el permiso de audio del sistema")
        elif antes and not self.sin_permiso:
            self.log("audio del sistema: vuelve a llegar audio (hay permiso)")
        return False

    def status(self):
        st = super().status()
        if self.sin_permiso:
            st["sin_permiso"] = True
            st["note"] = f"{NOTA_SIN_PERMISO} · {st['note']}" if st.get("note") else NOTA_SIN_PERMISO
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
