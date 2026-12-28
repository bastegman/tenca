#!/bin/sh
# Instalador de Tenca para macOS (14 o posterior; el audio del sistema pide 14.4), en Apple silicon y en Intel.
#
#   curl -fsSL https://raw.githubusercontent.com/bastegman/tenca/<sha>/mac/instalar.sh | sh -s -- <sha>
#
# <sha> es el commit entero (40 caracteres hexadecimales) de la versión que se instala; para actualizar se ejecuta la
# misma línea con el sha nuevo. Todo queda dentro de la carpeta de usuario y nada pide contraseña:
#   ~/Applications/Tenca.app                 el lanzador, ya construido y firmado en la CI (mac/Tenca.app.zip con su
#                                            sha256 fijado abajo); solo se reinstala si cambia LANZADOR_VERSION o el
#                                            sha256, porque macOS ata los permisos de micrófono y audio del sistema al
#                                            bundle exacto y los volvería a pedir
#   ~/Library/Application Support/Tenca/     uv fijado (bin/uv), Python 3.12 de uv (python/), el entorno con el lock
#                                            mac/requirements-mac.txt (venv/), arranque.py, desinstalar.sh,
#                                            version.txt y lanzador.txt; los datos de la app van en datos/
#   ~/Tenca/_app                             el código de ese commit (con su version.txt, «AAAA-MM-DD · sha», para
#                                            Acerca de); se cambia entero de golpe. Las reuniones de ~/Tenca no se
#                                            tocan nunca
#   ~/Library/LaunchAgents/io.github.bastegman.tenca.plist
#                                            arrancar Tenca oculta al iniciar sesión (open -g -j … --args --oculta); se
#                                            carga en launchctl si aún no lo estaba, y macOS avisa «ítem de segundo
#                                            plano añadido». Lo quita mac/desinstalar.sh
# curl y uv no ponen el atributo de cuarentena a lo que descargan, así que macOS no pide «Abrir igualmente».
#
# Ganchos de prueba (variables de entorno):
#   TENCA_TARBALL_URL      otra fuente del código (https://, http:// o file://) en vez de codeload.github.com; el tar
#                          tiene que traer una sola carpeta cuyo nombre acabe en el sha, como el de codeload
#   TENCA_LANZADOR_ZIP     otro zip de Tenca.app en vez del mac/Tenca.app.zip del código descargado; va siempre con
#   TENCA_LANZADOR_SHA256  su sha256, que se comprueba igual que el fijado
#   TENCA_NO_ABRIR=1       no abre Tenca al acabar (al cargar el LaunchAgent la primera vez, macOS la abre oculta)
#   TENCA_SIN_LAUNCHCTL=1  escribe el LaunchAgent pero no llama a launchctl (no lo carga ni mira si está cargado)
#   TENCA_PRUEBA_MACOS     versión de macOS que se finge (solo para probar los avisos y el suelo de versión)
#
# Todo el script va dentro de principal(), que se llama en la última línea: si la descarga se corta a medias, sh no
# ejecuta nada. Cada paso crítico comprueba su código de salida (set -e no se comporta igual en todos los sh).

LANZADOR_VERSION=1
LANZADOR_SHA256=49d5811d24995ad2831bc7721e6da25ba3b7ad8aa691e49baf52482866d00a9b

UV_VERSION=0.13.10
UV_SHA256_AARCH64=e419bf07533bdbf48795fc793601c834dd79db57a8c49ce8e25cfe3a8639958d
UV_SHA256_X86_64=153e03197588204c04fc4c81cc4bafbfa4280222a385e4ee36a87aeec0ae63b4
PYTHON_VERSION=3.12
LINEA='curl -fsSL https://raw.githubusercontent.com/bastegman/tenca/<sha>/mac/instalar.sh | sh -s -- <sha>'
ETIQUETA=io.github.bastegman.tenca

TRABAJO=

falla() {
    printf '\nTenca: %s\n' "$*" >&2
    printf 'No se ha completado la instalación. Puedes volver a ejecutar la misma línea.\n' >&2
    exit 1
}

paso() {
    printf 'Tenca: %s\n' "$*"
}

limpiar() {
    if [ -n "$TRABAJO" ] && [ -d "$TRABAJO" ]; then
        chmod -R u+w "${TRABAJO:?}" 2>/dev/null
        rm -rf "${TRABAJO:?}"
    fi
}

