#!/bin/bash
# Prueba de punta a punta del instalador de macOS (mac/instalar.sh) con el lanzador real. SOLO en la CI: instala en el
# HOME real del runner (desechable) y abre Tenca; fuera de GitHub Actions sale con 2 sin hacer nada.
#
#   bash mac/probar_instalar.sh
#
# 1. tar del commit (git archive con la carpeta tenca-<GITHUB_SHA>, como el de codeload) y Tenca.app construido aquí
#    con mac/construir_app.sh (universal2, firma ad-hoc);
# 2. la línea de instalación tal cual (curl … | sh -s -- <sha>), con el tar y el zip por los ganchos de prueba;
# 2b. el LaunchAgent de «arrancar al iniciar sesión»: cargado en launchctl, y su `open -g -j … --args --oculta` (que
#    RunAtLoad lanza al cargarlo) ha abierto Tenca, con --oculta en los argumentos del servidor; se cierra con quit;
# 3. estructura instalada, codesign --verify del lanzador y las ruedas del entorno contra el lock;
# 4. humo: open -a, el servidor contesta HTTP y el árbol de procesos es lanzador (Tenca) -> python; reabrir (SIGUSR1,
#    que arranque.py ignora) no lo mata; quit por Apple Event y terminan los dos procesos;
# 5. actualización encima: _app nuevo, el lanzador intacto (mismo inodo y mtime) y las reuniones sin tocar;
# 6. desinstalar (desinstalar.sh de la carpeta de soporte): LaunchAgent descargado y borrado, la app y _app fuera, las
#    reuniones y datos/ en su sitio.
# Imprime cada paso; si algo falla, vuelca ~/Library/Logs/Tenca/* y el server.log de los datos.
# Los procesos se miran con `ps -o pid=,ppid=,comm=`: nunca la línea entera de argumentos (puede llevar el entorno).
# tiene_oculta lee los argumentos del servidor (KERN_PROCARGS2) solo para contestar «si» o «no».

set -u
if [ "${GITHUB_ACTIONS:-}" != true ]; then
    echo "probar_instalar.sh solo corre en la CI (GITHUB_ACTIONS=true): instala en el HOME real y abre Tenca." >&2
    exit 2
fi

REPO=$(cd "$(dirname "$0")/.." && pwd) || exit 1
SHA=${GITHUB_SHA:?}
T="${RUNNER_TEMP:?}/probar-instalar"
SOPORTE="$HOME/Library/Application Support/Tenca"
APP="$HOME/Applications/Tenca.app"
EXE="$APP/Contents/MacOS/Tenca"
REUNION="$HOME/Tenca/Reunión de prueba/notas.txt"
PUERTO=8765  # el de _app/api.py (HOST, PORT)
ETIQUETA=io.github.bastegman.tenca
PLIST="$HOME/Library/LaunchAgents/$ETIQUETA.plist"
FALLOS=0
LANZ_PID=
PY_PID=

paso() { printf '\n==> %s\n' "$*"; }
mal() { printf '::error::%s\n' "$*"; FALLOS=$((FALLOS + 1)); }

