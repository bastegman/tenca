# -*- coding: utf-8 -*-
"""Instalador de una línea para macOS (mac/instalar.sh) y arranque en Python (mac/arranque.py).

- Estático (Linux, Windows y Mac): las dos líneas LANZADOR_* que lee mac/comprobar_app.py, uv fijado con sus dos
  sha256, nada de herramientas que pidan contraseña, quiten la cuarentena o compilen o firmen, nada escrito fuera del
  HOME, sh POSIX (`sh -n` y `dash -n` si están) y la llamada final que protege de una descarga cortada.
- Las salidas tempranas del instalador (sha inválido, macOS viejo, avisos de 13 y 14.0-14.3, ganchos mal puestos), con
  un HOME temporal que tiene que quedar vacío: sin red.
- arranque.py con un HOME temporal: el entorno, SIGUSR1 ignorada, la salida 3 sin server.py y el execv (con un doble
  y, en POSIX, de verdad: mismo PID y la señal sigue ignorada en el servidor).
- Solo en macOS y con TENCA_PRUEBA_INSTALAR=1: la instalación real (descarga uv y Python) con HOME en un temporal, el
  código desde un tar local con la carpeta nombrada como la de codeload y un Tenca.app falso; luego una actualización,
  un cambio de lanzador, dos fallos que no deben tocar nada y la desinstalación (sin launchctl de verdad).
- El LaunchAgent y la version.txt de _app (funciones de instalar.sh sueltas, con un HOME temporal y un launchctl falso
  en el PATH) y mac/desinstalar.sh con un HOME temporal montado a mano (en macOS): nunca el launchctl de verdad.
"""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import plistlib
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest import mock

# Sin importar support: estos tests no necesitan el servidor y así no cargan _app/
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAC = os.path.join(REPO, "mac")
INSTALAR = os.path.join(MAC, "instalar.sh")
DESINSTALAR = os.path.join(MAC, "desinstalar.sh")
ETIQUETA = "io.github.bastegman.tenca"
ARRANQUE = os.path.join(MAC, "arranque.py")
UV_SHA = {"aarch64": "e419bf07533bdbf48795fc793601c834dd79db57a8c49ce8e25cfe3a8639958d",
          "x86_64": "153e03197588204c04fc4c81cc4bafbfa4280222a385e4ee36a87aeec0ae63b4"}
POSIX = os.name == "posix"
MAC_OS = sys.platform == "darwin"
SHA_A = "0123456789abcdef0123456789abcdef01234567"
SHA_B = "89abcdef0123456789abcdef0123456789abcdef"


def leer(ruta):
    with open(ruta, encoding="utf-8") as f:
        return f.read()


def lineas_de_codigo(texto):
    """Las líneas del script sin los comentarios de línea entera (la cabecera habla de lo que NO hace)."""
    return [ln for ln in texto.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]


