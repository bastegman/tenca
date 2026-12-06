#!/usr/bin/env python3
"""CI de macOS: el audio del sistema con process taps de punta a punta en un runner (sin nadie delante que conceda el
permiso). Se ejecuta con el Python del venv del lock de Mac (pyobjc, soundcard y numpy).

1. Crea el Tap de _app/mac_audio.py y comprueba que el ultimo stream de entrada del agregado (el tap) es de 2 canales.
2. Genera un WAV senoidal (stdlib wave), lo reproduce con afplay por la salida predeterminada y, mientras suena, lee
   --segundos con FuenteSistema (la misma clase que usa la grabadora) y mira que afplay sale en procesos_con_salida.
   Despues lee 1,5 s de TODOS los canales del agregado (pico por canal): si la salida tiene entradas (BlackHole, el
   driver de loopback que pone ci_salida_audio.sh, las tiene), van delante del tap, y el tap tienen que ser los 2
   ultimos (canales_del_tap). Sin permiso, el loopback lleva el seno y el tap ceros: eso comprueba el orden.
3. Imprime un JSON (pico, fraccion de ceros, estado del detector, procesos, canales) y sale con:
     0  ceros exactos y el detector dice «sin_permiso» (lo esperado sin permiso), o audio no nulo (captura real)
     1  ceros sin que el detector lo vea, afplay no visto, ningun bloque leido, el tap no en los ultimos canales, o
        cualquier error
   Con --espera audio solo vale el audio no nulo (para el paso que intenta dar el permiso escribiendo en TCC.db).

Por defecto lee 12 s: el detector necesita 4 s seguidos de ceros con alguien sonando, la primera vez FuenteSistema
rehace el tap (por si se ha atascado) y vuelve a contar otros 4 s, y la lectura del agregado puede tardar en arrancar.
Todo lleva tope: si algo se cuelga (p. ej. la lectura esperando a un aviso de permisos que nadie va a contestar), a los
--tope segundos imprime el JSON con el error y sale con 1.

  python mac/ci_tap.py [--espera {cualquiera,audio}] [--segundos 12] [--tope 120]
"""
import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
import threading
import time
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "_app"))

SR = 48000
RES = {"macos": platform.mac_ver()[0], "maquina": platform.machine(), "python": sys.version.split()[0]}
_salida = threading.Lock()
HIJOS = []  # afplay: se para tambien si se sale por un error o por el tope


def fin(rc, motivo=None):
    """Imprime el JSON una sola vez y sale (os._exit: los hilos de audio no pueden retener el proceso)."""
    with _salida:
        for h in HIJOS:
            try:
                h.kill()
            except OSError:
                pass
        RES["rc"], RES["motivo"] = rc, motivo
        sys.stdout.write(json.dumps(RES, ensure_ascii=False, indent=1, default=str) + "\n")
        sys.stdout.flush()
        os._exit(rc)


