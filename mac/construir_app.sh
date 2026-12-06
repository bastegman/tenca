#!/bin/bash
# Construye y firma Tenca.app, el lanzador congelado, y su zip. Corre en la CI (job app de .github/workflows/mac.yml):
# el zip que sale de ahí es el que se commitea como mac/Tenca.app.zip y cuyo sha256 va en LANZADOR_SHA256 de
# mac/instalar.sh. Ni el instalador ni las actualizaciones lo recompilan ni lo vuelven a firmar.
#
#   bash mac/construir_app.sh SALIDA          -> SALIDA/Tenca.app y SALIDA/Tenca.app.zip
#   bash mac/construir_app.sh --fuente-sha    -> solo imprime el FUENTE_SHA de las fuentes actuales
#
# Por qué así:
# - Firma ad-hoc: el requisito designado es el cdhash, y macOS ata a él los permisos de micrófono y de audio del
#   sistema. Cualquier byte distinto (binario, Info.plist o icono) es otra app para macOS, que vuelve a pedirlos.
# - Sin el modo reforzado de codesign: con él y sin el entitlement de entrada de audio, macOS ni siquiera pregunta.
#   Tampoco se firma «en profundidad»: el bundle solo tiene un ejecutable.
# - FUENTE_SHA = sha256 de la concatenación, en este orden fijo, de lanzador/main.m, Info.plist y Tenca.icns. Va dentro
#   del binario (cadena «TencaLanzador <versión> fuente <sha>») y mac/comprobar_app.py lo recalcula igual: si una
#   fuente cambia sin reconstruir el zip, la comprobación falla.
# - Universal (arm64 + x86_64) con suelo macOS 13.0; TENCA_ARCHS="x86_64" (por ejemplo) compila solo esas
#   arquitecturas, para pruebas rápidas.
# - Zip con ditto sin atributos extendidos, ACL ni cuarentena: el instalador lo baja con curl y lo extrae con ditto,
#   y nada de eso debe viajar dentro.
# Funciona con Xcode (runners macos-15) y con las Command Line Tools.
set -euo pipefail

MAC="$(cd "$(dirname "$0")" && pwd)"
FUENTES=("$MAC/lanzador/main.m" "$MAC/Info.plist" "$MAC/Tenca.icns")

sha256() {
    if command -v shasum >/dev/null 2>&1; then shasum -a 256 | cut -d' ' -f1; else sha256sum | cut -d' ' -f1; fi
}

FUENTE_SHA="$(cat "${FUENTES[@]}" | sha256)"
if [ "${1:-}" = "--fuente-sha" ]; then
    echo "$FUENTE_SHA"
    exit 0
fi
SALIDA="${1:?uso: bash mac/construir_app.sh SALIDA | --fuente-sha}"

# La versión del lanzador está en main.m y en el Info.plist (CFBundleVersion y CFBundleShortVersionString): iguales.
VERSION="$(sed -n 's/^#define LANZADOR_VERSION "\(.*\)"$/\1/p' "$MAC/lanzador/main.m")"
[ -n "$VERSION" ] || { echo "main.m no define LANZADOR_VERSION" >&2; exit 1; }
plutil -lint "$MAC/Info.plist" >/dev/null
for clave in CFBundleVersion CFBundleShortVersionString; do
    valor="$(plutil -extract "$clave" raw -o - "$MAC/Info.plist")"
    [ "$valor" = "$VERSION" ] || { echo "$clave = $valor en Info.plist, LANZADOR_VERSION = $VERSION en main.m" >&2; exit 1; }
done

read -r -a ARCHS <<< "${TENCA_ARCHS:-arm64 x86_64}"
ARCH_FLAGS=()
for a in "${ARCHS[@]}"; do ARCH_FLAGS+=(-arch "$a"); done

APP="$SALIDA/Tenca.app"
ZIP="$SALIDA/Tenca.app.zip"
mkdir -p "$SALIDA"
rm -rf "${APP:?}" "${ZIP:?}"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

clang "${ARCH_FLAGS[@]}" -mmacosx-version-min=13.0 -fobjc-arc -O2 -Wall -Werror \
    -DFUENTE_SHA="\"$FUENTE_SHA\"" -framework Cocoa \
    -o "$APP/Contents/MacOS/Tenca" "$MAC/lanzador/main.m"
cp "$MAC/Info.plist" "$APP/Contents/Info.plist"
cp "$MAC/Tenca.icns" "$APP/Contents/Resources/Tenca.icns"
printf 'APPL????' > "$APP/Contents/PkgInfo"
xattr -cr "$APP" 2>/dev/null || true  # lo que cp arrastre (p. ej. com.apple.provenance) no entra en el bundle

codesign --force --sign - --timestamp=none "$APP"
codesign --verify --strict --verbose=2 "$APP"

LIPO="$(lipo -archs "$APP/Contents/MacOS/Tenca")"
for a in "${ARCHS[@]}"; do
    case " $LIPO " in *" $a "*) ;; *) echo "falta la arquitectura $a en el binario ($LIPO)" >&2; exit 1 ;; esac
done
REQUISITO="$(codesign -d -r- "$APP" 2>&1 | grep 'designated =>' || true)"
case "$REQUISITO" in *"designated => cdhash"*) ;; *) echo "el requisito designado no es el cdhash: $REQUISITO" >&2; exit 1 ;; esac

echo "FUENTE_SHA: $FUENTE_SHA"
echo "lipo -archs: $LIPO"
echo "requisito: $REQUISITO"
for a in "${ARCHS[@]}"; do
    info="$(codesign -dvvv --arch "$a" "$APP" 2>&1)"
    case "$info" in *"Signature=adhoc"*) ;; *) echo "$a: la firma no es ad-hoc" >&2; exit 1 ;; esac
    flags="$(printf '%s\n' "$info" | sed -n 's/^CodeDirectory .*flags=\([^ ]*\).*/\1/p')"
    case "$flags" in *runtime*) echo "$a: la firma lleva el modo reforzado ($flags)" >&2; exit 1 ;; esac
    echo "cdhash $a: $(printf '%s\n' "$info" | sed -n 's/^CDHash=//p') (flags $flags)"
done

ditto -c -k --keepParent --norsrc --noextattr --noqtn --noacl "$APP" "$ZIP"
echo "zip: $ZIP"
echo "sha256 del zip: $(sha256 < "$ZIP")  (LANZADOR_SHA256 de mac/instalar.sh)"
