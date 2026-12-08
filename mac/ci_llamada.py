# -*- coding: utf-8 -*-
"""CI de macOS: la detección de llamada lee de verdad quién tiene el micro (mac_audio.procesos_con_micro, Core Audio
kAudioProcessPropertyIsRunningInput, sin permisos).

1. Sin nadie con el micro, la consulta funciona y no da error (en macOS 14.2 o posterior).
2. Un proceso hijo abre la entrada de audio predeterminada con soundcard (en la CI, la de BlackHole si el runner no
   tiene ninguna) durante unos segundos: la consulta tiene que ver su pid mientras graba y dejar de verlo al terminar.
   Se imprime su bundle id: un Python suelto no lleva el de ninguna app de llamada, así que nunca cuenta como llamada
   (recording.mac_app_llamada), que es lo que pasa con la grabadora de Tenca.

    python mac/ci_llamada.py

Sale con 0 si todo cuadra, 1 si la consulta no ve al proceso que graba y 2 si no hay entrada de audio o el hijo no
llega a grabar (no se puede probar: se dice y no se da por bueno ni por malo).
"""
import os
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "_app"))

import mac_audio  # noqa: E402
import recording  # noqa: E402

HIJO = r"""
import sys, time
import soundcard as sc
mic = sc.default_microphone()
print("micro:", mic.name, flush=True)
with mic.recorder(samplerate=48000, channels=1) as r:
    print("grabando", flush=True)
    fin = time.time() + float(sys.argv[1])
    while time.time() < fin:
        r.record(numframes=4800)
print("fin", flush=True)
"""


def main():
    antes = mac_audio.procesos_con_micro()
    print(f"antes: {len(antes)} procesos con el micro: {antes}")
    print(f"llamada antes: {recording.mac_scan(antes)!r}")
    p = subprocess.Popen([sys.executable, "-c", HIJO, "8"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True)
    linea, fin = "", time.time() + 30
    while time.time() < fin and "grabando" not in linea:
        linea = p.stdout.readline()
        if not linea and p.poll() is not None:
            break
        print("hijo:", linea.rstrip())
    if "grabando" not in linea:
        print("el hijo no ha llegado a grabar (sin entrada de audio o sin permiso): no se puede probar")
        p.kill()
        return 2
    visto, bid = False, None
    for _ in range(20):
        ahora = mac_audio.procesos_con_micro()
        for pid, b in ahora:
            if pid == p.pid:
                visto, bid = True, b
        if visto:
            break
        time.sleep(0.25)
    print(f"durante: el pid {p.pid} {'SÍ' if visto else 'NO'} sale con el micro (bundle {bid!r}); "
          f"como llamada: {recording.mac_app_llamada(bid)!r}")
    p.wait(timeout=30)
    time.sleep(1.5)
    despues = [x for x in mac_audio.procesos_con_micro() if x[0] == p.pid]
    print(f"después: {despues}")
    if not visto:
        return 1
    if recording.mac_app_llamada(bid) is not None:
        print("un Python suelto no debería contar como app de llamada")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
