#!/usr/bin/env python3
"""Comprueba que mac/Tenca.app.zip (el lanzador congelado) es el que toca:

    python3 mac/comprobar_app.py mac/Tenca.app.zip [--instalar mac/instalar.sh] [--fuentes mac]

- su sha256 es el LANZADOR_SHA256 de mac/instalar.sh (64 ceros = aún no se ha construido en la CI);
- el Info.plist y el Tenca.icns de dentro son byte a byte los de mac/;
- CFBundleVersion y CFBundleShortVersionString son LANZADOR_VERSION;
- el binario lleva la cadena «TencaLanzador <LANZADOR_VERSION> fuente <FUENTE_SHA>», con el FUENTE_SHA de las fuentes
  actuales (sha256 de la concatenación de lanzador/main.m, Info.plist y Tenca.icns, en ese orden, igual que
  mac/construir_app.sh). Si no casa, alguien cambió una fuente sin reconstruir el zip;
- solo en macOS: extraído con ditto, el binario es arm64 + x86_64, la firma es válida (codesign --verify --strict), es
  ad-hoc, sin el modo reforzado y con el identificador io.github.bastegman.tenca.

Por qué tanto: con firma ad-hoc, macOS ata los permisos de micrófono y de audio del sistema al cdhash del bundle. Un
zip reconstruido sin querer (otro compilador, otra fuente) es otra app para macOS y el usuario tendría que volver a
dar los permisos. Solo biblioteca estándar. Sale con 0 si todo casa y con 1 si no, diciendo qué falla.
"""
import argparse
import hashlib
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

MAC = os.path.dirname(os.path.abspath(__file__))
IDENTIFICADOR = "io.github.bastegman.tenca"
ARQUITECTURAS = {"arm64", "x86_64"}
CEROS = "0" * 64
FUENTES = ("lanzador/main.m", "Info.plist", "Tenca.icns")  # orden fijo: el mismo que mac/construir_app.sh
EN_ZIP = {"plist": "Tenca.app/Contents/Info.plist", "icns": "Tenca.app/Contents/Resources/Tenca.icns",
          "binario": "Tenca.app/Contents/MacOS/Tenca"}
CADENA = re.compile(rb"TencaLanzador ([0-9A-Za-z._-]+) fuente ([0-9a-f]{64})")
RECONSTRUIR = ("main.m, Info.plist o Tenca.icns han cambiado sin reconstruir el zip: reconstruye en la CI, sube "
               "LANZADOR_VERSION y avisa de que macOS volverá a pedir los permisos")


def sha256_fichero(ruta):
    h = hashlib.sha256()
    with open(ruta, "rb") as f:
        for trozo in iter(lambda: f.read(1 << 20), b""):
            h.update(trozo)
    return h.hexdigest()


def fuente_sha(fuentes=MAC):
    """sha256 de main.m + Info.plist + Tenca.icns concatenados (lo que construir_app.sh mete en el binario)."""
    h = hashlib.sha256()
    for rel in FUENTES:
        with open(os.path.join(fuentes, *rel.split("/")), "rb") as f:
            h.update(f.read())
    return h.hexdigest()


def leer_instalar(ruta):
    """(LANZADOR_VERSION, LANZADOR_SHA256) de las dos líneas exactas de instalar.sh."""
    with open(ruta, encoding="utf-8") as f:
        texto = f.read()
    version = re.search(r"^LANZADOR_VERSION=([0-9A-Za-z._-]+)$", texto, re.M)
    sha = re.search(r"^LANZADOR_SHA256=([0-9a-f]{64})$", texto, re.M)
    if not version or not sha:
        raise ValueError(f"{ruta} no tiene las líneas LANZADOR_VERSION=… y LANZADOR_SHA256=<64 hex>")
    return version.group(1), sha.group(1)


def _orden(args, timeout=60):
    r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    return r.returncode, (r.stdout + r.stderr).strip()


