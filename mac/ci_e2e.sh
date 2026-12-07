#!/bin/bash
# E2E de procesado en macOS: tests/test_e2e_procesado.py, la misma que corre e2e-procesado.yml en Windows. Elige cada
# modo en Ajustes como el usuario, descarga Whisper medium de verdad (con su progreso en MB y %), transcribe una
# grabacion en directo y un WAV desde la cola, resume con un Claude Code falso en el PATH (el `claude` POSIX que escribe
# la propia prueba) y prueba la API contra una falsa en 127.0.0.1. El audio, con `say` y afconvert: en ingles, porque
# la E2E comprueba que se oye «test», que al pasar la reunion a «Solo español» lo ya escrito se rehace en español y
# que con voz inglesa propone el ingles.
#
# Con lo que instala instalar.sh (el lock de Mac, --require-hashes) mas Playwright y solo su Chromium sin interfaz,
# en un venv APARTE: el del lock sigue siendo exactamente el lock para los demas pasos.
# Falla si la E2E falla, si se salta o si corre 0 tests (como en Windows).
#
# Uso: bash mac/ci_e2e.sh <venv nuevo> <carpeta de artefactos>
set -u
RAIZ="$(cd "$(dirname "$0")/.." && pwd)"
VENV="${1:?uso: ci_e2e.sh <venv nuevo> <carpeta de artefactos>}"
ART="${2:?uso: ci_e2e.sh <venv nuevo> <carpeta de artefactos>}"
UV="${UV:-uv}"
# fijada: con la que se ha probado en Mac (su Chromium sin interfaz es el v1248)
PLAYWRIGHT_VERSION="1.64.1"
PY="$VENV/bin/python"

mkdir -p "$ART" || exit 1
"$UV" venv "$VENV" --python 3.12 || exit 1
# la red de las VM de la CI a veces se cae un minuto: cada instalacion, hasta 3 intentos (ci_reintentar.sh)
REINTENTAR=(bash "$RAIZ/mac/ci_reintentar.sh")
"${REINTENTAR[@]}" "$UV" pip sync --python "$PY" --require-hashes "$RAIZ/mac/requirements-mac.txt" || exit 1
"${REINTENTAR[@]}" "$UV" pip install --python "$PY" "playwright==$PLAYWRIGHT_VERSION" || exit 1
# solo el Chromium sin interfaz: launch() sin headless=False no usa otro, y son ~100 MB menos que el completo
"${REINTENTAR[@]}" "$PY" -m playwright install --only-shell chromium || exit 1

echo "== voces inglesas del sistema (la E2E usa Samantha, Alex, Daniel o Karen, o la de por defecto)"
say -v '?' | grep -E "^[^#]*en_(US|GB|AU)" | head -12

SALIDA="$ART/e2e-procesado-unittest.txt"
(cd "$RAIZ/tests" && CHULETA_E2E_PROCESADO=1 NOTAS_ARTEFACTOS="$ART" "$PY" -m unittest -v test_e2e_procesado) 2>&1 |
  tee "$SALIDA"
rc=${PIPESTATUS[0]}
if [ "$rc" -ne 0 ]; then
  echo "::error::la E2E de procesado ha fallado (rc $rc)"
  exit 1
fi
if grep -q "skipped" "$SALIDA"; then
  echo "::error::la E2E de procesado se ha saltado"
  exit 1
fi
if ! grep -Eq "^Ran [1-9][0-9]* tests?" "$SALIDA"; then
  echo "::error::la E2E de procesado no ha corrido ningun test"
  exit 1
fi
echo "E2E de procesado en macOS: OK"
