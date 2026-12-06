#!/usr/bin/env python3
"""CI de macOS: el audio del sistema con process taps de punta a punta en un runner (sin nadie delante que conceda el
permiso). Se ejecuta con el Python del venv del lock de Mac (pyobjc, soundcard y numpy).

1. Genera un WAV senoidal (stdlib wave) y lo reproduce con afplay por la salida predeterminada; mira que afplay sale en
   procesos_con_salida.
2. Mientras suena, lee --segundos con FuenteSistema (la misma clase que usa la grabadora, con el agregado --agregado;
   por defecto el de mac_audio.AGREGADO), que al empezar emite su tono de prueba. Dice que agregado ha usado al final
   (si el de solo el tap falla, vuelve al de la salida).
3. Prueba los dos agregados (con la salida como subdispositivo y solo con el tap): crearlo, arrancar la lectura de
   TODOS sus canales y leer 2 s (bloques, pico por canal). Si la salida tiene entradas (BlackHole o el «Null Audio
   Device» de la imagen las tienen), van delante del tap y el tap tienen que ser los 2 ultimos (canales_del_tap): sin
   permiso, el loopback lleva el seno y el tap ceros, y eso comprueba el orden.
4. Imprime un JSON (fuente, agregados, procesos, estado del micro) y sale con:
     0  captura real (audio no nulo), o sin permiso y el estado de la fuente lo dice: «sin_permiso» (el tap no ve ni
        el tono propio), o la lectura no arranca o no da datos (en la CI nadie contesta el aviso de permiso)
     1  un cuelgue del PROCESO (el tope), una excepcion, afplay no visto, la fuente que no se para, ceros sin que el
        estado lo diga, o el tap no en los ultimos canales
   Con --espera audio solo vale el audio no nulo (para el paso que intenta dar el permiso escribiendo en TCC.db).

Cada llamada a Core Audio que puede quedarse esperando (crear, arrancar y parar la lectura de un agregado) va en un hilo
con tope: si no vuelve se anota en «colgados» y se sigue. Si aun asi algo se cuelga, a los --tope segundos vuelca las
pilas de todos los hilos (stderr) y el estado parcial de la fuente en el JSON, y sale con 1.

  python mac/ci_tap.py [--espera {cualquiera,audio}] [--agregado {con_salida,solo_tap}] [--segundos 12] [--tope 150]
"""
import argparse
import faulthandler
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
HIJOS = []    # afplay: se para tambien si se sale por un error o por el tope
FUENTE = []   # la FuenteSistema en marcha, para el estado parcial si se llega al tope


class Colgado(Exception):
    pass


def estado_fuente(f):
    """Lo que se sabe de la fuente (tambien a medias: todo con getattr)."""
    g = lambda k, d=None: getattr(f, k, d)  # noqa: E731
    muestras = g("muestras", 0)
    try:
        st = f.status()
    except Exception as e:  # noqa: BLE001
        st = f"status(): {e.__class__.__name__}: {e}"
    return {"agregado": g("modo"), "permiso": g("permiso"), "sin_permiso": g("sin_permiso"), "diag": g("diag"),
            "tonos": g("tonos"), "tono_roto": g("tono_roto"), "detector": getattr(g("detector"), "estado", None),
            "muestras": muestras, "pico": round(g("pico", 0.0), 5),
            "fraccion_ceros": round(g("ceros", 0) / muestras, 5) if muestras else None, "estado": st,
            "error": g("error"), "hilo_vivo": f.is_alive(), "vio_procesos": g("suena"), "log": g("lineas")}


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


def al_tope(tope):
    sys.stderr.write(f"=== ci_tap.py: tope de {tope:.0f} s: pilas de todos los hilos ===\n")
    sys.stderr.flush()
    faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
    if FUENTE:
        try:
            RES["fuente_parcial"] = estado_fuente(FUENTE[0])
        except Exception as e:  # noqa: BLE001
            RES["fuente_parcial"] = f"{e.__class__.__name__}: {e}"
    fin(1, f"tope de {tope:.0f} s: el proceso se ha quedado colgado (pilas en stderr)")


