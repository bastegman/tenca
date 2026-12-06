#!/bin/sh
# Comprobacion de un minuto de los permisos de Tenca en este Mac. Se ejecuta DESPUES de grabar (la primera vez, y otra
# vez tras actualizar Tenca): no graba, no abre nada y no pide permisos; solo lee.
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
