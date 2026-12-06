# -*- coding: utf-8 -*-
"""Comprueba que las ruedas instaladas en un entorno valen para un Mac con el suelo de macOS de Tenca (14.0).

    python mac/comprobar_ruedas.py RUTA [--suelo 14.0] [--arch arm64|x86_64] [--lock mac/requirements-mac.txt]

RUTA es un site-packages (o un directorio de `pip install --target`) o el python de un venv; con un python se le
pregunta a él dónde están sus site-packages. Para cada `*.dist-info/WHEEL` se leen sus líneas `Tag:`:

- las ruedas puras (`any`) pasan;
- una rueda nativa pasa si al menos uno de sus tags es `macosx_X_Y_<arch>` con X.Y <= el suelo y una arquitectura que
  la máquina ejecuta (la misma tabla que usa pip, `packaging.tags`): en arm64, `arm64` y `universal2`; en x86_64,
  `x86_64`, `intel`, `fat64`, `fat32`, `universal2` y `universal`. Una rueda puede declarar varios tags y el
  instalador la acepta si casa uno, por eso basta con uno;
- cualquier otra (tag de Linux o Windows, macOS más nuevo que el suelo, otra arquitectura) falla.

Con --lock comprueba además que lo instalado son exactamente las versiones del lock: ni falta nada, ni sobra nada
(salvo pip, setuptools y wheel, que trae el propio venv), ni hay una versión distinta.

Sale con 0 si todo vale, 1 si algo falla (con la lista) y 2 si la ruta no sirve. Solo usa la biblioteca estándar
(Python 3.10+): corre en la CI justo después de instalar el lock, antes de que haya nada más.
"""
import argparse
import glob
import json
import os
import platform
import re
import subprocess
import sys

# Arquitecturas de etiqueta que puede ejecutar cada máquina (packaging.tags._mac_binary_formats)
ARCH_VALIDAS = {
    "arm64": ("arm64", "universal2"),
    "x86_64": ("x86_64", "intel", "fat64", "fat32", "universal2", "universal"),
}
HERRAMIENTAS_DEL_VENV = ("pip", "setuptools", "wheel")
MAC_RE = re.compile(r"^macosx_(\d+)_(\d+)_(.+)$")
LOCK_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)")


def normalizar(nombre):
    """Nombre de paquete normalizado (PEP 503): «jaraco.classes» y «jaraco-classes» son el mismo."""
    return re.sub(r"[-_.]+", "-", nombre).lower()


def arch_de_la_maquina():
    m = platform.machine().lower()
    return "arm64" if m in ("arm64", "aarch64") else m


def suelo_a_tupla(texto):
    partes = texto.strip().split(".")
    if not 1 <= len(partes) <= 2 or not all(p.isdigit() for p in partes):
        raise ValueError(f"suelo no válido: {texto!r} (se espera algo como 14.0)")
    return int(partes[0]), int(partes[1]) if len(partes) == 2 else 0


def site_packages(ruta):
    """Los directorios donde buscar dist-info: la propia ruta si es un directorio, o los del python dado."""
    if os.path.isdir(ruta):
        return [ruta]
    if not os.path.isfile(ruta):
        raise FileNotFoundError(f"no existe: {ruta}")
    codigo = ("import json, sysconfig; p = sysconfig.get_paths(); "
              "print(json.dumps(sorted({p['purelib'], p['platlib']})))")
    out = subprocess.run([ruta, "-I", "-c", codigo], capture_output=True, text=True, timeout=60, check=True).stdout
    return [d for d in json.loads(out) if os.path.isdir(d)]


def leer_cabeceras(fichero, clave):
    """Valores de las líneas «clave: valor» de un fichero de metadatos (WHEEL o METADATA), hasta el cuerpo."""
    valores = []
    with open(fichero, encoding="utf-8", errors="replace") as f:
        for linea in f:
            if not linea.strip():
                break  # en METADATA, tras la línea en blanco viene la descripción larga
            k, _, v = linea.partition(":")
            if k.strip().lower() == clave.lower():
                valores.append(v.strip())
    return valores


def dist_infos(dirs):
    """(nombre normalizado, nombre, versión, ruta del dist-info) de cada paquete instalado en esos directorios."""
    out = []
    for d in dirs:
        for di in sorted(glob.glob(os.path.join(d, "*.dist-info"))):
            meta = os.path.join(di, "METADATA")
            nombre = version = None
            if os.path.isfile(meta):
                nombres, versiones = leer_cabeceras(meta, "Name"), leer_cabeceras(meta, "Version")
                nombre = nombres[0] if nombres else None
                version = versiones[0] if versiones else None
            if not nombre or not version:  # sin METADATA legible: del nombre del directorio («pkg-1.0.dist-info»)
                base = os.path.basename(di)[:-len(".dist-info")]
                nombre, _, version = base.rpartition("-")
            out.append((normalizar(nombre), nombre, version, di))
    return out


