#!/bin/bash
# CI de macOS, intento barato: conceder el audio del sistema (kTCCServiceAudioCapture) y el micro
# (kTCCServiceMicrophone) escribiendo filas en TCC.db, como hace la propia imagen del runner con el micro y la pantalla
# (actions/runner-images, images/macos/scripts/build/configure-tccdb-macos.sh). Si funciona, el paso siguiente
# (python mac/ci_tap.py --espera audio) prueba la captura real en la CI. Puede no servir: TCC puede exigir un requisito
# de firma para este servicio o tener la decision en cache, y el proceso «responsable» que mira TCC puede ser otro. El
# paso que lo usa no rompe el job (continue-on-error).
#
# Clientes: los mismos que la imagen usa para el micro y la pantalla (el agente del runner es el responsable de lo que
# lanza el job), /bin/bash y /bin/sh, y el Python del venv (el enlace y el ejecutable real).
#
# SOLO en GitHub Actions: en cualquier otro Mac sale con 2 sin tocar nada.
#
#   bash mac/ci_tcc.sh RUTA_AL_PYTHON_DEL_VENV
set -u
if [ "${GITHUB_ACTIONS:-}" != "true" ]; then
  echo "ci_tcc.sh solo corre en GitHub Actions (GITHUB_ACTIONS=true): no se toca nada"
  exit 2
fi
PY="${1:?uso: bash mac/ci_tcc.sh RUTA_AL_PYTHON_DEL_VENV}"

clientes=(
  /opt/hca/hosted-compute-agent
  /opt/hca/start_hca.sh
  /usr/local/opt/runner/provisioner/provisioner
  /usr/local/opt/runner/runprovisioner.sh
  /bin/bash
  /bin/sh
  "$PY"
)
real=$("$PY" -c 'import os, sys; print(os.path.realpath(sys.executable))' 2>/dev/null || true)
base=$("$PY" -c 'import os, sys; print(os.path.realpath(getattr(sys, "_base_executable", sys.executable)))' \
  2>/dev/null || true)
for c in "$real" "$base"; do
  [ -n "$c" ] && clientes+=("$c")
done
# Los antepasados de este script (el bash del paso, Runner.Worker, Runner.Listener…): el Python del paso siguiente
# cuelga del mismo bash, y TCC mira el proceso «responsable», que suele ser uno de ellos. Solo comm (la ruta del
# ejecutable): la linea entera de ps puede llevar el entorno de procesos que cambian su titulo.
pid=$$
for _ in 1 2 3 4 5 6 7 8 9 10 11 12; do
  pid=$(ps -o ppid= -p "$pid" 2>/dev/null | tr -d ' ')
  if [ -z "$pid" ] || [ "$pid" -le 1 ]; then
    break
  fi
  exe=$(ps -o comm= -p "$pid" 2>/dev/null)
  echo "antepasado $pid: $exe"
  case "$exe" in
    /*) clientes+=("$exe") ;;
  esac
done
servicios=(kTCCServiceAudioCapture kTCCServiceMicrophone)
ahora=$(date +%s)

# El esquema de la tabla access cambia entre versiones de macOS: se insertan por nombre solo las columnas que existen
# (las demas toman su valor por defecto). auth_value 2 = permitido, auth_reason 4 = puesto por el sistema (como las
# filas de la imagen), auth_version 1, client_type 1 = ruta absoluta.
insertar() {  # $1 = TCC.db, $2 = "sudo" o ""
  local db="$1" pre="$2" cols sql c s n=0
  cols=",$($pre sqlite3 "$db" "SELECT group_concat(name, ',') FROM pragma_table_info('access');" 2>&1),"
  echo "$db: columnas$cols"
  for s in "${servicios[@]}"; do
    for c in "${clientes[@]}"; do
      local nombres="service,client,client_type,auth_value,auth_reason,auth_version"
      local valores="'$s','$c',1,2,4,1"
      case "$cols" in *,indirect_object_identifier,*) nombres+=",indirect_object_identifier"; valores+=",'UNUSED'";; esac
      case "$cols" in *,flags,*) nombres+=",flags"; valores+=",0";; esac
      case "$cols" in *,last_modified,*) nombres+=",last_modified"; valores+=",$ahora";; esac
      sql="INSERT OR REPLACE INTO access ($nombres) VALUES ($valores);"
      if $pre sqlite3 "$db" "$sql"; then
        n=$((n + 1))
      else
        echo "  fallo: $s $c"
      fi
    done
  done
  echo "  $n filas escritas; ahora hay:"
  $pre sqlite3 "$db" "SELECT service, client, auth_value FROM access WHERE service IN \
    ('kTCCServiceAudioCapture', 'kTCCServiceMicrophone') ORDER BY service, client;" 2>&1 | sed 's/^/    /'
}

insertar "/Library/Application Support/com.apple.TCC/TCC.db" sudo
insertar "$HOME/Library/Application Support/com.apple.TCC/TCC.db" ""
# tccd guarda decisiones en memoria: se reinicia (el de sistema y el del usuario) para que lea las filas nuevas
sudo killall tccd 2>/dev/null || true
killall tccd 2>/dev/null || true
exit 0