es_hex() {  # TEXTO LONGITUD
    case $1 in
        '' | *[!0-9a-f]*) return 1 ;;
    esac
    [ "${#1}" -eq "$2" ]
}

sha256_de() {
    shasum -a 256 "$1" 2>/dev/null | awk '{print $1}'
}

descargar() {  # URL DESTINO
    # shellcheck disable=SC2086
    curl -fsSL --retry 3 --connect-timeout 30 $PROTOCOLOS -o "$2" "$1"
}

# La versión que enseña Ajustes > Acerca de (_app/version.txt, «AAAA-MM-DD · sha corto», como la del zip de Windows):
# la que ya traiga el código o, si no trae (el tar de codeload no la lleva: está en .gitignore), la fecha del commit,
# no la de hoy: «Buscar actualizaciones» compara esa fecha con la del Release (instalar hoy una versión vieja decía
# «la tuya es posterior»). git archive (codeload) pone a cada fichero la hora del commit; el día, en la hora de Madrid,
# como el %cs de git en los commits de este repo (scripts/build_zip.py). Sin esa hora, la fecha de hoy.
fecha_del_codigo() {  # FICHERO
    T_COMMIT=$(stat -c %Y "$1" 2>/dev/null || stat -f %m "$1" 2>/dev/null) || T_COMMIT=
    case $T_COMMIT in
        '' | *[!0-9]*) date +%Y-%m-%d ;;
        *) TZ=Europe/Madrid date -r "$T_COMMIT" +%Y-%m-%d 2>/dev/null \
            || TZ=Europe/Madrid date -d "@$T_COMMIT" +%Y-%m-%d 2>/dev/null || date +%Y-%m-%d ;;
    esac
}

