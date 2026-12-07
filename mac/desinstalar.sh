#!/bin/sh
# Desinstalador de Tenca para macOS: deshace lo que pone mac/instalar.sh, sin tocar nunca las reuniones.
#
#   sh ~/Library/"Application Support"/Tenca/desinstalar.sh [--borrar-datos]
#
# Quita, todo dentro de la carpeta de usuario y sin pedir contraseña:
#   ~/Library/LaunchAgents/io.github.bastegman.tenca.plist   el arranque al iniciar sesión (antes, lo descarga de
#                                                            launchctl si está cargado)
#   ~/Applications/Tenca.app                                 el lanzador
#   ~/Library/Application Support/Tenca/                     uv, Python, el entorno, arranque.py, este script…; su
#                                                            carpeta datos/ (ajustes, claves, huellas de voz,
#                                                            registros) se queda, como en Windows, salvo con
#                                                            --borrar-datos
#   ~/Library/Logs/Tenca/                                    los registros del arranque
#   ~/Tenca/_app                                             el código
# Deja ~/Tenca con tus reuniones, transcripciones y notas (si no queda nada más dentro, también desaparece la carpeta
# vacía). La clave de los datos cifrados sigue en el Llavero (servicio «Tenca»): sin datos/ no sirve para nada, y
# borrarla desde aquí haría que macOS preguntara. Con --borrar-datos, además, los permisos de privacidad de Tenca
# (micrófono y audio del sistema), solo los de su identificador (tccutil reset <servicio> io.github.bastegman.tenca,
# nunca los de otras apps); sin él, se quedan y la salida dice dónde quitarlos.
#
# Ganchos de prueba (variables de entorno):
#   TENCA_SIN_LAUNCHCTL=1  no llama a launchctl (no mira si el LaunchAgent está cargado ni lo descarga)
#   TENCA_TCCUTIL=ruta     el tccutil que se llama (uno de mentira en los tests: nunca los permisos de verdad)
#
# Todo va dentro de principal(), que se llama en la última línea: el script se borra a sí mismo (está en la carpeta
# de soporte) y sh ya lo ha leído entero antes de empezar.

ETIQUETA=io.github.bastegman.tenca

falla() {
    printf '\nTenca: %s\n' "$*" >&2
    printf 'No se ha completado la desinstalación. Puedes volver a ejecutarla.\n' >&2
    exit 1
}

paso() {
    printf 'Tenca: %s\n' "$*"
}

quitar() {  # RUTA: la borra si existe; si no puede, lo apunta en FALLOS
    if [ -e "$1" ] || [ -L "$1" ]; then
        chmod -R u+w "$1" 2>/dev/null
        rm -rf "${1:?}" 2>/dev/null
        if [ -e "$1" ] || [ -L "$1" ]; then
            FALLOS="$FALLOS
  $1"
        fi
    fi
}

descargar_launchagent() {
    [ "${TENCA_SIN_LAUNCHCTL:-}" = 1 ] && return 0
    DOMINIO="gui/$(id -u)"
    if launchctl print "$DOMINIO/$ETIQUETA" >/dev/null 2>&1; then
        launchctl bootout "$DOMINIO/$ETIQUETA" >/dev/null 2>&1 \
            || printf 'Tenca: no he podido descargar el arranque al iniciar sesión (se irá al cerrar sesión).\n'
    fi
}

olvidar_permisos() {  # con --borrar-datos: los de Tenca y solo los suyos; PERMISOS = cuántos se han quitado
    PERMISOS=0
    for SERVICIO in Microphone AudioCapture; do
        "${TENCA_TCCUTIL:-tccutil}" reset "$SERVICIO" "$ETIQUETA" >/dev/null 2>&1 && PERMISOS=$((PERMISOS + 1))
    done
}