def en_hilo(fn, tope, que):
    """fn() en un hilo con tope: su resultado, su excepcion, o Colgado (y se anota en RES["colgados"])."""
    caja = {}

    def corre():
        try:
            caja["r"] = fn()
        except BaseException as e:  # noqa: BLE001 (se relanza abajo)
            caja["e"] = e
    h = threading.Thread(target=corre, daemon=True, name=f"ci-{que}")
    h.start()
    h.join(tope)
    if h.is_alive():
        RES.setdefault("colgados", []).append(que)
        raise Colgado(que)
    if "e" in caja:
        raise caja["e"]
    return caja.get("r")


def wav_seno(ruta, segundos, hz=440.0, amp=0.3):
    import numpy as np
    t = np.arange(int(segundos * SR)) / SR
    x = (amp * 32767 * np.sin(2 * np.pi * hz * t)).astype("<i2")
    with wave.open(ruta, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(np.repeat(x[:, None], 2, axis=1).tobytes())


def probar_agregado(modo, uid, segundos=2.0):
    """Crea el agregado (modo), arranca la lectura de todos sus canales y lee `segundos`. Cada paso con tope."""
    import numpy as np
    from soundcard import coreaudio as ca

    import mac_audio
    out = {"modo": modo}
    tap = mac_audio.Tap(uid_salida=uid, modo=modo)
    try:
        en_hilo(tap.__enter__, 15, f"crear {modo}")
        out["streams_entrada"] = en_hilo(lambda: mac_audio.canales_entrada(tap.agg_id), 10, f"streams {modo}")
        out["canales_tap"] = mac_audio.canales_del_tap(tap.agg_id)
        total = sum(out["streams_entrada"])
        mic = ca._Microphone(id=tap.agg_id)
        out["nombre"] = mic.name
        r = en_hilo(lambda: mic.recorder(samplerate=SR, channels=total, blocksize=480).__enter__(), 10,
                    f"arrancar {modo}")
    except Colgado as e:
        out["colgado"] = str(e)  # el tap se queda vivo: destruirlo con la lectura a medias es peor
        return out
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{e.__class__.__name__}: {e}"
        try:
            en_hilo(tap.cerrar, 10, f"destruir {modo}")
        except Exception:  # noqa: BLE001
            pass
        return out
    trozos, t1 = [], time.monotonic()
    while time.monotonic() - t1 < segundos:
        if mac_audio._hay_datos(r):  # record() espera sin tope
            d = r.record(numframes=None)
            if len(d):
                trozos.append(np.asarray(d, np.float32).reshape(len(d), -1))
                continue
        time.sleep(0.005)
    todo = np.concatenate(trozos) if trozos else np.zeros((0, total), np.float32)
    out["bloques"], out["muestras"] = len(trozos), len(todo)
    out["pico_por_canal"] = [round(float(np.abs(todo[:, i]).max()), 5) if len(todo) else None
                             for i in range(todo.shape[1])]
    try:
        en_hilo(lambda: r.__exit__(None, None, None), 10, f"parar {modo}")
        en_hilo(tap.cerrar, 10, f"destruir {modo}")
    except Colgado as e:
        out["colgado"] = str(e)
    return out


def main():
    # crea taps y agregados de verdad y lee de ellos: en un Mac de desarrollo dispararia el aviso de audio del sistema
    # a nombre de la Terminal. Solo en la CI (o pidiendolo con TENCA_CI_TAP=1)
    if os.environ.get("GITHUB_ACTIONS") != "true" and os.environ.get("TENCA_CI_TAP") != "1":
        print("ci_tap.py es para la CI de macOS (GITHUB_ACTIONS=true): no hago nada", file=sys.stderr)
        sys.exit(2)
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--espera", choices=("cualquiera", "audio"), default="cualquiera")
    ap.add_argument("--agregado", choices=("con_salida", "solo_tap"), default=None)
    ap.add_argument("--segundos", type=float, default=12.0)
    ap.add_argument("--tope", type=float, default=150.0)
    a = ap.parse_args()
    RES["espera"] = a.espera
    vigia = threading.Timer(a.tope, al_tope, args=(a.tope,))
    vigia.daemon = True
    vigia.start()

    import numpy as np

    import mac_audio

    ok, motivo = mac_audio.taps_disponibles()
    RES["taps_disponibles"] = ok
    if not ok:
        fin(1, motivo)
    try:  # solo consulta (authorizationStatus no enseña avisos): comprueba que AVFoundation carga con este Python
        RES["estado_micro"] = en_hilo(mac_audio.estado_micro, 10, "estado_micro")
    except Colgado:
        pass
    try:
        _, uid, nombre = mac_audio.salida_predeterminada()
        RES["salida"] = {"nombre": nombre, "uid": uid}
    except Exception as e:
        fin(1, f"sin salida de audio predeterminada ({e.__class__.__name__}: {e}): ¿se ha corrido ci_salida_audio.sh?")

    class Medidor(mac_audio.FuenteSistema):
        def __init__(self, **k):
            super().__init__(**k)
            self.muestras = self.ceros = 0
            self.pico = 0.0
            self.lineas = []

        def push(self, d, end=None):
            self.muestras += d.size
            self.ceros += int(np.count_nonzero(d == 0))
            self.pico = max(self.pico, float(np.abs(d).max()))
            super().push(d, end)

    # 1. afplay suena (lo bastante para la fuente y las dos pruebas de agregado)
    tmp = tempfile.mkdtemp(prefix="ci-tap-")
    ruta = os.path.join(tmp, "seno.wav")
    wav_seno(ruta, a.segundos + 60)
    afplay = subprocess.Popen(["/usr/bin/afplay", ruta])
    HIJOS.append(afplay)
    visto, limite = [], time.monotonic() + 5.0
    while time.monotonic() < limite and not any(p == afplay.pid for p, _ in visto):
        time.sleep(0.1)
        visto = mac_audio.procesos_con_salida()
    RES["procesos_antes"] = visto

    # 2. FuenteSistema mientras suena
    fuente = Medidor(modo=a.agregado)
    fuente.log = lambda m: fuente.lineas.append(f"{time.strftime('%H:%M:%S')} {m}")
    FUENTE.append(fuente)
    fuente.start()
    t0, mitad = time.monotonic(), None
    while time.monotonic() - t0 < a.segundos:
        time.sleep(0.1)
        if mitad is None and time.monotonic() - t0 >= a.segundos / 2:
            mitad = mac_audio.procesos_con_salida(excluir_pid=os.getpid())
    RES["procesos"] = mitad or []
    fuente.stopping = True
    fuente.join(10)
    RES["fuente"] = estado_fuente(fuente)
    if fuente.is_alive():
        fin(1, "la fuente no se ha parado en 10 s (no atiende la parada)")

    # 3. los dos agregados, con afplay aun sonando
    RES["agregados"] = {}
    for modo in mac_audio.MODOS:
        RES["agregados"][modo] = probar_agregado(modo, uid)
    afplay.terminate()
    try:
        afplay.wait(5)
    except subprocess.TimeoutExpired:
        afplay.kill()

    # 4. veredicto
    afplay_visto = any(p == afplay.pid for p, _ in RES["procesos"])
    picos = RES["agregados"]["con_salida"].get("pico_por_canal") or []
    if len(picos) > 2 and None not in picos:
        delante, tap_ = max(picos[:-2]), max(picos[-2:])
        RES["orden_comprobado"] = delante > 0 and tap_ == 0  # sin permiso: el loopback suena y el tap no
        if tap_ > 0 and delante == 0:
            fin(1, "los ultimos canales del agregado suenan y los de delante no: el tap no va detras")
    if not afplay_visto:
        fin(1, "afplay no sale en procesos_con_salida")
    audio = fuente.pico > 0.0
    if a.espera == "audio":
        fin(0 if audio else 1, "captura real" if audio else "sin audio: el permiso por TCC.db no ha servido")
    if audio:
        fin(0, "captura real (hay permiso)")
    nota = (fuente.status() or {}).get("note") or ""
    if fuente.sin_permiso:
        fin(0 if "Solo audio del sistema" in nota else 1, f"sin permiso: el tap no ve ni el tono propio; nota: {nota}")
    if fuente.diag in ("no_arranca", "sin_datos"):
        fin(0 if nota else 1, f"sin permiso: la lectura {fuente.diag.replace('_', ' ')} y el estado lo dice: {nota}")
    fin(1, f"sin audio y el estado no lo dice (diag {fuente.diag}, tonos {fuente.tonos})")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as e:  # noqa: BLE001 (el JSON tiene que salir siempre)
        fin(1, f"{e.__class__.__name__}: {e}")