escribir_version() {  # CARPETA_APP SHA
    [ -s "$1/version.txt" ] && return 0
    printf '%s · %s\n' "$(fecha_del_codigo "$1/server.py")" "${2%"${2#???????}"}" >"$1/version.txt"
}

# Lo que se instala, nunca más abierto que 022 (ni código ni entorno escribibles por otros), sin pisar un umask más
# estricto del usuario (077 se queda en 077).
umask_prudente() {
    umask "$(printf '%03o' "$((0$(umask) | 022))")"
}

# ~/Tenca (reuniones, audios, transcripciones y notas), solo para esta cuenta: las demás cuentas del Mac están en el
# grupo staff, que entra en la carpeta de usuario. En Windows, %USERPROFILE%\Tenca hereda el ACL privado del perfil.
# Nueva, 0700; la de una instalación anterior (0755), también a 0700 al actualizar.
raiz_privada() {  # CARPETA
    if [ -d "$1" ]; then
        chmod 700 "$1"
    else
        mkdir -p -m 700 "$1"
    fi
}

# Qué hacer si raiz_privada falla: depende de qué hay en esa ruta.
raiz_que_hacer() {  # CARPETA
    if [ -L "$1" ]; then
        printf '%s %s' "Es un enlace a $(readlink "$1"). Quita el enlace o apúntalo a una carpeta tuya en el disco" \
            "de este Mac (en una unidad de red no se puede dejar privada)."
    elif [ -e "$1" ] && [ ! -d "$1" ]; then
        printf '%s' "Ya hay un archivo con ese nombre: cámbiale el nombre."
    elif [ -d "$1" ] && [ ! -O "$1" ]; then
        printf '%s' "La carpeta es de otra cuenta de este Mac: cámbiale el nombre y se creará una nueva, tuya."
    elif [ -d "$1" ]; then
        printf '%s %s' "Suele pasar si está en una unidad de red o en un disco externo que no guarda permisos:" \
            "pásala al disco de este Mac."
    else
        printf '%s' "Comprueba que puedes crear carpetas en $(dirname "$1") y que queda espacio en el disco."
    fi
}

escapar_xml() {
    printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'
}

# «Arrancar al iniciar sesión»: un LaunchAgent del usuario que abre Tenca.app en segundo plano y sin ventana. Con
# `open -g -j -a` (y no el Python a pelo) macOS la trata como la app, con sus permisos de micrófono y audio. Sin
# KeepAlive: si el usuario la cierra, no vuelve. La ruta va expandida: launchd no expande ~ ni $HOME.
escribir_launchagent() {  # RUTA_APP
    AGENTES="$HOME/Library/LaunchAgents"
    PLIST="$AGENTES/$ETIQUETA.plist"
    APP_XML=$(escapar_xml "$1")
    mkdir -p "$AGENTES" || return 1
    {
        printf '<?xml version="1.0" encoding="UTF-8"?>\n'
        printf '%s %s\n' '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"' \
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">'
        printf '<plist version="1.0">\n<dict>\n'
        printf '\t<key>Label</key>\n\t<string>%s</string>\n' "$ETIQUETA"
        printf '\t<key>ProgramArguments</key>\n\t<array>\n'
        for ARG in /usr/bin/open -g -j -a "$APP_XML" --args --oculta; do
            printf '\t\t<string>%s</string>\n' "$ARG"
        done
        printf '\t</array>\n\t<key>RunAtLoad</key>\n\t<true/>\n'
        # en Ajustes > General > Items de inicio sale como «Tenca» (sin esto, como /usr/bin/open)
        printf '\t<key>AssociatedBundleIdentifiers</key>\n\t<array>\n\t\t<string>%s</string>\n\t</array>\n' \
            io.github.bastegman.tenca
        printf '\t<key>ProcessType</key>\n\t<string>Interactive</string>\n'
        printf '\t<key>LimitLoadToSessionType</key>\n\t<string>Aqua</string>\n'
        printf '</dict>\n</plist>\n'
    } >"$PLIST.nuevo" && chmod 644 "$PLIST.nuevo" && mv -f "$PLIST.nuevo" "$PLIST" && return 0
    rm -f "$PLIST.nuevo"
    return 1
}

# Lo deja cargado en launchctl si aún no lo está (después, macOS lo carga en cada inicio de sesión). Al cargarlo,
# RunAtLoad abre Tenca oculta en ese momento. Imprime «cargado», «ya-estaba», «sin-launchctl» o «fallo».
cargar_launchagent() {
    if [ "${TENCA_SIN_LAUNCHCTL:-}" = 1 ]; then
        echo sin-launchctl
        return 0
    fi
    DOMINIO="gui/$(id -u)"
    if launchctl print "$DOMINIO/$ETIQUETA" >/dev/null 2>&1; then
        echo ya-estaba
    elif launchctl bootstrap "$DOMINIO" "$HOME/Library/LaunchAgents/$ETIQUETA.plist" >/dev/null 2>&1; then
        echo cargado
    else
        echo fallo
    fi
}

principal() {
    PATH=/usr/bin:/bin:/usr/sbin:/sbin
    export PATH
    umask_prudente

    SHA=${1:-}
    if ! es_hex "$SHA" 40; then
        printf 'Uso: %s\n' "$LINEA" >&2
        falla "falta el código de la versión: el sha del commit, 40 caracteres hexadecimales en minúsculas."
    fi
    if [ "$(uname -s)" != Darwin ]; then
        falla "este instalador es para macOS."
    fi
    if [ "$(id -u)" = 0 ]; then
        falla "no ejecutes el instalador como administrador (root): Tenca se instala en tu carpeta de usuario."
    fi
    if [ -z "${HOME:-}" ] || [ ! -d "$HOME" ]; then
        falla "no encuentro tu carpeta de usuario (HOME)."
    fi

    # versión de macOS: 13 o anterior no (el lock se resuelve para macOS 14: en Apple silicon, PyAV y onnxruntime
    # no tienen ruedas para 13, y en 13 solo se quedan los Intel de 2017 o antes); 14.0-14.3 solo graban el micro
    # (los process taps de Core Audio son de 14.2 y se prometen desde 14.4)
    MACOS=${TENCA_PRUEBA_MACOS:-$(sw_vers -productVersion 2>/dev/null)}
    MAYOR=${MACOS%%.*}
    case $MACOS in
        *.*) MENOR=${MACOS#*.}; MENOR=${MENOR%%.*} ;;
        *) MENOR=0 ;;
    esac
    case $MAYOR$MENOR in
        '' | *[!0-9]*) falla "no sé qué versión de macOS es esta («${MACOS}»)." ;;
    esac
    if [ "$MAYOR" -le 13 ]; then
        falla "Tenca necesita macOS 14 o posterior (mejor 14.4), y este Mac tiene macOS $MACOS. Actualízalo en
       Ajustes del Sistema > General > Actualización de software."
    fi
    SOLO_MICRO=0
    if [ "$MAYOR" -eq 14 ] && [ "$MENOR" -lt 4 ]; then
        SOLO_MICRO=1
        printf 'Tenca: este Mac tiene macOS %s. Tenca grabará solo el micrófono: para grabar también el audio del\n' \
            "$MACOS"
        printf '       sistema (lo que se oye en la llamada) hace falta macOS 14.4 o posterior.\n'
    fi

    # arquitectura: en Apple silicon con la Terminal en Rosetta, uv y Python van en arm64 (arch -arm64)
    ARCH_PREFIJO=
    case $(uname -m) in
        arm64) UV_ARCH=aarch64 ;;
        x86_64)
            if [ "$(sysctl -n sysctl.proc_translated 2>/dev/null)" = 1 ]; then
                UV_ARCH=aarch64
                ARCH_PREFIJO="arch -arm64"
            else
                UV_ARCH=x86_64
            fi
            ;;
        *) falla "arquitectura no soportada: $(uname -m)." ;;
    esac
    if [ "$UV_ARCH" = aarch64 ]; then
        UV_SHA256=$UV_SHA256_AARCH64
        ARCH_PYTHON=arm64
    else
        UV_SHA256=$UV_SHA256_X86_64
        ARCH_PYTHON=x86_64
    fi

    # el lanzador: el del código descargado con su sha256 fijado, o el de los ganchos de prueba
    if [ -n "${TENCA_LANZADOR_ZIP:-}" ]; then
        ZIP_LANZADOR=$TENCA_LANZADOR_ZIP
        SHA_LANZADOR=${TENCA_LANZADOR_SHA256:-}
        es_hex "$SHA_LANZADOR" 64 || falla "TENCA_LANZADOR_ZIP va con TENCA_LANZADOR_SHA256 (64 hexadecimales)."
        [ -f "$ZIP_LANZADOR" ] || falla "no existe TENCA_LANZADOR_ZIP: $ZIP_LANZADOR"
    else
        [ -z "${TENCA_LANZADOR_SHA256:-}" ] || falla "TENCA_LANZADOR_SHA256 solo vale junto a TENCA_LANZADOR_ZIP."
        ZIP_LANZADOR=
        SHA_LANZADOR=$LANZADOR_SHA256
        es_hex "$SHA_LANZADOR" 64 || falla "LANZADOR_SHA256 no es un sha256."
        case $SHA_LANZADOR in
            *[!0]*) ;;
            *) falla "esta versión aún no trae el lanzador Tenca.app construido. Instala una versión publicada." ;;
        esac
    fi

    if pgrep -x -U "$(id -u)" Tenca >/dev/null 2>&1; then
        falla "Tenca está abierta. Ciérrala (en la barra de menús, su icono > Salir de Tenca) y vuelve a ejecutar" \
            "la misma línea."
    fi

    SOPORTE="$HOME/Library/Application Support/Tenca"
    RAIZ="$HOME/Tenca"
    APPS="$HOME/Applications"
    VENV="$SOPORTE/venv"
    UV="$SOPORTE/bin/uv"
    if [ -n "${TENCA_TARBALL_URL:-}" ]; then
        URL_CODIGO=$TENCA_TARBALL_URL
        PROTOCOLOS="--proto =https,http,file --proto-redir =https,http"
    else
        URL_CODIGO="https://codeload.github.com/bastegman/tenca/tar.gz/$SHA"
        PROTOCOLOS="--proto =https --proto-redir =https"
    fi

    mkdir -p "$SOPORTE/bin" || falla "no puedo crear $SOPORTE."
    trap limpiar EXIT
    trap 'exit 130' INT TERM HUP
    TRABAJO=$(mktemp -d "$SOPORTE/.instalando.XXXXXX") || falla "no puedo crear una carpeta temporal en $SOPORTE."
    [ -n "$TRABAJO" ] && [ -d "$TRABAJO" ] || falla "no puedo crear una carpeta temporal en $SOPORTE."

    # 1. uv fijado (comprobado por sha256); si ya está esa versión y es de esta arquitectura, se reutiliza
    UV_VALE=0
    case $("$UV" --version 2>/dev/null) in
        "uv $UV_VERSION ("*"$UV_ARCH-apple-darwin)") UV_VALE=1 ;;
    esac
    if [ "$UV_VALE" = 0 ]; then
        paso "descargando uv ${UV_VERSION}…"
        URL_UV="https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$UV_ARCH-apple-darwin.tar.gz"
        curl -fsSL --retry 3 --connect-timeout 30 --proto =https --proto-redir =https -o "$TRABAJO/uv.tar.gz" \
            "$URL_UV" || falla "no he podido descargar uv ($URL_UV)."
        [ "$(sha256_de "$TRABAJO/uv.tar.gz")" = "$UV_SHA256" ] || falla "uv descargado no casa con su sha256."
        mkdir "$TRABAJO/uv" && tar -xzf "$TRABAJO/uv.tar.gz" -C "$TRABAJO/uv" || falla "no he podido descomprimir uv."
        [ -f "$TRABAJO/uv/uv-$UV_ARCH-apple-darwin/uv" ] || falla "el paquete de uv no trae el ejecutable."
        mv -f "$TRABAJO/uv/uv-$UV_ARCH-apple-darwin/uv" "$UV" && chmod 755 "$UV" || falla "no he podido instalar uv."
    fi

    # 2. el código de ese commit
    paso "descargando Tenca ${SHA%"${SHA#???????}"}…"
    descargar "$URL_CODIGO" "$TRABAJO/codigo.tar.gz" || falla "no he podido descargar el código ($URL_CODIGO)."
    mkdir "$TRABAJO/codigo" && tar -xzf "$TRABAJO/codigo.tar.gz" -C "$TRABAJO/codigo" \
        || falla "no he podido descomprimir el código."
    set -- "$TRABAJO/codigo"/*
    [ "$#" -eq 1 ] && [ -d "$1" ] || falla "el paquete del código no trae una sola carpeta."
    case ${1##*/} in
        *"$SHA") ;;
        *) falla "el paquete del código no es el del commit $SHA (trae «${1##*/}»)." ;;
    esac
    CODIGO=$1
    for f in _app/server.py mac/arranque.py mac/requirements-mac.txt; do
        [ -f "$CODIGO/$f" ] || falla "al código descargado le falta $f."
    done

    # 3. el lanzador: solo si falta o si cambia su versión o su sha256 (se comprueba antes de tocar nada)
    DESEADO="$LANZADOR_VERSION $SHA_LANZADOR"
    INSTALAR_LANZADOR=0
    if [ ! -x "$APPS/Tenca.app/Contents/MacOS/Tenca" ] \
        || [ "$(cat "$SOPORTE/lanzador.txt" 2>/dev/null)" != "$DESEADO" ]; then
        INSTALAR_LANZADOR=1
        [ -n "$ZIP_LANZADOR" ] || ZIP_LANZADOR="$CODIGO/mac/Tenca.app.zip"
        [ -f "$ZIP_LANZADOR" ] || falla "al código descargado le falta mac/Tenca.app.zip."
        [ "$(sha256_de "$ZIP_LANZADOR")" = "$SHA_LANZADOR" ] || falla "Tenca.app.zip no casa con su sha256."
        mkdir "$TRABAJO/lanzador" && ditto -x -k "$ZIP_LANZADOR" "$TRABAJO/lanzador" \
            || falla "no he podido descomprimir Tenca.app.zip."
        [ -f "$TRABAJO/lanzador/Tenca.app/Contents/Info.plist" ] \
            && [ -x "$TRABAJO/lanzador/Tenca.app/Contents/MacOS/Tenca" ] || falla "Tenca.app.zip no trae Tenca.app."
    fi

    # 4. Python 3.12 de uv (pedido con su arquitectura) y el entorno con el lock (hashes obligatorios); el entorno se
    #    rehace si no arranca o es de otra arquitectura (p. ej. migrado de un Mac Intel); la caché de uv, temporal
    PYTHON_PEDIDO="cpython-$PYTHON_VERSION-macos-$UV_ARCH-none"
    UV_PYTHON_INSTALL_DIR="$SOPORTE/python"
    UV_CACHE_DIR="$TRABAJO/cache-uv"
    UV_NO_CONFIG=1
    UV_PYTHON_DOWNLOADS=automatic
    # los certificados del Llavero de macOS (como curl, que va con SecureTransport): en un Mac con inspección TLS
    # (Zscaler, Netskope…) su raíz está ahí y no en la lista propia de uv. Existe en uv 0.13.10 (uv --help)
    UV_SYSTEM_CERTS=1
    export UV_PYTHON_INSTALL_DIR UV_CACHE_DIR UV_NO_CONFIG UV_PYTHON_DOWNLOADS UV_SYSTEM_CERTS
    # lo que el usuario tenga puesto para sus propios proyectos no vale aquí (y algunas chocan con --managed-python)
    unset UV_PYTHON UV_PYTHON_PREFERENCE UV_MANAGED_PYTHON UV_NO_MANAGED_PYTHON UV_SYSTEM_PYTHON VIRTUAL_ENV \
        UV_PROJECT_ENVIRONMENT UV_PYTHON_BIN_DIR
    paso "preparando Python ${PYTHON_VERSION}…"
    $ARCH_PREFIJO "$UV" python install --no-bin --quiet "$PYTHON_PEDIDO" \
        || falla "no he podido instalar Python $PYTHON_VERSION con uv."
    MAQUINA_PY=$($ARCH_PREFIJO "$VENV/bin/python3" -c 'import platform; print(platform.machine())' 2>/dev/null)
    if [ "$MAQUINA_PY" != "$ARCH_PYTHON" ]; then
        $ARCH_PREFIJO "$UV" venv --quiet --clear --managed-python --python "$PYTHON_PEDIDO" "$VENV" \
            || falla "no he podido crear el entorno de Python en $VENV."
        MAQUINA_PY=$($ARCH_PREFIJO "$VENV/bin/python3" -c 'import platform; print(platform.machine())' 2>/dev/null)
    fi
    [ "$MAQUINA_PY" = "$ARCH_PYTHON" ] \
        || falla "el Python del entorno es de «${MAQUINA_PY}» y este Mac es ${ARCH_PYTHON}."
    paso "instalando las dependencias (la primera vez tarda unos minutos)…"
    if ! $ARCH_PREFIJO "$UV" pip sync --quiet --require-hashes --python "$VENV/bin/python3" \
        "$CODIGO/mac/requirements-mac.txt"; then
        POR_QUE=
        [ "$MAYOR" -ge 14 ] || POR_QUE=" Alguna no tiene versión para macOS $MACOS: el lock se resuelve para macOS 14."
        falla "no he podido instalar las dependencias de Tenca.$POR_QUE"
    fi

    # 5. arranque.py y el código (_app se prepara al lado y se cambia de golpe; las reuniones no se tocan)
    cp "$CODIGO/mac/arranque.py" "$SOPORTE/.arranque.py.nuevo" \
        && mv -f "$SOPORTE/.arranque.py.nuevo" "$SOPORTE/arranque.py" || falla "no he podido copiar arranque.py."
    if [ -f "$CODIGO/mac/desinstalar.sh" ]; then
        cp "$CODIGO/mac/desinstalar.sh" "$SOPORTE/.desinstalar.sh.nuevo" \
            && mv -f "$SOPORTE/.desinstalar.sh.nuevo" "$SOPORTE/desinstalar.sh" \
            || falla "no he podido copiar desinstalar.sh."
    fi
    escribir_version "$CODIGO/_app" "$SHA" || falla "no he podido escribir _app/version.txt."
    raiz_privada "$RAIZ" || falla "no puedo crear $RAIZ o dejarla solo para tu cuenta, y ahí van tus" \
        "reuniones. $(raiz_que_hacer "$RAIZ")"
    rm -rf "${RAIZ:?}/.tenca-app-nuevo" "${RAIZ:?}/.tenca-app-viejo"
    mv "$CODIGO/_app" "$RAIZ/.tenca-app-nuevo" || falla "no he podido preparar el código en $RAIZ."
    if [ -e "$RAIZ/_app" ]; then
        mv "$RAIZ/_app" "$RAIZ/.tenca-app-viejo" || falla "no he podido apartar el código anterior."
    fi
    if ! mv "$RAIZ/.tenca-app-nuevo" "$RAIZ/_app"; then
        [ -e "$RAIZ/.tenca-app-viejo" ] && mv "$RAIZ/.tenca-app-viejo" "$RAIZ/_app"
        falla "no he podido poner el código nuevo en $RAIZ/_app."
    fi
    rm -rf "${RAIZ:?}/.tenca-app-viejo"

    # 6. el lanzador, ya comprobado en el paso 3
    HABIA_LANZADOR=0
    if [ "$INSTALAR_LANZADOR" = 1 ]; then
        mkdir -p "$APPS" || falla "no puedo crear $APPS."
        if [ -e "$APPS/Tenca.app" ]; then
            HABIA_LANZADOR=1
            mv "$APPS/Tenca.app" "$TRABAJO/Tenca.app.viejo" || falla "no he podido apartar el Tenca.app anterior."
        fi
        if ! mv "$TRABAJO/lanzador/Tenca.app" "$APPS/Tenca.app"; then
            [ "$HABIA_LANZADOR" = 1 ] && mv "$TRABAJO/Tenca.app.viejo" "$APPS/Tenca.app"
            falla "no he podido poner Tenca.app en $APPS."
        fi
        printf '%s\n' "$DESEADO" >"$SOPORTE/.lanzador.txt.nuevo" \
            && mv -f "$SOPORTE/.lanzador.txt.nuevo" "$SOPORTE/lanzador.txt" \
            || falla "no he podido escribir lanzador.txt."
    fi
    printf '%s\n' "$SHA" >"$SOPORTE/.version.txt.nuevo" \
        && mv -f "$SOPORTE/.version.txt.nuevo" "$SOPORTE/version.txt" || falla "no he podido escribir version.txt."

    # 7. arrancar al iniciar sesión (se carga después de abrir Tenca, al final). Si no se puede (hay Macs con
    #    ~/Library/LaunchAgents de root), Tenca funciona igual: se dice y se sigue
    AL_INICIAR=1
    escribir_launchagent "$APPS/Tenca.app" || AL_INICIAR=0

    limpiar
    TRABAJO=
    printf '\nTenca está instalada (versión %s).\n' "${SHA%"${SHA#???????}"}"
    printf '  La app:          ~/Applications/Tenca.app\n'
    printf '  Tus reuniones:   ~/Tenca\n'
    if [ "$SOLO_MICRO" = 1 ]; then
        printf 'La primera vez que grabes, macOS te pedirá permiso para usar el micrófono a nombre de Tenca.\n'
    else
        printf 'La primera vez que grabes, macOS te pedirá dos permisos a nombre de Tenca: el micrófono y el audio\n'
        printf 'del sistema. Acepta los dos.\n'
    fi
    if [ "$HABIA_LANZADOR" = 1 ]; then
        printf 'Esta actualización cambia el lanzador Tenca.app:\n'
        printf 'macOS te volverá a pedir los permisos de micrófono y audio del sistema.\n'
    fi
    if [ "$AL_INICIAR" = 1 ]; then
        printf 'Tenca se abrirá sola, sin ventana, al iniciar sesión (en la barra de menús). macOS lo avisa como\n'
        printf '«ítem de segundo plano añadido»: se puede apagar en Ajustes del Sistema > General > Ítems de inicio.\n'
    else
        printf 'No he podido escribir en ~/Library/LaunchAgents: Tenca no se abrirá sola al iniciar sesión.\n'
    fi
    printf 'Para actualizar, ejecuta la misma línea con el código (sha) de la versión nueva:\n'
    printf '  %s\n' "$LINEA"
    if [ -f "$SOPORTE/desinstalar.sh" ]; then
        printf 'Para desinstalarla (tus reuniones de ~/Tenca se quedan):\n'
        printf '  sh ~/Library/"Application Support"/Tenca/desinstalar.sh\n'
    fi
    if [ "${TENCA_NO_ABRIR:-}" != 1 ]; then
        open -a "$APPS/Tenca.app" || printf 'No he podido abrir Tenca: ábrela desde ~/Applications.\n'
    fi
    # después de abrirla: si el LaunchAgent se carga ahora, su `open -g -j` encuentra Tenca ya abierta
    if [ "$AL_INICIAR" = 1 ]; then
        case $(cargar_launchagent) in
            fallo) printf 'El arranque al iniciar sesión quedará activo la próxima vez que inicies sesión.\n' ;;
        esac
    fi
    return 0
}

principal "$@" </dev/null
