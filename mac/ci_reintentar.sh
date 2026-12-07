#!/bin/bash
# Solo CI de macOS: corre una instalacion de dependencias (el lock con uv, Playwright o su Chromium) hasta 3 veces,
# esperando 30 y 60 s entre intentos. Es para la red de las VM de GitHub, que a veces se cae un minuto (06/12/2026, en
# macos-15-intel: «Failed to resolve 'github.com'» y uv con «Request failed after 3 retries in 44.9s», y todos los
# pasos de detras en rojo por un venv a medias). Nunca para tests ni para el instalador de los usuarios.
#
# Uso: bash mac/ci_reintentar.sh <orden> [argumentos…]   (sale con el codigo del ultimo intento)
set -u
[ "$#" -ge 1 ] || { echo "uso: ci_reintentar.sh <orden> [argumentos…]" >&2; exit 2; }
INTENTOS=3
for i in $(seq 1 "$INTENTOS"); do
  "$@"
  rc=$?
  [ "$rc" -eq 0 ] && exit 0
  [ "$i" -eq "$INTENTOS" ] && break
  espera=$((30 * i))
  echo "::warning::intento $i de $INTENTOS fallido (rc $rc): $1 … se reintenta en $espera s (red de la VM)"
  sleep "$espera"
done
echo "::error::$INTENTOS intentos fallidos (rc $rc): $*"
exit "$rc"
