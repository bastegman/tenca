# -*- coding: utf-8 -*-
"""Mac: la prueba del audio del sistema del primer uso, con el permiso ya dado. La pide mac/comprobar_permisos.sh a la
Tenca abierta (POST /api/mac/probar-audio, con el token de la sesion), que la corre en un proceso hijo suyo: el mismo
responsable que la grabadora (Tenca.app), asi que usa el permiso de Tenca y no pide otro a nombre de la Terminal.

Lee SEGUNDOS s con cada agregado de mac_audio.MODOS («con_salida»: la salida predeterminada como subdispositivo;
«solo_tap»: solo el tap, que no pasa unos AirPods al perfil de llamada) con la misma FuenteSistema que la grabadora,
que al empezar emite su tono de prueba (40 Hz a -60 dBFS: no se oye ni se graba). Si el tap lo ve, o llega audio, la
captura de verdad funciona con ese agregado. No reproduce nada ni escribe audio en disco.

Imprime una linea JSON y la deja en <datos>/prueba_audio.json:
  {"micro": estado del permiso del micro, "salida": nombre, "agregados": {modo: {...}}, "solo_tap_vale": bool,
   "texto": resumen de una linea por agregado}
Sale con 0 si ha podido probar (aunque no haya permiso: eso lo dice el JSON) y con 1 si no (sin taps, un cuelgue).

  python mac_prueba_audio.py [--datos CARPETA] [--segundos 6] [--tope 60]

Crea taps de verdad: fuera de Tenca (sin TENCA_LANZADOR) solo corre en la CI (GITHUB_ACTIONS=true); en un Mac de
desarrollo dispararia el aviso de audio del sistema a nombre de la Terminal."""
import argparse
import json
import math
import os
import sys
import threading
import time

SEGUNDOS = 6.0
RES = {}
_fin = threading.Lock()


def resumen(modo, r):
    """Una linea para la persona: con que agregado llega el audio y con cual no."""
    nombre = {"con_salida": "con la salida", "solo_tap": "solo el tap"}.get(modo, modo)
    if r.get("ok"):
        pico = r.get("pico_dbfs")
        tono = any(len(t) > 1 and t[1] is True for t in r.get("tonos") or [])  # (motivo, visto) de cada prueba
        return f"{nombre}: llega audio ({'tono propio visto' if tono else 'audio de lo que suena'}" + (
            f", pico {pico} dBFS)" if pico is not None else ")")
    if r.get("usado") and r.get("usado") != modo:
        return f"{nombre}: no vale (la fuente ha vuelto a «{r['usado']}»)"
    if r.get("sin_permiso") or r.get("diag") in ("no_arranca", "sin_datos"):
        return f"{nombre}: sin audio ({'sin permiso' if r.get('sin_permiso') else r.get('diag')})"
    if not r.get("muestras") and not r.get("error"):
        return f"{nombre}: sin audio (la lectura no ha arrancado: falta el permiso, o macOS lo está preguntando)"
    return f"{nombre}: sin audio ({r.get('error') or 'el tono no ha llegado'})"


def salir(rc, motivo=None, datos=None):
    with _fin:
        RES["rc"], RES["motivo"] = rc, motivo
        linea = json.dumps(RES, ensure_ascii=False, default=str)
        if datos:
            try:
                os.makedirs(datos, exist_ok=True)
                with open(os.path.join(datos, "prueba_audio.json"), "w", encoding="utf-8") as f:
                    f.write(linea + "\n")
            except OSError:
                pass
        sys.stdout.write(linea + "\n")
        sys.stdout.flush()
        os._exit(rc)  # los hilos de audio no pueden retener el proceso


def probar(mac_audio, np, modo, segundos):
    class Medidor(mac_audio.FuenteSistema):
        def __init__(self, **k):
            super().__init__(**k)
            self.muestras, self.pico = 0, 0.0

        def push(self, d, end=None):
            self.muestras += d.size
            if d.size:
                self.pico = max(self.pico, float(np.abs(d).max()))
            super().push(d, end)

    lineas = []
    f = Medidor(modo=modo)
    f.log = lambda m: lineas.append(f"{time.strftime('%H:%M:%S')} {m}")
    f.start()
    t0 = time.monotonic()
    while time.monotonic() - t0 < segundos:
        time.sleep(0.1)
    f.stopping = True
    f.join(10)
    pico = round(20 * math.log10(f.pico), 1) if f.pico > 0 else None
    r = {"pedido": modo, "usado": f.modo, "permiso": f.permiso, "sin_permiso": f.sin_permiso, "diag": f.diag,
         "tonos": f.tonos, "muestras": f.muestras, "pico_dbfs": pico, "error": f.error, "parada": not f.is_alive(),
         "log": lineas[-8:]}
    r["ok"] = bool((f.permiso or f.pico > 0) and f.modo == modo)
    return r


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--datos", default=None)
    ap.add_argument("--segundos", type=float, default=SEGUNDOS)
    ap.add_argument("--tope", type=float, default=60.0)
    a = ap.parse_args(argv)
    if not os.environ.get("TENCA_LANZADOR") and os.environ.get("GITHUB_ACTIONS") != "true":
        print("mac_prueba_audio.py la corre Tenca (POST /api/mac/probar-audio) o la CI: aqui no hago nada",
              file=sys.stderr)
        return 2
    vigia = threading.Timer(a.tope, salir, args=(1, f"tope de {a.tope:.0f} s: la prueba se ha quedado colgada",
                                                 a.datos))
    vigia.daemon = True
    vigia.start()
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import numpy as np

        import mac_audio
        ok, motivo = mac_audio.taps_disponibles()
        RES["micro"] = mac_audio.estado_micro()
        if not ok:
            salir(1, motivo, a.datos)
        try:
            RES["salida"] = mac_audio.salida_predeterminada()[2]
        except Exception as e:  # noqa: BLE001
            salir(1, f"sin salida de audio predeterminada ({e.__class__.__name__}: {e})", a.datos)
        RES["agregados"] = {}
        for modo in mac_audio.MODOS:
            RES["agregados"][modo] = probar(mac_audio, np, modo, a.segundos)
        RES["solo_tap_vale"] = RES["agregados"].get("solo_tap", {}).get("ok", False)
        RES["texto"] = " · ".join(resumen(m, r) for m, r in RES["agregados"].items())
        salir(0, None, a.datos)
    finally:  # (salir no vuelve: esto es para los tests, que la cambian por una que si)
        vigia.cancel()


if __name__ == "__main__":
    sys.exit(main())
