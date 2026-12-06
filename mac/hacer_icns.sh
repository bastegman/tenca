#!/bin/bash
# Genera mac/Tenca.icns a partir de design/icono.svg. Herramienta de desarrollo: el .icns se commitea porque entra en
# el sello del bundle de Tenca.app (y en su FUENTE_SHA). Regenerarlo cambia el cdhash: hay que reconstruir el zip en la
# CI, subir LANZADOR_VERSION y avisar de que macOS volverá a pedir los permisos. Solo se ejecuta si cambia el dibujo.
#
#   bash mac/hacer_icns.sh                       # design/icono.svg -> mac/Tenca.icns
#   bash mac/hacer_icns.sh dibujo.svg salida.icns
#
# Rasteriza el SVG con Chrome headless (igual que make_icons.py: fiel al SVG, sin dependencias de Python) a 1024 px,
# con el azulejo a 824 px y 100 px de margen transparente: es la rejilla de los iconos de macOS desde Big Sur, y a
# sangre completa Tenca se vería más grande que las demás apps en el Dock y en Finder. Los tamaños menores salen de ese
# 1024 con sips (16 a 512 px, cada uno también a @2x) e iconutil monta el .icns. --use-mock-keychain evita que Chrome
# pida acceso al Llavero.
set -euo pipefail

MAC="$(cd "$(dirname "$0")" && pwd)"
RAIZ="$(dirname "$MAC")"
SVG="${1:-$RAIZ/design/icono.svg}"
SALIDA="${2:-$MAC/Tenca.icns}"
CHROME="${CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"

[ -f "$SVG" ] || { echo "no existe $SVG" >&2; exit 1; }
[ -x "$CHROME" ] || { echo "hace falta Google Chrome (o CHROME=ruta del ejecutable)" >&2; exit 1; }
SVG="$(cd "$(dirname "$SVG")" && pwd)/$(basename "$SVG")"

TMP="$(mktemp -d)"
trap 'rm -rf "${TMP:?}"' EXIT

cat > "$TMP/icono.html" <<EOF
<!doctype html><html><body style="margin:0;background:transparent">
<img src="file://$SVG" width="824" height="824" style="display:block;position:absolute;left:100px;top:100px">
</body></html>
EOF

"$CHROME" --headless=new --disable-gpu --hide-scrollbars --no-first-run --use-mock-keychain \
    --user-data-dir="$TMP/perfil" --force-device-scale-factor=1 --default-background-color=00000000 \
    --window-size=1024,1024 --screenshot="$TMP/1024.png" "file://$TMP/icono.html" >/dev/null 2>&1

ancho="$(sips -g pixelWidth "$TMP/1024.png" | awk '/pixelWidth/ {print $2}')"
alto="$(sips -g pixelHeight "$TMP/1024.png" | awk '/pixelHeight/ {print $2}')"
[ "$ancho" = 1024 ] && [ "$alto" = 1024 ] || { echo "la captura salió de ${ancho}x${alto}, no de 1024x1024" >&2; exit 1; }

mkdir "$TMP/Tenca.iconset"
for t in 16 32 128 256 512; do
    d=$((t * 2))
    sips -z "$t" "$t" "$TMP/1024.png" --out "$TMP/Tenca.iconset/icon_${t}x${t}.png" >/dev/null
    sips -z "$d" "$d" "$TMP/1024.png" --out "$TMP/Tenca.iconset/icon_${t}x${t}@2x.png" >/dev/null
done
iconutil -c icns -o "$SALIDA" "$TMP/Tenca.iconset"
echo "$SALIDA: $(wc -c < "$SALIDA" | tr -d ' ') bytes, sha256 $(shasum -a 256 "$SALIDA" | cut -d' ' -f1)"