def comprobar_firma(zip_path):
    """Lo que solo se puede mirar en macOS, sobre el zip extraído con ditto: [errores]."""
    errores = []
    tmp = tempfile.mkdtemp(prefix="tenca-app-")
    try:
        rc, salida = _orden(["ditto", "-x", "-k", zip_path, tmp])
        app = os.path.join(tmp, "Tenca.app")
        if rc != 0 or not os.path.isdir(app):
            return [f"ditto no pudo extraer el zip: {salida}"]
        rc, salida = _orden(["lipo", "-archs", os.path.join(app, "Contents", "MacOS", "Tenca")])
        if rc != 0 or set(salida.split()) != ARQUITECTURAS:
            errores.append(f"el binario no es arm64 + x86_64 (lipo -archs: {salida!r})")
        rc, salida = _orden(["codesign", "--verify", "--strict", "--verbose=2", app])
        if rc != 0:
            errores.append(f"la firma no es válida (codesign --verify --strict): {salida}")
        for arq in sorted(ARQUITECTURAS):
            rc, salida = _orden(["codesign", "-dv", "--arch", arq, app])
            if "Signature=adhoc" not in salida.splitlines():
                errores.append(f"{arq}: la firma no es ad-hoc")
            flags = re.search(r"^CodeDirectory .*flags=(\S+)", salida, re.M)
            if not flags or "runtime" in flags.group(1):
                errores.append(f"{arq}: la firma lleva el modo reforzado o no se lee ({flags and flags.group(1)})")
            if f"Identifier={IDENTIFICADOR}" not in salida.splitlines():
                errores.append(f"{arq}: el identificador de la firma no es {IDENTIFICADOR}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return errores


def comprobar(zip_path, instalar=None, fuentes=MAC, firma=None):
    """[errores] (vacía = todo casa). `firma`: mirar también la firma con las herramientas de macOS (por defecto,
    solo en macOS)."""
    instalar = instalar or os.path.join(fuentes, "instalar.sh")
    firma = sys.platform == "darwin" if firma is None else firma
    try:
        version, sha_fijado = leer_instalar(instalar)
    except (OSError, ValueError) as e:
        return [f"no se puede leer instalar.sh: {e}"]
    if sha_fijado == CEROS:
        return ["LANZADOR_SHA256 son 64 ceros: falta construir el zip en la CI (job app de .github/workflows/mac.yml) "
                "y commitearlo"]
    if not os.path.isfile(zip_path):
        return [f"no existe {zip_path}"]
    errores = []
    sha_zip = sha256_fichero(zip_path)
    if sha_zip != sha_fijado:
        errores.append(f"el sha256 del zip es {sha_zip} y instalar.sh fija {sha_fijado}")
    try:
        with zipfile.ZipFile(zip_path) as z:
            nombres = set(z.namelist())
            dentro = {k: z.read(v) for k, v in EN_ZIP.items() if v in nombres}
    except (zipfile.BadZipFile, OSError) as e:
        return errores + [f"el zip no se puede leer: {e}"]
    for clave, rel in EN_ZIP.items():
        if clave not in dentro:
            errores.append(f"falta {rel} en el zip")
    with open(os.path.join(fuentes, "Info.plist"), "rb") as f:
        plist = f.read()
    with open(os.path.join(fuentes, "Tenca.icns"), "rb") as f:
        icns = f.read()
    if "plist" in dentro and dentro["plist"] != plist:
        errores.append("el Info.plist del zip no es byte a byte mac/Info.plist: " + RECONSTRUIR)
    if "icns" in dentro and dentro["icns"] != icns:
        errores.append("el Tenca.icns del zip no es mac/Tenca.icns: " + RECONSTRUIR)
    try:
        datos = plistlib.loads(plist)
    except Exception as e:  # plistlib lanza varias clases según el formato
        datos = {}
        errores.append(f"mac/Info.plist no se puede leer: {e}")
    for clave in ("CFBundleVersion", "CFBundleShortVersionString"):
        if datos and datos.get(clave) != version:
            errores.append(f"{clave} = {datos.get(clave)!r} en mac/Info.plist y LANZADOR_VERSION = {version!r}")
    if "binario" in dentro:
        cadenas = set(CADENA.findall(dentro["binario"]))
        esperada = (version.encode(), fuente_sha(fuentes).encode())
        if not cadenas:
            errores.append("el binario no lleva la cadena «TencaLanzador <versión> fuente <sha>»")
        elif cadenas != {esperada}:
            vistas = ", ".join(f"{v.decode()} fuente {s.decode()[:12]}…" for v, s in sorted(cadenas))
            if {v for v, _ in cadenas} != {esperada[0]}:
                errores.append(f"el binario es la versión {vistas} y LANZADOR_VERSION = {version}")
            if {s for _, s in cadenas} != {esperada[1]}:
                errores.append(f"el binario salió de otras fuentes ({vistas}): " + RECONSTRUIR)
    if firma and not errores:
        errores += comprobar_firma(zip_path)
    return errores


def main(argv=None):
    p = argparse.ArgumentParser(description="Comprueba el zip congelado de Tenca.app contra instalar.sh y las fuentes.")
    p.add_argument("zip")
    p.add_argument("--instalar", help="instalar.sh con LANZADOR_VERSION y LANZADOR_SHA256 (por defecto, "
                                      "mac/instalar.sh)")
    p.add_argument("--fuentes", default=MAC, help="carpeta con lanzador/main.m, Info.plist y Tenca.icns (mac/)")
    a = p.parse_args(argv)
    errores = comprobar(a.zip, a.instalar, a.fuentes)
    if errores:
        print(f"{a.zip}: NO casa", file=sys.stderr)
        for e in errores:
            print(f"  - {e}", file=sys.stderr)
        return 1
    print(f"{a.zip}: OK (sha256 {sha256_fichero(a.zip)}, fuente {fuente_sha(a.fuentes)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
