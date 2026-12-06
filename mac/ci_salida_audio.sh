#!/bin/bash
# CI de macOS: que haya una salida de audio antes de mac/ci_tap.py. Los runners de GitHub son maquinas virtuales y
# pueden no tener ninguna; sin salida no hay salida predeterminada con la que crear el agregado del tap ni por donde
# suene afplay. Entonces se instala el driver virtual BlackHole 2ch con Homebrew (en los runners, sudo no pide
# contrasena) y se reinicia coreaudiod para que cargue el driver. Si ya hay salida no se instala nada, y fuera de
# GitHub Actions (GITHUB_ACTIONS distinto de true) nunca se instala: solo se listan las salidas.
#
#   bash mac/ci_salida_audio.sh RUTA_AL_PYTHON_DEL_VENV
#
# Sale con 0 si al final hay al menos una salida (y las imprime), con 1 si no.
set -u
PY="${1:?uso: bash mac/ci_salida_audio.sh RUTA_AL_PYTHON_DEL_VENV}"

# las salidas que ve soundcard (la misma libreria que usa la grabadora), en una linea JSON
salidas() {
  "$PY" -c '
import json
try:
    import soundcard as sc
    todas = [s.name for s in sc.all_speakers()]
except Exception as e:
    print(json.dumps({"n": -1, "error": "%s: %s" % (e.__class__.__name__, e)}))
    raise SystemExit
try:
    pred = sc.default_speaker().name
except Exception:
    pred = None
print(json.dumps({"n": len(todas), "salidas": todas, "predeterminada": pred}, ensure_ascii=False))
' 2>/dev/null || echo '{"n": -1, "error": "python"}'
}

cuantas() {
  salidas | "$PY" -c 'import json, sys; print(json.load(sys.stdin).get("n", -1))' 2>/dev/null || echo -1
}

echo "salidas de audio: $(salidas)"
n=$(cuantas)
if [ "$n" = "-1" ]; then
  echo "no se pueden listar las salidas con soundcard: ¿es el Python del venv del lock?"
  exit 1
fi
if [ "$n" = "0" ]; then
  if [ "${GITHUB_ACTIONS:-}" != "true" ]; then
    echo "ninguna salida de audio; fuera de GitHub Actions no se instala nada"
    exit 1
  fi
  echo "ninguna salida de audio: se instala BlackHole 2ch"
  if ! HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_CLEANUP=1 brew install --cask blackhole-2ch; then
    echo "no se ha podido instalar BlackHole 2ch"
    exit 1
  fi
  # coreaudiod carga los drivers (HAL plug-ins) al arrancar; launchd lo relanza solo
  sudo killall coreaudiod || true
  for _ in $(seq 1 30); do
    n=$(cuantas)
    [ "$n" != "0" ] && [ "$n" != "-1" ] && break
    sleep 1
  done
  echo "salidas de audio: $(salidas)"
fi
if [ "$n" = "0" ] || [ "$n" = "-1" ]; then
  echo "sigue sin haber ninguna salida de audio"
  exit 1
fi
exit 0