def tag_valido(plataforma, suelo, arch):
    """True si un tag de plataforma lo acepta un Mac con ese suelo y esa arquitectura."""
    if plataforma == "any":
        return True
    m = MAC_RE.match(plataforma)
    if not m:
        return False
    version = (int(m.group(1)), int(m.group(2)))
    return version <= suelo and m.group(3) in ARCH_VALIDAS.get(arch, (arch,))


def revisar_ruedas(paquetes, suelo, arch):
    """Lista de problemas («nombre versión: motivo») de las ruedas que no valen para esa máquina."""
    problemas = []
    for _, nombre, version, di in paquetes:
        wheel = os.path.join(di, "WHEEL")
        if not os.path.isfile(wheel):
            problemas.append(f"{nombre} {version}: sin fichero WHEEL (no se puede saber para qué plataforma es)")
            continue
        plataformas = []
        for tag in leer_cabeceras(wheel, "Tag"):
            # un tag es python-abi-plataforma; la plataforma puede venir comprimida con puntos
            plataformas.extend(tag.split("-")[-1].split("."))
        if not plataformas:
            problemas.append(f"{nombre} {version}: WHEEL sin líneas Tag")
        elif not any(tag_valido(p, suelo, arch) for p in plataformas):
            problemas.append(f"{nombre} {version}: {', '.join(sorted(set(plataformas)))} no vale para macOS "
                             f"{suelo[0]}.{suelo[1]} en {arch}")
    return problemas


def leer_lock(ruta):
    """{nombre normalizado: versión} de las líneas «paquete==versión» del lock."""
    fijadas = {}
    with open(ruta, encoding="utf-8") as f:
        for linea in f:
            m = LOCK_RE.match(linea)
            if m:
                fijadas[normalizar(m.group(1))] = m.group(2)
    return fijadas


def revisar_lock(paquetes, fijadas):
    """Problemas de que lo instalado no sea exactamente lo del lock."""
    problemas = []
    instalados = {}
    for clave, nombre, version, _ in paquetes:
        instalados[clave] = (nombre, version)
    for clave, version in sorted(fijadas.items()):
        if clave not in instalados:
            problemas.append(f"{clave}: falta (el lock fija {version})")
        elif instalados[clave][1] != version:
            problemas.append(f"{clave}: instalada {instalados[clave][1]}, el lock fija {version}")
    for clave, (nombre, version) in sorted(instalados.items()):
        if clave not in fijadas and clave not in HERRAMIENTAS_DEL_VENV:
            problemas.append(f"{nombre} {version}: instalada y no está en el lock")
    return problemas


def main(argv=None):
    ap = argparse.ArgumentParser(description="Comprueba las ruedas instaladas contra el suelo de macOS y el lock.")
    ap.add_argument("ruta", help="site-packages, directorio de --target o python de un venv")
    ap.add_argument("--suelo", default="14.0", help="versión mínima de macOS que se soporta (por defecto 14.0)")
    ap.add_argument("--arch", choices=sorted(ARCH_VALIDAS), default=None,
                    help="arquitectura de la máquina (por defecto la de esta)")
    ap.add_argument("--lock", help="lock con «paquete==versión» que tiene que coincidir con lo instalado")
    args = ap.parse_args(argv)

    try:
        suelo = suelo_a_tupla(args.suelo)
        arch = args.arch or arch_de_la_maquina()
        if arch not in ARCH_VALIDAS:
            raise ValueError(f"arquitectura desconocida: {arch} (usa --arch)")
        dirs = site_packages(args.ruta)
        paquetes = dist_infos(dirs)
        if not paquetes:
            raise FileNotFoundError(f"ningún *.dist-info en {', '.join(dirs) or args.ruta}")
        fijadas = leer_lock(args.lock) if args.lock else None
        if fijadas is not None and not fijadas:
            raise ValueError(f"el lock no tiene ninguna línea paquete==versión: {args.lock}")
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    problemas = revisar_ruedas(paquetes, suelo, arch)
    if fijadas is not None:
        problemas += revisar_lock(paquetes, fijadas)
    print(f"{len(paquetes)} paquetes en {', '.join(dirs)} · macOS {suelo[0]}.{suelo[1]} · {arch}"
          + (f" · lock {args.lock} ({len(fijadas)} fijadas)" if fijadas is not None else ""))
    if problemas:
        print(f"FALLA: {len(problemas)} problemas", file=sys.stderr)
        for p in problemas:
            print(f"  {p}", file=sys.stderr)
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