def wav_seno(ruta, segundos, hz=440.0, amp=0.3):
    import numpy as np
    t = np.arange(int(segundos * SR)) / SR
    x = (amp * 32767 * np.sin(2 * np.pi * hz * t)).astype("<i2")
    with wave.open(ruta, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(np.repeat(x[:, None], 2, axis=1).tobytes())


def main():
    # crea un tap y un agregado de verdad y lee de ellos: en un Mac de desarrollo dispararia el aviso de audio del
    # sistema a nombre de la Terminal. Solo en la CI (o pidiendolo con TENCA_CI_TAP=1)
    if os.environ.get("GITHUB_ACTIONS") != "true" and os.environ.get("TENCA_CI_TAP") != "1":
        print("ci_tap.py es para la CI de macOS (GITHUB_ACTIONS=true): no hago nada", file=sys.stderr)
        sys.exit(2)
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--espera", choices=("cualquiera", "audio"), default="cualquiera")
    ap.add_argument("--segundos", type=float, default=12.0)
    ap.add_argument("--tope", type=float, default=120.0)
    a = ap.parse_args()
    RES["espera"] = a.espera
    vigia = threading.Timer(a.tope, lambda: fin(1, f"tope de {a.tope:.0f} s: algo se ha quedado colgado"))
    vigia.daemon = True
    vigia.start()

    import numpy as np
    from soundcard import coreaudio as ca

    import mac_audio

    ok, motivo = mac_audio.taps_disponibles()
    RES["taps_disponibles"] = ok
    if not ok:
        fin(1, motivo)
    try:
        _, uid, nombre = mac_audio.salida_predeterminada()
        RES["salida"] = {"nombre": nombre, "uid": uid}
    except Exception as e:
        fin(1, f"sin salida de audio predeterminada ({e.__class__.__name__}: {e}): ¿se ha corrido ci_salida_audio.sh?")

    # 1. tap + agregado, sin leer (crearlos no pide permiso)
    try:
        with mac_audio.Tap(uid_salida=uid) as tap:
            mic = ca._Microphone(id=tap.agg_id)
            RES["agregado"] = {"nombre": mic.name, "canales": mic.channels,
                               "streams_entrada": mac_audio.canales_entrada(tap.agg_id),
                               "canales_tap": mac_audio.canales_del_tap(tap.agg_id)}
    except Exception as e:
        fin(1, f"crear el tap: {e.__class__.__name__}: {e}")
    if RES["agregado"]["streams_entrada"][-1:] != [2]:
        fin(1, "el ultimo stream de entrada del agregado no es de 2 canales (el tap estereo)")

    # 2. afplay suena mientras FuenteSistema lee
    class Medidor(mac_audio.FuenteSistema):
        def __init__(self, **k):
            super().__init__(**k)
            self.muestras = self.ceros = 0
            self.pico = 0.0

        def push(self, d, end=None):
            self.muestras += d.size
            self.ceros += int(np.count_nonzero(d == 0))
            self.pico = max(self.pico, float(np.abs(d).max()))
            super().push(d, end)

    tmp = tempfile.mkdtemp(prefix="ci-tap-")
    ruta = os.path.join(tmp, "seno.wav")
    wav_seno(ruta, a.segundos + 10)
    lineas = []
    afplay = subprocess.Popen(["/usr/bin/afplay", ruta])
    HIJOS.append(afplay)
    fuente = None
    try:
        visto, limite = [], time.monotonic() + 5.0
        while time.monotonic() < limite and not any(p == afplay.pid for p, _ in visto):
            time.sleep(0.1)
            visto = mac_audio.procesos_con_salida()
        RES["procesos_antes"] = visto
        fuente = Medidor(log=lambda m: lineas.append(f"{time.strftime('%H:%M:%S')} {m}"))
        fuente.start()
        t0 = time.monotonic()
        mitad = None
        while time.monotonic() - t0 < a.segundos:
            time.sleep(0.1)
            if mitad is None and time.monotonic() - t0 >= a.segundos / 2:
                mitad = mac_audio.procesos_con_salida(excluir_pid=os.getpid())
        RES["procesos"] = mitad or []
        fuente.stopping = True
        fuente.join(10)
        # todos los canales del agregado, con afplay aun sonando: pico por canal
        with mac_audio.Tap(uid_salida=uid) as tap:
            total = sum(mac_audio.canales_entrada(tap.agg_id))
            trozos, t1 = [], time.monotonic()
            with ca._Microphone(id=tap.agg_id).recorder(samplerate=SR, channels=total, blocksize=480) as r:
                while time.monotonic() - t1 < 1.5:
                    d = r.record(numframes=None) if mac_audio._hay_datos(r) else ()  # record() espera sin tope
                    if len(d):
                        trozos.append(np.asarray(d, np.float32).reshape(len(d), -1))
                    else:
                        time.sleep(0.005)
        todo = np.concatenate(trozos) if trozos else np.zeros((0, total), np.float32)
        RES["pico_por_canal"] = [round(float(np.abs(todo[:, i]).max()), 5) if len(todo) else None
                                 for i in range(todo.shape[1])]
    except Exception as e:
        fin(1, f"leer el audio del sistema: {e.__class__.__name__}: {e}")
    finally:
        if fuente is not None:
            fuente.stopping = True
            fuente.join(10)
        afplay.terminate()
        try:
            afplay.wait(5)
        except subprocess.TimeoutExpired:
            afplay.kill()

    # 3. veredicto
    RES.update(afplay_pid=afplay.pid, pico=round(fuente.pico, 5), muestras=fuente.muestras,
               fraccion_ceros=round(fuente.ceros / fuente.muestras, 5) if fuente.muestras else None,
               detector=fuente.detector.estado, detector_vio=fuente.suena, estado=fuente.status(),
               error_fuente=fuente.error, hilo_vivo=fuente.is_alive(), log=lineas)
    audio = fuente.pico > 0.0
    afplay_visto = any(p == afplay.pid for p, _ in RES["procesos"])
    picos = RES.get("pico_por_canal") or []
    if len(picos) > 2 and None not in picos:
        delante, tap_ = max(picos[:-2]), max(picos[-2:])
        RES["orden_comprobado"] = delante > 0 and tap_ == 0  # sin permiso: el loopback suena y el tap no
        if tap_ > 0 and delante == 0:
            fin(1, "los ultimos canales del agregado suenan y los de delante no: el tap no va detras")
    if fuente.is_alive():
        fin(1, "la fuente no se ha parado en 10 s")
    if not fuente.muestras:
        fin(1, "no ha llegado ningun bloque del agregado")
    if not afplay_visto:
        fin(1, "afplay no sale en procesos_con_salida")
    if a.espera == "audio":
        fin(0 if audio else 1, "captura real" if audio else "solo ceros: el permiso por TCC.db no ha servido")
    if audio:
        fin(0, "captura real (hay permiso)")
    if fuente.detector.estado == "sin_permiso":
        fin(0, "sin permiso: ceros exactos y el detector lo ve")
    fin(1, "ceros exactos con afplay sonando y el detector no lo ve")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as e:  # noqa: BLE001 (el JSON tiene que salir siempre)
        fin(1, f"{e.__class__.__name__}: {e}")