def cargar_arranque():
    spec = importlib.util.spec_from_file_location("tenca_arranque_mac", ARRANQUE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sha256(ruta):
    h = hashlib.sha256()
    with open(ruta, "rb") as f:
        for trozo in iter(lambda: f.read(1 << 20), b""):
            h.update(trozo)
    return h.hexdigest()


def borrar(ruta):
    def forzar(func, path, _exc):
        with contextlib.suppress(OSError):
            os.chmod(path, stat.S_IRWXU)
            func(path)
    shutil.rmtree(ruta, onerror=forzar)


class InstalarEstaticoTests(unittest.TestCase):
    def setUp(self):
        self.texto = leer(INSTALAR)
        self.codigo = "\n".join(lineas_de_codigo(self.texto))

    def test_lineas_del_lanzador(self):
        self.assertEqual(re.findall(r"^LANZADOR_VERSION=.*$", self.texto, re.M), ["LANZADOR_VERSION=1"])
        shas = re.findall(r"^LANZADOR_SHA256=.*$", self.texto, re.M)
        self.assertEqual(len(shas), 1, shas)
        self.assertRegex(shas[0], r"^LANZADOR_SHA256=[0-9a-f]{64}$")

    def test_uv_fijado_con_sus_dos_sha256(self):
        self.assertIn("\nUV_VERSION=0.13.10\n", self.texto)
        self.assertIn(f"\nUV_SHA256_AARCH64={UV_SHA['aarch64']}\n", self.texto)
        self.assertIn(f"\nUV_SHA256_X86_64={UV_SHA['x86_64']}\n", self.texto)
        self.assertIn("https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$UV_ARCH-apple-darwin.tar.gz",
                      self.texto)
        self.assertIn("\nPYTHON_VERSION=3.12\n", self.texto)

    def test_codigo_del_commit_y_lock_con_hashes(self):
        self.assertIn('"https://codeload.github.com/bastegman/tenca/tar.gz/$SHA"', self.texto)
        self.assertIn("curl -fsSL https://raw.githubusercontent.com/bastegman/tenca/<sha>/mac/instalar.sh "
                      "| sh -s -- <sha>", self.texto)
        self.assertRegex(self.codigo, r"pip sync [^\n]*--require-hashes")
        self.assertIn('"$CODIGO/mac/requirements-mac.txt"', self.codigo)
        self.assertIn('UV_PYTHON_INSTALL_DIR="$SOPORTE/python"', self.codigo)
        self.assertIn('UV_CACHE_DIR="$TRABAJO/cache-uv"', self.codigo)
        self.assertIn('ditto -x -k "$ZIP_LANZADOR"', self.codigo)
        self.assertIn('open -a "$APPS/Tenca.app"', self.codigo)
        for gancho in ("TENCA_TARBALL_URL", "TENCA_LANZADOR_ZIP", "TENCA_LANZADOR_SHA256", "TENCA_NO_ABRIR"):
            self.assertIn(gancho, self.texto.split("LANZADOR_VERSION=1")[0], f"{gancho} sin documentar en la cabecera")

    def test_sin_herramientas_que_pidan_permisos_compilen_o_firmen(self):
        for palabra in ("sudo", "xattr", "codesign", "clang", "gcc", "cc", "xcrun", "swiftc", "spctl", "osascript",
                        "installer"):
            self.assertNotRegex(self.codigo, rf"(?<![\w.-]){palabra}(?![\w.-])", palabra)

    def test_launchctl_solo_mira_y_carga_y_con_su_gancho(self):
        """launchctl solo para mirar si el LaunchAgent está cargado y cargarlo (nunca load/unload/kickstart ni otro
        dominio que el gui del usuario), dentro de cargar_launchagent, que con TENCA_SIN_LAUNCHCTL=1 no lo llama."""
        usos = re.findall(r"(?<![\w.-])launchctl(?![\w.-])[^\n]*", self.codigo)
        self.assertEqual(len(usos), 2, usos)
        self.assertTrue(usos[0].startswith('launchctl print "$DOMINIO/$ETIQUETA"'), usos)
        self.assertTrue(usos[1].startswith('launchctl bootstrap "$DOMINIO" "$HOME/Library/LaunchAgents/'), usos)
        funcion = self.codigo[self.codigo.index("cargar_launchagent() {"):]
        funcion = funcion[:funcion.index("\n}")]
        self.assertIn('DOMINIO="gui/$(id -u)"', funcion)
        self.assertLess(funcion.index("TENCA_SIN_LAUNCHCTL"), funcion.index("launchctl print"))
        self.assertIn("TENCA_SIN_LAUNCHCTL", self.texto.split("LANZADOR_VERSION=1")[0])
        # se carga después del open final: si su RunAtLoad abre Tenca, la encuentra ya abierta (reabrir)
        principal = self.codigo[self.codigo.index("principal() {"):]
        self.assertLess(principal.index('open -a "$APPS/Tenca.app"'), principal.index("$(cargar_launchagent)"))
        self.assertLess(principal.index('escribir_launchagent "$APPS/Tenca.app"'), principal.index("limpiar\n"))
        self.assertIn("ítem de segundo", self.texto[self.texto.index("principal() {"):])

    def test_no_escribe_fuera_del_home(self):
        raices = r"(Applications|Library|System|Users|Volumes|usr/local|opt|private|tmp|var|etc|cores)"
        self.assertEqual(re.findall(r"(?<![\w}\"$~])/" + raices + r"\b", self.codigo), [])
        self.assertNotIn("TMPDIR", self.codigo)
        for llamada in re.findall(r"mktemp[^\n]*", self.codigo):
            self.assertIn('"$SOPORTE/', llamada)
        for destino in ("$HOME/Library/Application Support/Tenca", "$HOME/Tenca", "$HOME/Applications"):
            self.assertIn(destino, self.codigo)

    def test_sh_posix(self):
        prohibido = [r"\[\[", r"\bfunction\b", r"\blocal\b", r"\$'", r"echo -e", r"\bsource\b", r"<<<", r"pipefail",
                     r"\$\{\w+//", r"\[ [^]]*==", r"\b\w+=\(", r"\$RANDOM", r"\bdeclare\b", r"&>", r"\breadarray\b"]
        for patron in prohibido:
            self.assertEqual(re.findall(patron, self.codigo), [], patron)
        # el sh de macOS (bash 3.2) con locale UTF-8 toma un byte no ASCII pegado a $VAR como parte del nombre
        self.assertEqual(re.findall(r"\$[A-Za-z_]\w*[^\x00-\x7f]", self.codigo, re.A), [])
        self.assertTrue(self.texto.startswith("#!/bin/sh\n"))

    def test_sh_n(self):
        conchas = [c for c in ("sh", "dash") if shutil.which(c)] if POSIX else []
        if not conchas:
            self.skipTest("sin sh")
        for concha in conchas:
            r = subprocess.run([shutil.which(concha), "-n", INSTALAR], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, f"{concha} -n: {r.stderr}")

    def test_todo_dentro_de_principal(self):
        """Una descarga cortada no ejecuta nada: la única orden de nivel superior es la llamada final."""
        ultima = [ln for ln in self.texto.splitlines() if ln.strip()][-1]
        self.assertEqual(ultima, 'principal "$@" </dev/null')
        fuera = [ln for ln in lineas_de_codigo(self.texto) if not ln.startswith((" ", "}"))]
        permitidas = re.compile(r"""^(\w+\(\) \{.*|[A-Z0-9_]+=('[^']*'|\S*)|principal "\$@" </dev/null)$""")
        self.assertEqual([ln for ln in fuera if not permitidas.match(ln)], [])

    def test_arranque_py_y_scripts_sin_lineas_largas(self):
        for ruta in (INSTALAR, DESINSTALAR, os.path.join(MAC, "probar_instalar.sh")):
            if os.path.exists(ruta):
                largas = [n for n, ln in enumerate(leer(ruta).splitlines(), 1) if len(ln) > 120]
                self.assertEqual(largas, [], ruta)


class ProbarInstalarTests(unittest.TestCase):
    """mac/probar_instalar.sh: la prueba de punta a punta de la CI (instala en el HOME real: fuera de la CI, nada)."""
    RUTA = os.path.join(MAC, "probar_instalar.sh")

    def test_procesos_sin_la_linea_de_argumentos(self):
        codigo = "\n".join(lineas_de_codigo(leer(self.RUTA)))
        for llamada in re.findall(r"(?<![\w-])ps [^\n|)]*", codigo):
            self.assertIn("-o pid=,ppid=,comm=", llamada)
        self.assertEqual(re.findall(r"pgrep -[a-zA-Z]*[fla]", codigo), [])
        self.assertIn('osascript -e \'quit app "Tenca"\'', codigo)
        self.assertIn('codesign --verify', codigo)
        self.assertIn('mac/comprobar_ruedas.py', codigo)
        self.assertIn('mac/construir_app.sh', codigo)

    @unittest.skipUnless(POSIX and shutil.which("bash"), "hace falta bash")
    def test_fuera_de_la_ci_no_hace_nada(self):
        bash = shutil.which("bash")
        self.assertEqual(subprocess.run([bash, "-n", self.RUTA], capture_output=True).returncode, 0)
        env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_ACTIONS", "GITHUB_SHA", "RUNNER_TEMP")}
        r = subprocess.run([bash, self.RUTA], env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("solo corre en la CI", r.stderr)
        self.assertEqual(r.stdout, "")


@unittest.skipUnless(POSIX and shutil.which("sh"), "hace falta sh")
class InstalarSalidasTempranasTests(unittest.TestCase):
    """Fallos que el instalador detecta antes de escribir nada: el HOME temporal tiene que quedar vacío."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="tenca-home-")
        self.addCleanup(borrar, self.home)

    def correr(self, *args, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TENCA_", "UV_"))}
        env.update(HOME=self.home, TENCA_NO_ABRIR="1", **extra)
        r = subprocess.run(["sh", INSTALAR, *args], env=env, capture_output=True, text=True, encoding="utf-8",
                           timeout=60)
        self.assertEqual(os.listdir(self.home), [], "ha escrito en el HOME antes de fallar")
        return r

    def test_sha_invalido(self):
        for args in ((), ("abc",), (SHA_A.upper(),), (SHA_A + "0",), (SHA_A[:-1],), (SHA_A[:-1] + "g",)):
            r = self.correr(*args)
            self.assertEqual(r.returncode, 1, args)
            self.assertIn("40 caracteres hexadecimales", r.stderr, args)
            self.assertIn("No se ha completado la instalación", r.stderr)

    @unittest.skipIf(MAC_OS, "solo fuera de macOS")
    def test_solo_macos(self):
        r = self.correr(SHA_A)
        self.assertEqual(r.returncode, 1)
        self.assertIn("es para macOS", r.stderr)

    @unittest.skipUnless(MAC_OS, "solo en macOS")
    def test_macos_viejo_y_avisos(self):
        # TENCA_LANZADOR_SHA256 sin zip para justo después de los avisos de versión: sin red ni nada escrito
        casos = {"12.7.6": (False, "macOS 14 o posterior"), "11.0": (False, "macOS 14 o posterior"),
                 "13.6": (False, "macOS 14 o posterior"), "14.0": (True, "solo vale junto a"),
                 "14.3.1": (True, "solo vale junto a"), "14.4": (False, "solo vale junto a"),
                 "15.7.2": (False, "solo vale junto a"), "26": (False, "solo vale junto a"),
                 "x.y": (False, "no sé qué versión")}
        for version, (solo_micro, error) in casos.items():
            r = self.correr(SHA_A, TENCA_PRUEBA_MACOS=version, TENCA_LANZADOR_SHA256="f" * 64)
            self.assertEqual(r.returncode, 1, version)
            self.assertIn(error, r.stderr, version)
            self.assertEqual("Tenca grabará solo el micrófono" in r.stdout, solo_micro, (version, r.stdout))

    @unittest.skipUnless(MAC_OS, "solo en macOS")
    def test_ganchos_del_lanzador_mal_puestos(self):
        r = self.correr(SHA_A, TENCA_LANZADOR_ZIP="/no/existe.zip")
        self.assertIn("TENCA_LANZADOR_SHA256 (64 hexadecimales)", r.stderr)
        r = self.correr(SHA_A, TENCA_LANZADOR_ZIP=os.path.join(self.home, "no.zip"), TENCA_LANZADOR_SHA256="a" * 64)
        self.assertIn("no existe TENCA_LANZADOR_ZIP", r.stderr)

    @unittest.skipUnless(MAC_OS, "solo en macOS")
    def test_sin_lanzador_construido_no_instala(self):
        if not re.search(r"^LANZADOR_SHA256=0{64}$", leer(INSTALAR), re.M):
            self.skipTest("el lanzador ya tiene su sha256 fijado")
        r = self.correr(SHA_A)
        self.assertEqual(r.returncode, 1)
        self.assertIn("aún no trae el lanzador Tenca.app construido", r.stderr)


class ArranqueTests(unittest.TestCase):
    def setUp(self):
        self.mod = cargar_arranque()
        umask = os.umask(0o022)  # el de launchd; main() pone 077 en este proceso: al acabar, el de antes
        self.addCleanup(os.umask, umask)
        self.home = tempfile.mkdtemp(prefix="tenca-arranque-")
        self.addCleanup(borrar, self.home)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        if hasattr(signal, "SIGUSR1"):
            previa = signal.getsignal(signal.SIGUSR1)
            self.addCleanup(signal.signal, signal.SIGUSR1, previa)
            signal.signal(signal.SIGUSR1, signal.SIG_DFL)
        entorno = mock.patch.dict(os.environ, {"HOME": self.home, "USERPROFILE": self.home,
                                               "PATH": os.pathsep.join(["/usr/bin", "/bin"])})
        entorno.start()
        self.addCleanup(entorno.stop)
        os.environ.pop("PYTHONUTF8", None)
        os.environ.pop("PYTHONIOENCODING", None)
        self.app = os.path.join(self.home, "Tenca", "_app")
        self.server = os.path.join(self.app, "server.py")
        self.log = os.path.join(self.home, "Library", "Logs", "Tenca", "arranque.log")

    def poner_server(self, texto="print('hola')\n"):
        os.makedirs(self.app, exist_ok=True)
        with open(self.server, "w", encoding="utf-8") as f:
            f.write(texto)

    def test_sin_server_sale_con_3_y_lo_apunta(self):
        with mock.patch.object(self.mod.os, "execv") as execv, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.mod.main([]), 3)
        execv.assert_not_called()
        texto = leer(self.log)
        self.assertIn("falta " + self.server, texto)
        self.assertIn("instalada del todo", texto)
        if hasattr(signal, "SIGUSR1"):
            self.assertEqual(signal.getsignal(signal.SIGUSR1), signal.SIG_IGN)

    def test_exec_del_servidor_con_su_entorno(self):
        self.poner_server()
        visto = {}

        class Exec(Exception):
            pass

        def execv(ruta, args):
            visto.update(ruta=ruta, args=list(args), cwd=os.getcwd(), env=dict(os.environ))
            visto["umask"] = os.umask(0o077)
            if hasattr(signal, "SIGUSR1"):
                visto["usr1"] = signal.getsignal(signal.SIGUSR1)
            raise Exec

        with mock.patch.object(self.mod.os, "execv", side_effect=execv), mock.patch.object(
                self.mod.sys, "argv", ["arranque.py", "--port", "9", "--no-browser"]):
            with self.assertRaises(Exec):
                self.mod.main()
        self.assertEqual(visto["ruta"], sys.executable)
        self.assertEqual(visto["args"], [sys.executable, "-u", self.server, "--port", "9", "--no-browser"])
        self.assertEqual(os.path.realpath(visto["cwd"]), os.path.realpath(self.app))
        env = visto["env"]
        self.assertEqual((env["PYTHONUTF8"], env["PYTHONIOENCODING"]), ("1", "utf-8"))
        extras = [os.path.join(self.home, ".local", "bin"), "/opt/homebrew/bin", "/usr/local/bin"]
        self.assertEqual(env["PATH"].split(os.pathsep), ["/usr/bin", "/bin", *extras])
        if hasattr(signal, "SIGUSR1"):
            self.assertEqual(visto["usr1"], signal.SIG_IGN)
        self.assertFalse(os.path.exists(self.log))
        # lo que escriban el servidor y sus hijos (reuniones, audios, notas), solo para esta cuenta (en Windows,
        # os.umask no lleva los permisos de grupo y otros: allí no se mira)
        if POSIX:
            self.assertEqual(visto["umask"], 0o077)

    def test_path_sin_repetir_y_vacio(self):
        env = {"PATH": os.pathsep.join(["/usr/local/bin", "/usr/bin"])}
        self.mod.preparar_entorno(env)
        partes = env["PATH"].split(os.pathsep)
        self.assertEqual(partes[:2], ["/usr/local/bin", "/usr/bin"])
        self.assertEqual(partes.count("/usr/local/bin"), 1)
        self.assertEqual(partes[-2:], [os.path.join(self.home, ".local", "bin"), "/opt/homebrew/bin"])
        env = {}
        self.mod.preparar_entorno(env)
        self.assertEqual(env["PATH"].split(os.pathsep)[:4], ["/usr/bin", "/bin", "/usr/sbin", "/sbin"])

    @unittest.skipUnless(POSIX, "execv de verdad solo en POSIX")
    def test_exec_de_verdad_mismo_pid_y_senal_ignorada(self):
        self.poner_server(
            "import json, os, signal, sys\n"
            "print(json.dumps({'argv': sys.argv, 'cwd': os.getcwd(), 'pid': os.getpid(),\n"
            "                  'usr1': signal.getsignal(signal.SIGUSR1) == signal.SIG_IGN,\n"
            "                  'utf8': sys.flags.utf8_mode, 'u': '-u' in sys.orig_argv,\n"
            "                  'enc': os.environ.get('PYTHONIOENCODING')}))\n")
        p = subprocess.Popen([sys.executable, ARRANQUE, "--port", "1"], stdout=subprocess.PIPE, text=True,
                             env=dict(os.environ))
        salida, _ = p.communicate(timeout=60)
        self.assertEqual(p.returncode, 0)
        datos = json.loads(salida)
        self.assertEqual(datos["pid"], p.pid)
        self.assertEqual(datos["argv"], [self.server, "--port", "1"])
        self.assertEqual(os.path.realpath(datos["cwd"]), os.path.realpath(self.app))
        self.assertTrue(datos["usr1"])
        self.assertEqual((datos["utf8"], datos["u"], datos["enc"]), (1, True, "utf-8"))


def hacer_tar(base, sha):
    """El código como lo da codeload: una carpeta tenca-<sha> con _app y mac (sin cachés de Python)."""
    ruta = os.path.join(base, f"tenca-{sha}.tar.gz")

    def filtro(info):
        partes = info.name.split("/")
        if "__pycache__" in partes or info.name.endswith(".pyc") or partes[-1] == ".DS_Store":
            return None
        if partes[1:] in (["_app", "version.txt"], ["_app", "python.txt"]):  # en .gitignore: codeload no las trae
            return None
        return info

    with tarfile.open(ruta, "w:gz") as tar:
        for carpeta in ("_app", "mac"):
            tar.add(os.path.join(REPO, carpeta), arcname=f"tenca-{sha}/{carpeta}", filter=filtro)
    return ruta


def hacer_lanzador(base, marca):
    """Un Tenca.app falso (Info.plist y un ejecutable cualquiera: el instalador no lo ejecuta) zipeado con ditto."""
    origen = os.path.join(base, f"lanzador-{marca}")
    macos = os.path.join(origen, "Tenca.app", "Contents", "MacOS")
    os.makedirs(macos)
    with open(os.path.join(origen, "Tenca.app", "Contents", "Info.plist"), "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict>'
                "<key>CFBundleExecutable</key><string>Tenca</string>"
                "<key>CFBundleIdentifier</key><string>io.github.bastegman.tenca</string></dict></plist>\n")
    exe = os.path.join(macos, "Tenca")
    with open(exe, "w", encoding="utf-8") as f:
        f.write(f"#!/bin/sh\n# lanzador falso {marca}\nexit 0\n")
    os.chmod(exe, 0o755)
    zip_ = os.path.join(base, f"Tenca-{marca}.app.zip")
    subprocess.run(["ditto", "-c", "-k", "--keepParent", os.path.join(origen, "Tenca.app"), zip_], check=True)
    return zip_, sha256(zip_)


def correr_funciones(script, llamada, env, *args):
    """Las funciones de un script de mac/ sin su llamada final (`principal "$@" </dev/null`), y después `llamada`
    con `args` como $1, $2…: para probar una pieza sin instalar nada."""
    texto = leer(script)
    cuerpo = texto[:texto.rindex('principal "$@" </dev/null')]
    return subprocess.run(["sh", "-c", cuerpo + "\n" + llamada, "sh", *args], env=env, capture_output=True, text=True,
                          encoding="utf-8", timeout=60)


LAUNCHCTL_FALSO = """#!/bin/sh
# launchctl de mentira: apunta la llamada y contesta lo que digan LANZ_PRINT y LANZ_BOOT (códigos de salida)
printf '%s\\n' "$*" >>"$LANZ_LOG"
case $1 in
    print) exit "${LANZ_PRINT:-1}" ;;
    bootstrap) exit "${LANZ_BOOT:-0}" ;;
    bootout) exit "${LANZ_BOOTOUT:-0}" ;;