principal() {
    PATH=/usr/bin:/bin:/usr/sbin:/sbin
    export PATH

    BORRAR_DATOS=0
    for ARG in "$@"; do
        case $ARG in
            --borrar-datos) BORRAR_DATOS=1 ;;
            *) falla "no conozco la opción «${ARG}» (solo --borrar-datos)." ;;
        esac
    done
    if [ "$(uname -s)" != Darwin ]; then
        falla "este desinstalador es para macOS."
    fi
    if [ "$(id -u)" = 0 ]; then
        falla "no lo ejecutes como administrador (root): Tenca está en tu carpeta de usuario."
    fi
    if [ -z "${HOME:-}" ] || [ ! -d "$HOME" ]; then
        falla "no encuentro tu carpeta de usuario (HOME)."
    fi
    if pgrep -x -U "$(id -u)" Tenca >/dev/null 2>&1; then
        falla "Tenca está abierta. Ciérrala (en la barra de menús, su icono > Salir de Tenca) y vuelve a ejecutar" \
            "la desinstalación."
    fi

    SOPORTE="$HOME/Library/Application Support/Tenca"
    RAIZ="$HOME/Tenca"
    FALLOS=

    paso "quitando el arranque al iniciar sesión…"
    descargar_launchagent
    quitar "$HOME/Library/LaunchAgents/$ETIQUETA.plist"

    if [ "$BORRAR_DATOS" = 1 ]; then  # antes de quitar la app: tccutil busca el identificador entre las apps
        paso "quitando los permisos de micrófono y de audio del sistema de Tenca…"
        olvidar_permisos
    fi

    paso "quitando la app…"
    quitar "$HOME/Applications/Tenca.app"
    quitar "$HOME/Library/Logs/Tenca"
    if [ -d "$SOPORTE" ]; then
        if [ "$BORRAR_DATOS" = 1 ]; then
            quitar "$SOPORTE"
        else
            for f in "$SOPORTE"/* "$SOPORTE"/.[!.]*; do
                case ${f##*/} in
                    datos | '*' | '.[!.]*') ;;
                    *) quitar "$f" ;;
                esac
            done
            rmdir "$SOPORTE" 2>/dev/null
        fi
    fi

    paso "quitando el código (tus reuniones se quedan)…"
    quitar "$RAIZ/_app"
    quitar "$RAIZ/.tenca-app-nuevo"
    quitar "$RAIZ/.tenca-app-viejo"
    rmdir "$RAIZ" 2>/dev/null  # solo si ya no queda nada: nunca se borra una reunión

    if [ -n "$FALLOS" ]; then
        printf '\nNo he podido quitar:%s\n' "$FALLOS" >&2
        printf 'Tus reuniones siguen en ~/Tenca. Cierra Tenca y vuelve a ejecutar la desinstalación.\n' >&2
        exit 1
    fi
    printf '\nTenca se ha desinstalado.\n'
    if [ -d "$RAIZ" ]; then
        printf 'Tus reuniones, transcripciones y notas siguen en ~/Tenca: no se han tocado.\n'
    fi
    if [ "$BORRAR_DATOS" = 1 ]; then
        printf 'También se han borrado tus ajustes, claves y huellas de voz.\n'
        if [ "$PERMISOS" = 2 ]; then
            printf 'Y los permisos de micrófono y de audio del sistema de Tenca: si la vuelves a instalar, macOS los\n'
            printf 'volverá a pedir.\n'
        else
            printf 'Los permisos de micrófono y de audio del sistema de Tenca no se han podido quitar desde aquí:\n'
            printf 'están en Ajustes del Sistema > Privacidad y seguridad (Micrófono, y Grabación de pantalla y\n'
            printf 'audio del sistema).\n'
        fi
    else
        if [ -d "$SOPORTE/datos" ]; then
            printf 'Tus ajustes, claves y huellas de voz se quedan en ~/Library/Application Support/Tenca/datos\n'
            printf '(para borrarlos también: la misma orden con --borrar-datos).\n'
        fi
        printf 'Los permisos de micrófono y de audio del sistema de Tenca se quedan en Ajustes del Sistema >\n'
        printf 'Privacidad y seguridad (con --borrar-datos también se quitan).\n'
    fi
    return 0
}

principal "$@" </dev/null
