#!/bin/sh
# Comprobacion de un minuto de los permisos de Tenca en este Mac. Se ejecuta DESPUES de grabar (la primera vez, y otra
# vez tras actualizar Tenca), con Tenca abierta y sin grabar: no graba ni abre nada. Solo lee y, en el paso 5, pide a
# Tenca su prueba del audio del sistema (unos 15 s; no suena nada ni se guarda audio). Si el permiso de audio del
# sistema aún no está decidido (o se perdió al cambiar Tenca.app), esa prueba hace que macOS lo pregunte: «Permitir».
#
#   curl -fsSL https://raw.githubusercontent.com/bastegman/tenca/<sha>/mac/comprobar_permisos.sh | sh
#
# Lo que tiene que salir para dar por buena la instalacion:
#   1. Tenca.app instalada con firma ad-hoc e identificador io.github.bastegman.tenca. El cdhash es lo que macOS
#      recuerda al dar los permisos: si cambia entre dos ejecuciones de este script, macOS los volvera a pedir.
#   2. Con Tenca abierta: el lanzador «Tenca» y, como hijo directo suyo, el python de Tenca.
#   3. En el registro de tccd (privacidad) de la ultima hora, el micro (kTCCServiceMicrophone) y el audio del sistema
#      (kTCCServiceAudioCapture) pedidos con «responsible» = io.github.bastegman.tenca (no python ni Terminal), y
#      ningun «Failed to match existing code requirement» (permiso perdido al cambiar el bundle) ni «Policy disallows
#      prompt» (macOS no deja ni preguntar).
#   4. En recorder.log, la ultima grabacion sin «sin permiso de audio del sistema».
#   5. La prueba de Tenca (POST /api/mac/probar-audio, en un proceso hijo suyo: con el permiso de Tenca): «llega
#      audio» con los dos agregados. Si «solo el tap» tambien vale, es candidato para que la grabadora deje de meter la
#      salida en el agregado (mac_audio.AGREGADO = "solo_tap": unos AirPods no pasan al perfil de llamada); antes de
#      cambiarlo, una grabacion larga con ese modo (6 s no dicen nada de la deriva de reloj en una hora).
MINUTOS="${1:-60}"
APP="$HOME/Applications/Tenca.app"

echo "== 1. Tenca.app"
if [ -d "$APP" ]; then
  codesign -dvvv "$APP" 2>&1 | grep -E "^(Identifier|Signature|CDHash|CodeDirectory)=" || echo "  (codesign no dice nada)"
  codesign -d -r- "$APP" 2>&1 | grep -E "designated" || true
  /usr/libexec/PlistBuddy -c "Print :CFBundleVersion" "$APP/Contents/Info.plist" 2>/dev/null \
    | sed 's/^/  version del lanzador: /'
else
  echo "  no esta instalada en $APP"
fi

echo "== 2. Procesos (con Tenca abierta)"
LANZADOR=$(pgrep -x Tenca | head -n 1)
if [ -n "$LANZADOR" ]; then
  # solo pid, ppid y nombre: la linea entera de argumentos puede llevar el entorno del proceso
  ps -o pid=,ppid=,comm= -p "$LANZADOR"
  ps -A -o pid=,ppid=,comm= | awk -v p="$LANZADOR" '$2 == p'
else
  echo "  Tenca no esta abierta (abrela y vuelve a ejecutar esto para ver el arbol de procesos)"
fi

echo "== 3. Privacidad (tccd), ultimos $MINUTOS min"
# Los mensajes de nivel info de tccd viven poco en memoria: ejecutar esto justo despues de grabar. Las consultas
# «preflight=yes» no ensenan aviso (Chrome, por ejemplo, las hace al arrancar); las que cuentan son las de Tenca.
TCC=$(log show --last "${MINUTOS}m" --info --style compact --predicate 'subsystem == "com.apple.TCC"' 2>/dev/null)
echo "-- a nombre de Tenca (lo esperado: micro y audio del sistema con identifier=io.github.bastegman.tenca):"
echo "$TCC" | grep -E "kTCCService(Microphone|AudioCapture)" | grep "bastegman.tenca" | tail -n 12 | cut -c1-320
echo "-- audio del sistema a nombre de otro (lo esperado: nada; python o Terminal aqui = la atribucion fallo):"
echo "$TCC" | grep "kTCCServiceAudioCapture" | grep "Handling access request" | grep -v -e "bastegman.tenca" -e "Sub:{/System/" \
  | tail -n 6 | cut -c1-320
echo "-- permiso perdido o vetado (lo esperado: nada):"
echo "$TCC" | grep -E "Failed to match existing code requirement|Policy disallows" | tail -n 6 | cut -c1-320

echo "== 4. Ultima grabacion"
for f in "$HOME/Library/Application Support/Tenca/datos/recorder.log" "$HOME/AudiosApp/recorder.log"; do
  if [ -f "$f" ]; then
    echo "  $f"
    grep -i -E "permiso|sistema|error" "$f" | tail -n 8
  fi
done

echo "== 5. Audio del sistema de verdad (la prueba de Tenca, ~15 s; no suena nada)"
DATOS="$HOME/Library/Application Support/Tenca/datos"
PY="$HOME/Library/Application Support/Tenca/venv/bin/python3"
if [ -z "$LANZADOR" ]; then
  echo "  Tenca no esta abierta: abrela (sin grabar) y vuelve a ejecutar esto"
elif [ ! -f "$DATOS/sesion.token" ]; then
  echo "  no encuentro la sesion de Tenca ($DATOS/sesion.token)"
else
  # el token va por la entrada estandar (printf es de la shell): no sale en la lista de procesos
  RESP=$(printf 'X-Chuleta-Token: %s\n' "$(cat "$DATOS/sesion.token")" | curl -s --max-time 120 -X POST -H @- \
    -H "X-Audios: 1" -H "Content-Type: application/json" -d '{}' http://127.0.0.1:8765/api/mac/probar-audio)
  if [ -x "$PY" ]; then
    printf '%s' "$RESP" | "$PY" -I -c '
import json, sys
try:
    r = json.load(sys.stdin)
except ValueError:
    sys.exit("  sin respuesta de Tenca (¿esta grabando o se ha cerrado?)")
if r.get("error"):
    sys.exit("  " + str(r["error"]))
print("  micro:", r.get("micro"), "| salida:", r.get("salida"))
print("  " + (r.get("texto") or str(r.get("motivo"))))
print("  solo el tap vale:", "si" if r.get("solo_tap_vale") else "no")
for m, a in (r.get("agregados") or {}).items():
    print("  -", m, {k: a.get(k) for k in ("usado", "permiso", "sin_permiso", "diag", "muestras", "pico_dbfs", "error")})
'
  else
    printf '  %s\n' "$RESP" | cut -c1-600
  fi
fi