esac
exit 64
"""


def launchctl_falso(base):
    d = os.path.join(base, "bin-falso")
    os.makedirs(d)
    ruta = os.path.join(d, "launchctl")
    with open(ruta, "w", encoding="utf-8") as f:
        f.write(LAUNCHCTL_FALSO)
    os.chmod(ruta, 0o755)
    return d


@unittest.skipUnless(POSIX and shutil.which("sh"), "hace falta sh")
class LaunchAgentTests(unittest.TestCase):
    """escribir_launchagent, cargar_launchagent y escribir_version de instalar.sh, sueltas, con un HOME temporal."""

    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="tenca-la-")
        self.addCleanup(borrar, self.base)
        self.home = os.path.join(self.base, "home con espacio")
        os.makedirs(self.home)
        self.log = os.path.join(self.base, "launchctl.log")
        self.env = {"HOME": self.home, "PATH": launchctl_falso(self.base) + ":/usr/bin:/bin", "LANZ_LOG": self.log,
                    "LANG": "C.UTF-8"}

    def llamadas(self):
        return leer(self.log).splitlines() if os.path.exists(self.log) else []

    def test_plist_con_open_g_j_oculta_y_sin_keepalive(self):
        app = os.path.join(self.home, "Applications", "Tenca & <otra>.app")  # la ruta, escapada en el XML
        r = correr_funciones(INSTALAR, 'escribir_launchagent "$1"', self.env, app)
        self.assertEqual(r.returncode, 0, r.stderr)
        plist = os.path.join(self.home, "Library", "LaunchAgents", ETIQUETA + ".plist")
        self.assertEqual(os.listdir(os.path.dirname(plist)), [ETIQUETA + ".plist"])  # sin el .nuevo
        with open(plist, "rb") as f:
            d = plistlib.load(f)
        self.assertEqual(d["Label"], ETIQUETA)
        self.assertEqual(d["ProgramArguments"], ["/usr/bin/open", "-g", "-j", "-a", app, "--args", "--oculta"])
        self.assertIs(d["RunAtLoad"], True)
        self.assertNotIn("KeepAlive", d)
        self.assertEqual(d["LimitLoadToSessionType"], "Aqua")
        self.assertEqual(stat.S_IMODE(os.stat(plist).st_mode), 0o644)
        self.assertEqual(self.llamadas(), [])  # escribirlo no llama a launchctl
        if MAC_OS and shutil.which("plutil"):  # solo lee el fichero
            p = subprocess.run(["plutil", "-lint", plist], capture_output=True, text=True, timeout=30)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        # otra vez, encima: lo deja igual (una actualización)
        antes = leer(plist)
        self.assertEqual(correr_funciones(INSTALAR, 'escribir_launchagent "$1"', self.env, app).returncode, 0)
        self.assertEqual(leer(plist), antes)
        # una carpeta LaunchAgents sin permiso de escritura: falla sin dejar el .nuevo (instalar.sh sigue y lo dice)
        os.chmod(os.path.dirname(plist), 0o555)
        self.addCleanup(os.chmod, os.path.dirname(plist), 0o755)
        if os.access(os.path.dirname(plist), os.W_OK):
            self.skipTest("root escribe igual")
        r = correr_funciones(INSTALAR, 'escribir_launchagent "$1"', self.env, app)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(os.listdir(os.path.dirname(plist)), [ETIQUETA + ".plist"])
        self.assertIn('escribir_launchagent "$APPS/Tenca.app" || AL_INICIAR=0', leer(INSTALAR))

    def test_carga_solo_si_no_estaba(self):
        uid = str(os.getuid())
        plist = os.path.join(self.home, "Library", "LaunchAgents", ETIQUETA + ".plist")
        casos = (({"LANZ_PRINT": "1", "LANZ_BOOT": "0"}, "cargado",
                  [f"print gui/{uid}/{ETIQUETA}", f"bootstrap gui/{uid} {plist}"]),
                 ({"LANZ_PRINT": "0"}, "ya-estaba", [f"print gui/{uid}/{ETIQUETA}"]),
                 ({"LANZ_PRINT": "1", "LANZ_BOOT": "5"}, "fallo",
                  [f"print gui/{uid}/{ETIQUETA}", f"bootstrap gui/{uid} {plist}"]),
                 ({"TENCA_SIN_LAUNCHCTL": "1"}, "sin-launchctl", []))
        for extra, salida, llamadas in casos:
            with contextlib.suppress(FileNotFoundError):
                os.remove(self.log)
            r = correr_funciones(INSTALAR, "cargar_launchagent", dict(self.env, **extra))
            self.assertEqual((r.returncode, r.stdout.strip()), (0, salida), (extra, r.stderr))
            self.assertEqual(self.llamadas(), llamadas, extra)

    def test_version_de_app(self):
        app = os.path.join(self.base, "_app")
        os.makedirs(app)
        r = correr_funciones(INSTALAR, 'escribir_version "$1" "$2"', self.env, app, SHA_A)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(leer(os.path.join(app, "version.txt")), time.strftime("%Y-%m-%d") + " · 0123456\n")
        # con el código de un tar (git archive pone la hora del commit), la fecha del commit y no
        # la de hoy; el día, en la hora de Madrid (30/11 23:30 UTC es ya 01/12 allí), como el %cs de git
        os.remove(os.path.join(app, "version.txt"))
        with open(os.path.join(app, "server.py"), "w", encoding="utf-8") as f:
            f.write("# servidor\n")
        commit = 1796081400  # 2026-11-30 23:30:00 UTC
        os.utime(os.path.join(app, "server.py"), (commit, commit))
        self.assertEqual(correr_funciones(INSTALAR, 'escribir_version "$1" "$2"', self.env, app, SHA_A).returncode, 0)
        self.assertEqual(leer(os.path.join(app, "version.txt")), "2026-12-01 · 0123456\n")
        os.remove(os.path.join(app, "version.txt"))
        with open(os.path.join(app, "version.txt"), "w", encoding="utf-8") as f:
            f.write("2026-12-01 · abcdef0\n")  # la que trae el código (un zip) manda
        self.assertEqual(correr_funciones(INSTALAR, 'escribir_version "$1" "$2"', self.env, app, SHA_B).returncode, 0)
        self.assertEqual(leer(os.path.join(app, "version.txt")), "2026-12-01 · abcdef0\n")
        # la que lee Acerca de: la primera línea
        sys.path.insert(0, os.path.join(REPO, "_app"))
        try:
            import rutas
            with mock.patch.object(rutas, "VERSION_FILE", os.path.join(app, "version.txt")):
                self.assertEqual(rutas.version_file(), "2026-12-01 · abcdef0")
        finally:
            sys.path.remove(os.path.join(REPO, "_app"))


@unittest.skipUnless(POSIX and shutil.which("sh"), "hace falta sh")
class CarpetaPrivadaTests(unittest.TestCase):
    """~/Tenca (reuniones, audios, notas) solo para esta cuenta, tambien la de una instalacion
    anterior en 0755, y el umask del instalador nunca mas abierto que 022 sin pisar uno mas estricto del usuario."""

    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="tenca-raiz-")
        self.addCleanup(borrar, self.base)
        self.env = {"HOME": self.base, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}

    def modo(self, ruta):
        return stat.S_IMODE(os.stat(ruta).st_mode)

    def test_nueva_y_la_de_antes_en_0700(self):
        raiz = os.path.join(self.base, "Tenca")
        r = correr_funciones(INSTALAR, 'umask 022; raiz_privada "$1"', self.env, raiz)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.modo(raiz), 0o700)
        os.chmod(raiz, 0o755)  # como la dejaba instalar.sh hasta el 07/12/2026
        reunion = os.path.join(raiz, "Reunión 1", "notas.md")
        os.makedirs(os.path.dirname(reunion))
        with open(reunion, "w", encoding="utf-8") as f:
            f.write("no tocar\n")
        self.assertEqual(correr_funciones(INSTALAR, 'raiz_privada "$1"', self.env, raiz).returncode, 0)
        self.assertEqual(self.modo(raiz), 0o700)
        self.assertEqual(leer(reunion), "no tocar\n")
        codigo = "\n".join(lineas_de_codigo(leer(INSTALAR)))
        principal = codigo[codigo.index("principal() {"):]
        self.assertIn('raiz_privada "$RAIZ"', principal)
        self.assertNotIn('mkdir -p "$RAIZ"', principal)

    def test_si_no_se_puede_privatizar_dice_que_hacer(self):
        """chmod falla (una unidad de red, un disco sin permisos, otro dueño, un enlace): la instalación se para, y el
        mensaje dice qué pasa y qué hacer."""
        falso = os.path.join(self.base, "bin-falso")
        os.makedirs(falso)
        with open(os.path.join(falso, "chmod"), "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nexit 1\n")
        os.chmod(os.path.join(falso, "chmod"), 0o755)
        env = dict(self.env, PATH=falso + ":" + self.env["PATH"])
        codigo = lineas_de_codigo(leer(INSTALAR))
        k = next(k for k, x in enumerate(codigo) if 'raiz_privada "$RAIZ" ||' in x)
        linea = "\n".join(codigo[k:k + 2])
        raiz, otra = os.path.join(self.base, "Tenca"), os.path.join(self.base, "en el NAS")

        def mensaje(env=env, raiz=raiz):
            r = correr_funciones(INSTALAR, 'RAIZ=$1; ' + linea + "; echo SIGUE", env, raiz)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertNotIn("SIGUE", r.stdout)
            self.assertIn("ahí van tus reuniones", r.stderr)
            return r.stderr
        os.makedirs(raiz)
        self.assertIn("pásala al disco de este Mac", mensaje())
        os.rmdir(raiz)
        os.makedirs(otra)
        os.symlink(otra, raiz)
        self.assertIn(f"Es un enlace a {otra}. Quita el enlace", mensaje())
        os.remove(raiz)
        with open(raiz, "w", encoding="utf-8"):
            pass
        self.assertIn("Ya hay un archivo con ese nombre", mensaje(self.env))
        if os.getuid():  # de otra cuenta: /usr es de root (el chmod falso no lo toca)
            self.assertIn("La carpeta es de otra cuenta de este Mac: cámbiale el nombre", mensaje(raiz="/usr"))
            self.assertIn("Comprueba que puedes crear carpetas en /usr", mensaje(self.env, "/usr/Tenca-no-existe"))

    def test_umask_sin_pisar_el_del_usuario(self):
        for antes, despues in (("077", 0o077), ("027", 0o027), ("022", 0o022), ("002", 0o022), ("000", 0o022)):
            r = correr_funciones(INSTALAR, f"umask {antes}; umask_prudente; umask", self.env)
            self.assertEqual((r.returncode, int(r.stdout.strip(), 8)), (0, despues), (antes, r.stderr))
        codigo = "\n".join(lineas_de_codigo(leer(INSTALAR)))
        self.assertNotIn("umask 022", codigo[codigo.index("principal() {"):])


class DesinstalarEstaticoTests(unittest.TestCase):
    def setUp(self):
        self.texto = leer(DESINSTALAR)
        self.codigo = "\n".join(lineas_de_codigo(self.texto))

    def test_nunca_borra_las_reuniones(self):
        borrados = re.findall(r"(?:rm -rf|quitar) [^\n]*", self.codigo)
        self.assertTrue(borrados)
        for b in borrados:
            self.assertNotRegex(b, r'"\$RAIZ"\s*$|"\$HOME/Tenca"\s*$|~/Tenca\s*$', b)
            self.assertNotIn("$RAIZ/*", b)
        self.assertIn('quitar "$RAIZ/_app"', self.codigo)
        self.assertIn('rmdir "$RAIZ"', self.codigo)  # solo si ya está vacía
        self.assertEqual(re.findall(r"rm -rf [^\n]*", self.codigo), ['rm -rf "${1:?}" 2>/dev/null'])

    def test_launchctl_solo_su_etiqueta_y_con_gancho(self):
        usos = re.findall(r"(?<![\w.-])launchctl(?![\w.-])[^\n]*", self.codigo)
        self.assertEqual([u.split()[1] for u in usos], ["print", "bootout"])
        self.assertTrue(all('"$DOMINIO/$ETIQUETA"' in u for u in usos), usos)
        self.assertIn("ETIQUETA=io.github.bastegman.tenca", self.codigo)
        self.assertIn('[ "${TENCA_SIN_LAUNCHCTL:-}" = 1 ] && return 0', self.codigo)

    @unittest.skipUnless(POSIX and shutil.which("sh"), "hace falta sh")
    def test_descarga_el_launchagent_solo_si_esta_cargado(self):
        """descargar_launchagent suelta, con un launchctl falso en el PATH (principal fija el PATH del sistema: las
        pruebas del script entero van siempre con TENCA_SIN_LAUNCHCTL=1)."""
        base = tempfile.mkdtemp(prefix="tenca-bootout-")
        self.addCleanup(borrar, base)
        log = os.path.join(base, "launchctl.log")
        env = {"HOME": base, "PATH": launchctl_falso(base) + ":/usr/bin:/bin", "LANZ_LOG": log}
        uid = os.getuid()
        for extra, llamadas in (({"LANZ_PRINT": "0"}, [f"print gui/{uid}/{ETIQUETA}", f"bootout gui/{uid}/{ETIQUETA}"]),
                                ({"LANZ_PRINT": "1"}, [f"print gui/{uid}/{ETIQUETA}"]),
                                ({"LANZ_PRINT": "0", "LANZ_BOOTOUT": "5"},
                                 [f"print gui/{uid}/{ETIQUETA}", f"bootout gui/{uid}/{ETIQUETA}"]),
                                ({"TENCA_SIN_LAUNCHCTL": "1", "LANZ_PRINT": "0"}, [])):
            with contextlib.suppress(FileNotFoundError):
                os.remove(log)
            r = correr_funciones(DESINSTALAR, "descargar_launchagent", dict(env, **extra))
            self.assertEqual(r.returncode, 0, (extra, r.stderr))
            self.assertEqual(leer(log).splitlines() if os.path.exists(log) else [], llamadas, extra)
            self.assertEqual("no he podido descargar" in r.stdout, extra.get("LANZ_BOOTOUT") == "5")

    def test_tccutil_solo_con_el_identificador_de_tenca(self):
        """tccutil reset con el bundle id de Tenca y sus dos servicios; nunca sin él (que borraría
        los permisos de todas las apps) ni «All»."""
        llamadas = [ln for ln in re.findall(r"[^\n]*tccutil[^\n]*", self.codigo)
                    if "tccutil" in ln.split("#")[0]]  # sin los comentarios de final de línea
        self.assertEqual(len(llamadas), 1, llamadas)
        self.assertIn('reset "$SERVICIO" "$ETIQUETA"', llamadas[0])
        self.assertIn("for SERVICIO in Microphone AudioCapture; do", self.codigo)
        self.assertNotRegex(self.codigo, r"\bAll\b")
        self.assertIn(f"ETIQUETA={ETIQUETA}", self.codigo)
        self.assertIn("Salir de Tenca", self.codigo)  # «Tenca está abierta», con las palabras del Mac
        self.assertNotIn("Ajustes > Apagar", self.codigo)

    def test_sh_posix_y_todo_dentro_de_principal(self):
        self.assertTrue(self.texto.startswith("#!/bin/sh\n"))
        self.assertEqual([ln for ln in self.texto.splitlines() if ln.strip()][-1], 'principal "$@" </dev/null')
        for patron in (r"\[\[", r"\bfunction\b", r"\blocal\b", r"\$'", r"<<<", r"pipefail", r"\[ [^]]*=="):
            self.assertEqual(re.findall(patron, self.codigo), [], patron)
        for palabra in ("sudo", "osascript", "security", "killall", "pkill"):
            self.assertNotRegex(self.codigo, rf"(?<![\w.-]){palabra}(?![\w.-])", palabra)
        if POSIX and shutil.which("sh"):
            r = subprocess.run(["sh", "-n", DESINSTALAR], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_instalar_lo_copia_a_soporte(self):
        instalar = leer(INSTALAR)
        self.assertIn('cp "$CODIGO/mac/desinstalar.sh" "$SOPORTE/.desinstalar.sh.nuevo"', instalar)
        self.assertIn('sh ~/Library/"Application Support"/Tenca/desinstalar.sh', instalar)


@unittest.skipUnless(MAC_OS, "desinstalar.sh solo corre en macOS")
class DesinstalarTests(unittest.TestCase):
    """mac/desinstalar.sh con un HOME temporal montado como lo deja instalar.sh y un launchctl falso."""

    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="tenca-des-")
        self.addCleanup(borrar, self.base)
        self.home = os.path.join(self.base, "home")
        h = self.home
        self.soporte = os.path.join(h, "Library", "Application Support", "Tenca")
        self.reunion = os.path.join(h, "Tenca", "Reunión 1", "notas.txt")
        self.datos = os.path.join(self.soporte, "datos", "settings.json")
        for f in (os.path.join(h, "Applications", "Tenca.app", "Contents", "MacOS", "Tenca"),
                  os.path.join(h, "Applications", "Otra.app", "Contents", "Info.plist"),
                  os.path.join(h, "Library", "LaunchAgents", ETIQUETA + ".plist"),
                  os.path.join(h, "Library", "LaunchAgents", "com.otro.plist"),
                  os.path.join(h, "Library", "Logs", "Tenca", "arranque.log"),
                  os.path.join(self.soporte, "bin", "uv"), os.path.join(self.soporte, "venv", "bin", "python3"),
                  os.path.join(self.soporte, "arranque.py"), os.path.join(self.soporte, "version.txt"),
                  os.path.join(self.soporte, ".instalando.abc", "x"), self.datos,
                  os.path.join(h, "Tenca", "_app", "server.py"), os.path.join(h, "Tenca", "_app", "static", "a.js"),
                  self.reunion, os.path.join(h, "Tenca", "suelto.md")):
            os.makedirs(os.path.dirname(f), exist_ok=True)
            with open(f, "w", encoding="utf-8") as fh:
                fh.write("no tocar\n" if "Tenca" in f and "_app" not in f else "x\n")
        shutil.copy(DESINSTALAR, os.path.join(self.soporte, "desinstalar.sh"))  # se borra a sí mismo
        os.chmod(os.path.join(self.soporte, "venv", "bin"), 0o555)  # una carpeta sin permiso de escritura
        # el script fija PATH=/usr/bin:/bin:…: un launchctl falso no se usaría, así que siempre sin launchctl
        self.env = {"HOME": h, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "TENCA_SIN_LAUNCHCTL": "1"}
        # un tccutil de mentira que apunta lo que se le pide: nunca los permisos de privacidad de verdad
        self.tcc_log = os.path.join(self.base, "tccutil.log")
        tcc = os.path.join(self.base, "tccutil-falso")
        with open(tcc, "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\nprintf \'%s\\n\' "$*" >>"$TCC_LOG"\nexit "${TCC_RC:-0}"\n')
        os.chmod(tcc, 0o755)
        self.env.update(TENCA_TCCUTIL=tcc, TCC_LOG=self.tcc_log)

    def tcc(self):
        return leer(self.tcc_log).splitlines() if os.path.exists(self.tcc_log) else []

    def correr(self, *args, script=None, **extra):
        return subprocess.run(["sh", script or os.path.join(self.soporte, "desinstalar.sh"), *args],
                              env=dict(self.env, **extra), capture_output=True, text=True, encoding="utf-8",
                              timeout=60)

    def test_quita_la_app_y_deja_reuniones_y_datos(self):
        r = self.correr()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.tcc(), [])  # sin --borrar-datos, los permisos se quedan (y se dice dónde están)
        self.assertIn("con --borrar-datos también se quitan", r.stdout)
        h = self.home
        self.assertEqual(os.listdir(os.path.join(h, "Applications")), ["Otra.app"])
        self.assertEqual(os.listdir(os.path.join(h, "Library", "LaunchAgents")), ["com.otro.plist"])
        self.assertFalse(os.path.exists(os.path.join(h, "Library", "Logs", "Tenca")))
        self.assertEqual(os.listdir(self.soporte), ["datos"])
        self.assertEqual(leer(self.datos), "no tocar\n")
        self.assertEqual(sorted(os.listdir(os.path.join(h, "Tenca"))), ["Reunión 1", "suelto.md"])
        self.assertEqual(leer(self.reunion), "no tocar\n")
        self.assertIn("siguen en ~/Tenca", r.stdout)
        self.assertIn("--borrar-datos", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.soporte, "desinstalar.sh")))  # se ha borrado a sí mismo
        # otra vez (la copia del repo): no queda nada que quitar y no falla
        r = self.correr(script=DESINSTALAR)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_con_borrar_datos(self):
        r = self.correr("--borrar-datos")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(self.soporte))
        self.assertEqual(leer(self.reunion), "no tocar\n")
        self.assertIn("También se han borrado", r.stdout)
        # y los permisos de privacidad, solo los de Tenca (su identificador, nunca «All»)
        self.assertEqual(self.tcc(), [f"reset Microphone {ETIQUETA}", f"reset AudioCapture {ETIQUETA}"])
        self.assertIn("macOS los\nvolverá a pedir", r.stdout)

    def test_con_borrar_datos_si_tccutil_falla_dice_donde_quitarlos(self):
        r = self.correr("--borrar-datos", TCC_RC="1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)  # desinstalada igual
        self.assertIn("no se han podido quitar desde aquí", r.stdout)
        self.assertIn("Privacidad y seguridad", r.stdout)

    def test_sin_reuniones_quita_la_carpeta_vacia(self):
        shutil.rmtree(os.path.join(self.home, "Tenca", "Reunión 1"))
        os.remove(os.path.join(self.home, "Tenca", "suelto.md"))
        r = self.correr()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.home, "Tenca")))
        self.assertNotIn("siguen en ~/Tenca", r.stdout)

    def test_opcion_desconocida_no_toca_nada(self):
        r = self.correr("--todo")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no conozco la opción", r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(self.home, "Tenca", "_app", "server.py")))
        self.assertTrue(os.path.isdir(os.path.join(self.home, "Applications", "Tenca.app")))


@unittest.skipUnless(MAC_OS and os.environ.get("TENCA_PRUEBA_INSTALAR") == "1",
                     "instalación real: solo en macOS y con TENCA_PRUEBA_INSTALAR=1 (descarga uv y Python)")
class InstalacionRealTests(unittest.TestCase):
    def test_instala_actualiza_y_cambia_el_lanzador(self):
        base = tempfile.mkdtemp(prefix="tenca-instalar-")
        self.addCleanup(borrar, base)
        home = os.path.join(base, "home")
        reunion = os.path.join(home, "Tenca", "Reunión 1", "notas.txt")
        os.makedirs(os.path.dirname(reunion))
        with open(reunion, "w", encoding="utf-8") as f:
            f.write("no tocar\n")
        tar_a, tar_b = hacer_tar(base, SHA_A), hacer_tar(base, SHA_B)
        zip_1, sha_1 = hacer_lanzador(base, "1")
        zip_2, sha_2 = hacer_lanzador(base, "2")
        soporte = os.path.join(home, "Library", "Application Support", "Tenca")
        app = os.path.join(home, "Applications", "Tenca.app")
        exe = os.path.join(app, "Contents", "MacOS", "Tenca")
        codigo = os.path.join(home, "Tenca", "_app")
        python = os.path.join(soporte, "venv", "bin", "python3")

        def instalar(sha, tar, zip_, sha_zip, concha="/bin/sh"):
            env = {k: v for k, v in os.environ.items() if not k.startswith(("TENCA_", "UV_", "PYTHON", "VIRTUAL_ENV"))}
            env.update(HOME=home, TENCA_NO_ABRIR="1", TENCA_TARBALL_URL="file://" + tar, TENCA_LANZADOR_ZIP=zip_,
                       TENCA_LANZADOR_SHA256=sha_zip, TENCA_SIN_LAUNCHCTL="1")
            t0 = time.monotonic()
            r = subprocess.run([concha, INSTALAR, sha], env=env, capture_output=True, text=True, encoding="utf-8",
                               timeout=1800)
            r.segundos = time.monotonic() - t0
            r.todo = f"rc={r.returncode} en {r.segundos:.0f} s\n--- stdout\n{r.stdout}\n--- stderr\n{r.stderr}"
            return r

        def foto(ruta):
            st = os.stat(ruta)
            return st.st_ino, st.st_mtime_ns

        # 1. instalación nueva
        r = instalar(SHA_A, tar_a, zip_1, sha_1)
        print(f"\ninstalación real: {r.segundos:.0f} s", file=sys.stderr)
        self.assertEqual(r.returncode, 0, r.todo)
        self.assertIn("Tenca está instalada (versión 0123456)", r.stdout)
        self.assertNotIn("te volverá a pedir", r.stdout)
        uv = subprocess.run([os.path.join(soporte, "bin", "uv"), "--version"], capture_output=True, text=True)
        self.assertTrue(uv.stdout.startswith("uv 0.13.10 "), uv.stdout)
        info = subprocess.run([python, "-c", "import json, platform, sys; print(json.dumps([list(sys.version_info[:2]),"
                               " platform.machine(), sys.base_prefix]))"], capture_output=True, text=True)
        version, maquina, base_prefix = json.loads(info.stdout)
        self.assertEqual(version, [3, 12])
        self.assertIn(maquina, ("arm64", "x86_64"))
        self.assertTrue(os.path.realpath(base_prefix).startswith(os.path.realpath(os.path.join(soporte, "python"))),
                        base_prefix)
        ruedas = subprocess.run([python, os.path.join(MAC, "comprobar_ruedas.py"), python, "--lock",
                                 os.path.join(MAC, "requirements-mac.txt")], capture_output=True, text=True)
        self.assertEqual(ruedas.returncode, 0, ruedas.stdout + ruedas.stderr)
        self.assertEqual(leer(os.path.join(soporte, "version.txt")), SHA_A + "\n")
        self.assertEqual(leer(os.path.join(soporte, "lanzador.txt")), f"1 {sha_1}\n")
        self.assertEqual(leer(os.path.join(soporte, "arranque.py")), leer(ARRANQUE))
        self.assertTrue(os.path.isfile(os.path.join(app, "Contents", "Info.plist")))
        self.assertTrue(os.access(exe, os.X_OK))
        self.assertTrue(os.path.isfile(os.path.join(codigo, "server.py")))
        self.assertEqual(leer(reunion), "no tocar\n")
        self.assertEqual(sorted(os.listdir(home)), ["Applications", "Library", "Tenca"])
        self.assertEqual(sorted(os.listdir(os.path.join(home, "Library"))), ["Application Support", "LaunchAgents"])
        self.assertEqual(sorted(os.listdir(soporte)),
                         ["arranque.py", "bin", "desinstalar.sh", "lanzador.txt", "python", "venv", "version.txt"])
        self.assertEqual(sorted(os.listdir(os.path.join(home, "Tenca"))), ["Reunión 1", "_app"])
        self.assertEqual(leer(os.path.join(codigo, "version.txt")), time.strftime("%Y-%m-%d") + " · 0123456\n")
        with open(os.path.join(home, "Library", "LaunchAgents", ETIQUETA + ".plist"), "rb") as f:
            self.assertEqual(plistlib.load(f)["ProgramArguments"],
                             ["/usr/bin/open", "-g", "-j", "-a", app, "--args", "--oculta"])
        self.assertIn("ítem de segundo plano", r.stdout)
        for ruta in (app, exe, os.path.realpath(python)):  # curl, ditto y uv no ponen cuarentena
            q = subprocess.run(["xattr", "-p", "com.apple.quarantine", ruta], capture_output=True, text=True)
            self.assertNotEqual(q.returncode, 0, f"{ruta} en cuarentena: {q.stdout}")

        # 2. actualización con dash (si está): el lanzador no se toca, el código sí
        antes_exe, antes_codigo = foto(exe), os.stat(codigo).st_ino
        r = instalar(SHA_B, tar_b, zip_1, sha_1, concha="/bin/dash" if os.path.exists("/bin/dash") else "/bin/sh")
        print(f"actualización: {r.segundos:.0f} s", file=sys.stderr)
        self.assertEqual(r.returncode, 0, r.todo)
        self.assertNotIn("descargando uv", r.stdout)
        self.assertNotIn("te volverá a pedir", r.stdout)
        self.assertEqual(foto(exe), antes_exe)
        self.assertNotEqual(os.stat(codigo).st_ino, antes_codigo)
        self.assertEqual(leer(os.path.join(soporte, "version.txt")), SHA_B + "\n")
        self.assertEqual(leer(reunion), "no tocar\n")
        self.assertEqual(sorted(os.listdir(os.path.join(home, "Tenca"))), ["Reunión 1", "_app"])

        # 3. otro lanzador: se reinstala y avisa de los permisos
        r = instalar(SHA_B, tar_b, zip_2, sha_2)
        self.assertEqual(r.returncode, 0, r.todo)
        self.assertIn("macOS te volverá a pedir los permisos de micrófono y audio del sistema", r.stdout)
        self.assertIn("lanzador falso 2", leer(exe))
        self.assertEqual(leer(os.path.join(soporte, "lanzador.txt")), f"1 {sha_2}\n")

        # 4. un zip que no casa con su sha256 y 5. un tar de otro commit: fallan sin tocar nada
        antes = (foto(exe), os.stat(codigo).st_ino, leer(os.path.join(soporte, "version.txt")))
        r = instalar(SHA_B, tar_b, zip_1, "0" * 63 + "1")
        self.assertEqual(r.returncode, 1, r.todo)
        self.assertIn("Tenca.app.zip no casa con su sha256", r.stderr)
        r = instalar(SHA_A, tar_b, zip_2, sha_2)
        self.assertEqual(r.returncode, 1, r.todo)
        self.assertIn("no es el del commit", r.stderr)
        self.assertEqual((foto(exe), os.stat(codigo).st_ino, leer(os.path.join(soporte, "version.txt"))), antes)
        self.assertEqual(sorted(os.listdir(soporte)),
                         ["arranque.py", "bin", "desinstalar.sh", "lanzador.txt", "python", "venv", "version.txt"])

        # 6. desinstalar (sin launchctl): las reuniones y datos/ se quedan
        os.makedirs(os.path.join(soporte, "datos"))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TENCA_", "UV_"))}
        env.update(HOME=home, TENCA_SIN_LAUNCHCTL="1")
        r = subprocess.run(["/bin/sh", os.path.join(soporte, "desinstalar.sh")], env=env, capture_output=True,
                           text=True, encoding="utf-8", timeout=600)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(os.listdir(soporte), ["datos"])
        self.assertEqual(os.listdir(os.path.join(home, "Tenca")), ["Reunión 1"])
        self.assertEqual(leer(reunion), "no tocar\n")
        self.assertFalse(os.path.exists(app))
        self.assertEqual(os.listdir(os.path.join(home, "Library", "LaunchAgents")), [])


if __name__ == "__main__":
    unittest.main()