volcar() {
    echo "---- logs de Tenca ----"
    for f in "$HOME/Library/Logs/Tenca"/*; do
        [ -f "$f" ] && { echo "== $f"; tail -n 200 "$f"; }
    done
    find "$HOME/AudiosApp" "$SOPORTE" "$HOME/Tenca" -maxdepth 3 -name 'server.log' 2>/dev/null | while read -r f; do
        echo "== $f"
        tail -n 300 "$f"
    done
}

parar_todo() {
    local pids
    pids=$(pgrep -x Tenca)
    [ -n "$pids" ] || return 0
    # shellcheck disable=SC2086
    kill -TERM $pids 2>/dev/null
    sleep 5
    pids=$(pgrep -x Tenca)
    # shellcheck disable=SC2086
    [ -z "$pids" ] || kill -KILL $pids 2>/dev/null
}

fatal() {
    printf '::error::%s\n' "$*"
    volcar
    parar_todo
    exit 1
}

# pid de Tenca (el lanzador) y de su hijo python, desde `ps -A -o pid=,ppid=,comm=`
buscar_procesos() {
    local tabla
    LANZ_PID=
    PY_PID=
    tabla=$(ps -A -o pid=,ppid=,comm=)
    LANZ_PID=$(printf '%s\n' "$tabla" | awk '{p = $1; $1 = ""; $2 = ""; c = $0; sub(/.*\//, "", c);
        sub(/^ +/, "", c); if (c == "Tenca") print p}' | head -n 1)
    [ -n "$LANZ_PID" ] || return 1
    PY_PID=$(printf '%s\n' "$tabla" | awk -v pp="$LANZ_PID" '{p = $1; q = $2; $1 = ""; $2 = ""; c = $0;
        sub(/.*\//, "", c); sub(/^ +/, "", c); if (q == pp && c ~ /^[Pp]ython/) print p}' | head -n 1)
    [ -n "$PY_PID" ]
}

# «si» si el proceso PID lleva --oculta entre sus argumentos (no su entorno), «no» si no, «error» si no se puede leer
tiene_oculta() {
    "$SOPORTE/venv/bin/python3" - "$1" <<'PY'
import ctypes
import struct
import sys

libc = ctypes.CDLL(None)
mib = (ctypes.c_int * 3)(1, 49, int(sys.argv[1]))  # CTL_KERN, KERN_PROCARGS2, pid
n = ctypes.c_size_t(1 << 16)
buf = ctypes.create_string_buffer(n.value)
if libc.sysctl(mib, 3, buf, ctypes.byref(n), None, 0) != 0:
    print("error")
    sys.exit(0)
raw = buf.raw[:n.value]
argc = struct.unpack("i", raw[:4])[0]
resto = raw[4:]
resto = resto[resto.index(b"\0"):].lstrip(b"\0")  # la ruta del ejecutable y su relleno
print("si" if b"--oculta" in resto.split(b"\0")[:argc] else "no")
PY
}

# cierra Tenca con un Apple Event quit y espera a que terminen lanzador y servidor (20 s cada cosa)
cerrar_con_quit() {
    local osa fin
    osascript -e 'quit app "Tenca"' &
    osa=$!
    fin=$((SECONDS + 20))
    while kill -0 "$osa" 2>/dev/null && [ "$SECONDS" -lt "$fin" ]; do sleep 1; done
    kill -0 "$osa" 2>/dev/null && kill "$osa" 2>/dev/null
    fin=$((SECONDS + 20))
    while { kill -0 "$LANZ_PID" || kill -0 "$PY_PID"; } 2>/dev/null && [ "$SECONDS" -lt "$fin" ]; do sleep 1; done
    ! kill -0 "$LANZ_PID" 2>/dev/null && ! kill -0 "$PY_PID" 2>/dev/null
}

http_de() {
    curl -s -o /dev/null -m 2 -w '%{http_code}' "http://127.0.0.1:$PUERTO/api/ping" 2>/dev/null || true
}

instalar() {  # la línea de instalación tal cual, con los ganchos de prueba
    local t0=$SECONDS rc
    set -o pipefail
    curl -fsSL "file://$REPO/mac/instalar.sh" | TENCA_TARBALL_URL="file://$T/codigo.tar.gz" \
        TENCA_LANZADOR_ZIP="$ZIP" TENCA_LANZADOR_SHA256="$ZIP_SHA" TENCA_NO_ABRIR=1 sh -s -- "$SHA" \
        2>&1 | tee "$T/instalar.out"
    rc=$?
    set +o pipefail
    echo "(instalar: rc=$rc en $((SECONDS - t0)) s)"
    return "$rc"
}

paso "Máquina"
sw_vers
uname -m
[ "$(git -C "$REPO" rev-parse HEAD)" = "$SHA" ] || fatal "HEAD no es GITHUB_SHA ($SHA)"
if pgrep -x Tenca >/dev/null || [ -e "$APP" ] || [ -e "$HOME/Tenca" ]; then
    fatal "el runner ya tiene Tenca: esta prueba necesita un HOME sin instalar"
fi
mkdir -p "$T" || fatal "no puedo crear $T"

paso "1. tar del commit (tenca-$SHA) y Tenca.app"
git -C "$REPO" archive --format=tar.gz --prefix="tenca-$SHA/" -o "$T/codigo.tar.gz" HEAD || fatal "git archive"
ls -l "$T/codigo.tar.gz"
bash "$REPO/mac/construir_app.sh" "$RUNNER_TEMP/app" || fatal "construir_app.sh"
ZIP="$RUNNER_TEMP/app/Tenca.app.zip"
[ -f "$ZIP" ] || fatal "construir_app.sh no ha dejado $ZIP"
ZIP_SHA=$(shasum -a 256 "$ZIP" | awk '{print $1}')
echo "Tenca.app.zip sha256 $ZIP_SHA"

paso "2. instalación nueva"
mkdir -p "$(dirname "$REUNION")" && echo "no tocar" >"$REUNION" || fatal "no puedo crear la reunión de prueba"
instalar || fatal "la instalación ha fallado"

paso "2b. arranque al iniciar sesión: LaunchAgent cargado y Tenca abierta por él, oculta"
plutil -lint "$PLIST" || mal "el plist del LaunchAgent no es válido"
if launchctl print "gui/$(id -u)/$ETIQUETA" >"$T/launchagent.txt" 2>&1; then
    grep -E '^[[:space:]]*(state|runs|last exit code) =' "$T/launchagent.txt"
    grep -q -- '--oculta' "$T/launchagent.txt" || mal "launchctl print no enseña --oculta en los argumentos del job"
else
    mal "el LaunchAgent no está cargado tras instalar"
fi
grep -q 'ítem de segundo plano' "$T/instalar.out" || mal "el instalador no avisa del ítem de segundo plano"
fin=$((SECONDS + 90))
listo=0
while [ "$SECONDS" -lt "$fin" ]; do
    http=$(http_de)
    if [ "$http" != 000 ] && buscar_procesos; then
        listo=1
        break
    fi
    sleep 1
done
if [ "$listo" = 1 ]; then
    echo "abierta por el LaunchAgent: lanzador $LANZ_PID -> python $PY_PID, HTTP $http"
    oculta=$(tiene_oculta "$PY_PID")
    [ "$oculta" = si ] || mal "el servidor que abrió el LaunchAgent no lleva --oculta ($oculta)"
    cerrar_con_quit || { mal "tras quit siguen vivos: lanzador $LANZ_PID / python $PY_PID"; parar_todo; }
else
    mal "el LaunchAgent no ha abierto Tenca en 90 s (HTTP ${http:-000}, lanzador ${LANZ_PID:-ninguno})"
    parar_todo
fi

paso "3. estructura, firma y ruedas"
for f in "$SOPORTE/bin/uv" "$SOPORTE/venv/bin/python3" "$SOPORTE/arranque.py" "$SOPORTE/version.txt" \
    "$SOPORTE/lanzador.txt" "$SOPORTE/desinstalar.sh" "$EXE" "$APP/Contents/Info.plist" \
    "$HOME/Tenca/_app/server.py" "$HOME/Tenca/_app/version.txt" "$PLIST"; do
    [ -e "$f" ] && echo "ok  $f" || mal "falta $f"
done
[ "$(cat "$SOPORTE/version.txt")" = "$SHA" ] || mal "version.txt no es $SHA"
# la fecha del commit (git archive pone su hora a cada fichero), en la hora de Madrid como el %cs de git; no la de hoy
FECHA_COMMIT=$(TZ=Europe/Madrid git -C "$REPO" log -1 --date=format-local:%Y-%m-%d --format=%cd HEAD)
[ "$(cat "$HOME/Tenca/_app/version.txt")" = "$FECHA_COMMIT · ${SHA:0:7}" ] \
    || mal "_app/version.txt: $(cat "$HOME/Tenca/_app/version.txt") (commit del $FECHA_COMMIT)"
# ~/Tenca solo para esta cuenta (la reunión de prueba la creó antes este script con 0755) y lo que escribe la app,
# también (arranque.py: umask 077): server.log nace en 0600
[ "$(stat -f %Lp "$HOME/Tenca")" = 700 ] || mal "~/Tenca en $(stat -f %Lp "$HOME/Tenca"), no 700"
[ "$(stat -f %Lp "$SOPORTE/datos/server.log")" = 600 ] \
    || mal "server.log en $(stat -f %Lp "$SOPORTE/datos/server.log"), no 600 (¿umask de arranque.py?)"
[ "$(cat "$SOPORTE/lanzador.txt")" = "1 $ZIP_SHA" ] || mal "lanzador.txt: $(cat "$SOPORTE/lanzador.txt")"
cmp -s "$SOPORTE/arranque.py" "$REPO/mac/arranque.py" || mal "arranque.py instalado distinto del del repo"
[ "$(cat "$REUNION")" = "no tocar" ] || mal "la reunión de prueba ha cambiado"
"$SOPORTE/bin/uv" --version
"$SOPORTE/venv/bin/python3" -c 'import platform, sys; print(sys.version.split()[0], platform.machine())'
codesign --verify --strict --verbose=2 "$APP" || mal "codesign --verify del Tenca.app instalado"
codesign -dv "$APP" 2>&1 | grep -E '^(Identifier|Format|CodeDirectory|Signature)'
"$SOPORTE/venv/bin/python" "$REPO/mac/comprobar_ruedas.py" "$SOPORTE/venv/bin/python" \
    --lock "$REPO/mac/requirements-mac.txt" || mal "comprobar_ruedas.py"

paso "4. humo: open -a, HTTP en $PUERTO y lanzador -> python"
open -a "$APP" || fatal "open -a rc=$?"
fin=$((SECONDS + 90))
listo=0
while [ "$SECONDS" -lt "$fin" ]; do
    http=$(http_de)
    if [ "$http" != 000 ] && buscar_procesos; then
        listo=1
        break
    fi
    sleep 1
done
[ "$listo" = 1 ] || fatal "Tenca no ha arrancado en 90 s (HTTP ${http:-000}, lanzador ${LANZ_PID:-ninguno})"
echo "HTTP $http en $((SECONDS - fin + 90)) s; lanzador $LANZ_PID -> python $PY_PID"
ps -o pid=,ppid=,comm= -p "$LANZ_PID,$PY_PID"
PRIMER_PY=$PY_PID

paso "4b. reabrir (SIGUSR1 al servidor, que la ignora)"
open -a "$APP" || mal "open -a (reabrir) rc=$?"
sleep 5
buscar_procesos || mal "tras reabrir no está el par lanzador -> python"
[ "$PY_PID" = "$PRIMER_PY" ] || mal "el servidor ha cambiado de pid al reabrir ($PRIMER_PY -> ${PY_PID:-ninguno})"
[ "$(pgrep -x Tenca | wc -l | tr -d ' ')" = 1 ] || mal "hay más de un lanzador tras reabrir"
# que siga contestando, con hasta 30 s: recien arrancada (3 s antes), en la VM Intel de macOS 15 de la CI una sola
# peticion con 2 s de tope se quedo sin respuesta con el mismo servidor vivo (06/12/2026); lo que se mide es que
# reabrir no lo cuelga ni lo mata, no que conteste en 2 s mientras termina de arrancar
fin=$((SECONDS + 30))
http=$(http_de)
while [ "$http" = 000 ] && [ "$SECONDS" -lt "$fin" ] && kill -0 "$PRIMER_PY" 2>/dev/null; do
    sleep 1
    http=$(http_de)
done
[ "$http" != 000 ] || mal "el servidor no contesta tras reabrir (30 s)"
echo "tras reabrir: HTTP $http en $((SECONDS - fin + 30)) s"

paso "4c. salir (Apple Event quit)"
osascript -e 'quit app "Tenca"' &
osa=$!
fin=$((SECONDS + 20))
while kill -0 "$osa" 2>/dev/null && [ "$SECONDS" -lt "$fin" ]; do sleep 1; done
if kill -0 "$osa" 2>/dev/null; then
    kill "$osa" 2>/dev/null
    mal "osascript no ha vuelto en 20 s"
else
    wait "$osa" || mal "osascript rc=$?"
fi
fin=$((SECONDS + 20))
while { kill -0 "$LANZ_PID" || kill -0 "$PY_PID"; } 2>/dev/null && [ "$SECONDS" -lt "$fin" ]; do sleep 1; done
if kill -0 "$LANZ_PID" 2>/dev/null || kill -0 "$PY_PID" 2>/dev/null; then
    mal "tras quit siguen vivos: lanzador $LANZ_PID / python $PY_PID"
    parar_todo
else
    echo "terminados los dos"
fi

paso "5. actualización encima"
antes_exe=$(stat -f '%i %m' "$EXE")
antes_app=$(stat -f '%i' "$HOME/Tenca/_app")
chmod 755 "$HOME/Tenca"  # como la dejaba instalar.sh hasta el 07/12/2026: al actualizar pasa a 700
instalar || fatal "la actualización ha fallado"
[ "$(stat -f %Lp "$HOME/Tenca")" = 700 ] || mal "tras actualizar, ~/Tenca en $(stat -f %Lp "$HOME/Tenca"), no 700"
[ "$(stat -f '%i %m' "$EXE")" = "$antes_exe" ] || mal "el lanzador se ha reinstalado en una actualización"
[ "$(stat -f '%i' "$HOME/Tenca/_app")" != "$antes_app" ] || mal "_app no se ha sustituido"
grep -q 'te volverá a pedir' "$T/instalar.out" && mal "la actualización avisa de permisos sin cambiar el lanzador"
[ "$(cat "$REUNION")" = "no tocar" ] || mal "la reunión de prueba ha cambiado"
ls -la "$HOME/Tenca" "$SOPORTE"
grep -q 'ítem de segundo plano' "$T/instalar.out" || mal "la actualización no avisa del ítem de segundo plano"

paso "6. desinstalar"
parar_todo
sh "$SOPORTE/desinstalar.sh" </dev/null || mal "desinstalar.sh rc=$?"
launchctl print "gui/$(id -u)/$ETIQUETA" >/dev/null 2>&1 && mal "el LaunchAgent sigue cargado tras desinstalar"
for f in "$PLIST" "$APP" "$HOME/Tenca/_app" "$SOPORTE/venv" "$SOPORTE/desinstalar.sh"; do
    [ -e "$f" ] && mal "sigue $f tras desinstalar"
done
[ "$(cat "$REUNION")" = "no tocar" ] || mal "la reunión de prueba ha cambiado al desinstalar"
ls -la "$HOME/Tenca" "$SOPORTE" 2>&1

parar_todo
if [ "$FALLOS" -gt 0 ]; then
    volcar
    echo "$FALLOS fallos" >&2
    exit 1
fi
echo "instalador de punta a punta: todo bien"
