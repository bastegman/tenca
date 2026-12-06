# -*- coding: utf-8 -*-
"""Tenca.app, el lanzador congelado de macOS: mac/lanzador/main.m, mac/Info.plist, mac/construir_app.sh y
mac/comprobar_app.py.

Corre en Linux, Windows y Mac. Lo estático (claves del Info.plist, lo que el lanzador hace y lo que no, cómo se firma)
y comprobar_app.py con zips falsos van en todas. Solo en macOS con clang: se construye el bundle de verdad en un
temporal y se ejecuta su binario directamente (nunca con `open`: nada de LaunchServices ni de avisos), con HOME en un
temporal, TENCA_SIN_DIALOGO=1 y un python3 falso que apunta lo que recibe."""
import hashlib
import importlib.util
import json
import os
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile

# Sin importar support: estos tests no necesitan el servidor y así no cargan _app/
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAC = os.path.join(REPO, "mac")
MAIN_M = os.path.join(MAC, "lanzador", "main.m")
INFO_PLIST = os.path.join(MAC, "Info.plist")
CONSTRUIR = os.path.join(MAC, "construir_app.sh")
COMPROBAR = os.path.join(MAC, "comprobar_app.py")
EN_MAC = sys.platform == "darwin"
PUEDE_CONSTRUIR = EN_MAC and all(shutil.which(h) for h in ("clang", "codesign", "lipo", "ditto", "plutil"))
SOPORTE_REL = os.path.join("Library", "Application Support", "Tenca")


def leer(ruta):
    with open(ruta, encoding="utf-8") as f:
        return f.read()


def cargar_comprobar():
    spec = importlib.util.spec_from_file_location("comprobar_app", COMPROBAR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def version_de_main_m():
    m = re.search(r'^#define LANZADOR_VERSION "([^"]+)"$', leer(MAIN_M), re.M)
    return m and m.group(1)


def cuerpo_de_metodo(texto, nombre):
    """El texto de un método Objective-C, de su firma («- (tipo)nombre» al principio de línea) a la llave que lo
    cierra en la columna 0."""
    i = re.search(r"^- \([^)]*\)" + re.escape(nombre), texto, re.M).start()
    return texto[i:texto.index("\n}\n", i)]


class InfoPlistTests(unittest.TestCase):
    def setUp(self):
        with open(INFO_PLIST, "rb") as f:
            self.datos = plistlib.load(f)

    def test_claves_del_contrato(self):
        d = self.datos
        self.assertEqual(d["CFBundleIdentifier"], "io.github.bastegman.tenca")
        self.assertEqual(d["CFBundleExecutable"], "Tenca")
        self.assertEqual(d["CFBundlePackageType"], "APPL")
        self.assertEqual(d["CFBundleIconFile"], "Tenca")
        self.assertIs(d["LSUIElement"], True)
        self.assertIs(d["NSHighResolutionCapable"], True)
        self.assertEqual(d["LSMinimumSystemVersion"], "13.0")
        self.assertEqual(d["LSApplicationCategoryType"], "public.app-category.productivity")
        self.assertTrue(os.path.isfile(os.path.join(MAC, "Tenca.icns")))

    def test_textos_de_permisos_de_m1_y_m2(self):
        """Todos desde ya: añadir una clave después cambia el cdhash y macOS volvería a pedir los permisos."""
        for clave in ("NSMicrophoneUsageDescription", "NSAudioCaptureUsageDescription",
                      "NSCalendarsFullAccessUsageDescription", "NSCalendarsUsageDescription",
                      "NSLocalNetworkUsageDescription"):
            with self.subTest(clave=clave):
                texto = self.datos.get(clave, "")
                self.assertIsInstance(texto, str)
                self.assertTrue(texto.startswith("Tenca "), texto)
        # Honestos: según los ajustes, la transcripción puede ir a la nube; nada de prometer que el audio no sale
        for clave in ("NSMicrophoneUsageDescription", "NSAudioCaptureUsageDescription"):
            self.assertIn("nube", self.datos[clave])

    def test_version_igual_en_plist_y_main_m(self):
        v = version_de_main_m()
        self.assertTrue(v)
        self.assertEqual(self.datos["CFBundleVersion"], v)
        self.assertEqual(self.datos["CFBundleShortVersionString"], v)


class LanzadorFuenteTests(unittest.TestCase):
    """Lo que el lanzador hace y lo que no: TCC atribuye a esta app lo que pide Python solo si Python es su hijo."""

    def setUp(self):
        self.m = leer(MAIN_M)

    def test_python_como_hijo_y_nunca_sustituido_ni_desligado(self):
        self.assertIn("posix_spawn(", self.m)
        for prohibido in ("execv", "execve", "execl", "POSIX_SPAWN_SETEXEC", "responsibility_spawnattrs_setdisclaim",
                          "daemon(", "fork("):
            with self.subTest(prohibido=prohibido):
                self.assertNotIn(prohibido, self.m)
        self.assertIn("DISPATCH_PROC_EXIT", self.m)
        self.assertIn("waitpid(", self.m)

    def test_reenvia_las_cuatro_senales(self):
        m = re.search(r"kSenalesReenviadas\[\]\s*=\s*\{([^}]*)\}", self.m)
        self.assertTrue(m)
        self.assertEqual({s.strip() for s in m.group(1).split(",")}, {"SIGTERM", "SIGINT", "SIGHUP", "SIGQUIT"})
        self.assertIn("DISPATCH_SOURCE_TYPE_SIGNAL", self.m)
        self.assertIn("kill(gHijo, senal)", self.m)
        # el hijo no hereda las señales ignoradas por el lanzador (Python ignoraría SIGINT y SIGTERM)
        self.assertIn("POSIX_SPAWN_SETSIGDEF", self.m)

    def test_reabrir_manda_sigusr1_y_salir_termina_al_hijo(self):
        self.assertIn("SIGUSR1", cuerpo_de_metodo(self.m, "applicationShouldHandleReopen:"))
        salir = cuerpo_de_metodo(self.m, "applicationShouldTerminate:")
        for x in ("SIGTERM", "SIGKILL", "NSTerminateLater"):
            self.assertIn(x, salir)
        # la escalada mata el grupo entero (un servidor colgado no deja vivos a la grabadora ni a los trabajos)
        self.assertIn("kill(-hijo, SIGKILL)", salir)
        self.assertIn("POSIX_SPAWN_SETPGROUP", self.m)
        self.assertIn("kill(-gGrupo, SIGTERM)", self.m)
        self.assertIn("replyToApplicationShouldTerminate:YES", self.m)

    def test_contrato_del_entorno_y_de_la_identificacion(self):
        for x in ('"-psn_"', "TENCA_LANZADOR", "TENCA_LANZADOR_PID", "TENCA_SIN_DIALOGO",
                  "NSApplicationActivationPolicyAccessory", "Library/Application Support/Tenca/venv/bin/python3",
                  "Library/Application Support/Tenca/arranque.py", "getpwuid(", "NSAlert",
                  "Tenca no está instalada del todo"):
            with self.subTest(x=x):
                self.assertIn(x, self.m)
        self.assertIn('"TencaLanzador " LANZADOR_VERSION " fuente " FUENTE_SHA', self.m)
        self.assertIn("__attribute__((used))", self.m)


class ConstruirAppTests(unittest.TestCase):
    def setUp(self):
        self.texto = leer(CONSTRUIR)
        self.codigo = [ln for ln in self.texto.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]

    def test_firma_ad_hoc_sin_modo_reforzado_ni_deep(self):
        firmas = [ln for ln in self.codigo if re.match(r"\s*codesign\b.*--sign\b", ln)]
        self.assertEqual(len(firmas), 1, firmas)
        self.assertIn("--sign -", firmas[0])
        self.assertIn("--timestamp=none", firmas[0])
        for prohibido in ("runtime", "--options", " -o ", "--deep"):
            self.assertNotIn(prohibido, firmas[0])
        for ln in self.codigo:
            self.assertNotIn("--deep", ln)
            self.assertNotIn("--options", ln)

    def test_universal_con_suelo_13_y_zip_limpio(self):
        for x in ('"${TENCA_ARCHS:-arm64 x86_64}"', "-mmacosx-version-min=13.0", "-fobjc-arc", "-Wall -Werror",
                  "-DFUENTE_SHA=", "-framework Cocoa", "codesign --verify --strict", "designated => cdhash",
                  "ditto -c -k --keepParent --norsrc --noextattr --noqtn --noacl"):
            with self.subTest(x=x):
                self.assertIn(x, self.texto)

    @unittest.skipIf(sys.platform == "win32" or not shutil.which("bash"), "hace falta bash")
    def test_fuente_sha_igual_que_comprobar_app(self):
        r = subprocess.run(["bash", CONSTRUIR, "--fuente-sha"], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), cargar_comprobar().fuente_sha())


class ComprobarAppTests(unittest.TestCase):
    """comprobar_app.py con un zip falso (sin firma: firma=False) y unas fuentes falsas en un temporal."""

    def setUp(self):
        self.mod = cargar_comprobar()
        self.tmp = tempfile.mkdtemp(prefix="tenca-mac-app-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.fuentes = os.path.join(self.tmp, "mac")
        os.makedirs(os.path.join(self.fuentes, "lanzador"))
        self.plist = plistlib.dumps({"CFBundleIdentifier": "io.github.bastegman.tenca", "CFBundleVersion": "1",
                                     "CFBundleShortVersionString": "1"})
        self.icns = b"icns\x00\x00\x01\x00falso"
        self._escribe("lanzador/main.m", b'#define LANZADOR_VERSION "1"\n')
        self._escribe("Info.plist", self.plist)
        self._escribe("Tenca.icns", self.icns)
        self.zip = os.path.join(self.tmp, "Tenca.app.zip")
        self.instalar = os.path.join(self.tmp, "instalar.sh")

    def _escribe(self, rel, datos):
        with open(os.path.join(self.fuentes, *rel.split("/")), "wb") as f:
            f.write(datos)

    def _zip(self, version="1", plist=None, icns=None, fuente=None):
        fuente = fuente or self.mod.fuente_sha(self.fuentes)
        binario = b"\xcf\xfa\xed\xfe\x00\x00basura\x00TencaLanzador " + version.encode() + b" fuente " + \
            fuente.encode() + b"\x00mas basura"
        with zipfile.ZipFile(self.zip, "w") as z:
            z.writestr("Tenca.app/Contents/MacOS/Tenca", binario)
            z.writestr("Tenca.app/Contents/Info.plist", self.plist if plist is None else plist)
            z.writestr("Tenca.app/Contents/Resources/Tenca.icns", self.icns if icns is None else icns)
            z.writestr("Tenca.app/Contents/PkgInfo", b"APPL????")
        return self.zip

    def _instalar(self, version="1", sha=None):
        if sha is None:
            with open(self.zip, "rb") as f:
                sha = hashlib.sha256(f.read()).hexdigest()
        with open(self.instalar, "w", encoding="utf-8") as f:
            f.write(f"#!/bin/sh\nset -eu\nLANZADOR_VERSION={version}\nLANZADOR_SHA256={sha}\necho instalar\n")

    def _comprobar(self):
        return self.mod.comprobar(self.zip, instalar=self.instalar, fuentes=self.fuentes, firma=False)

    def test_ok(self):
        self._zip()
        self._instalar()
        self.assertEqual(self._comprobar(), [])

    def test_sha_distinto(self):
        self._zip()
        self._instalar(sha="ab" * 32)
        errores = self._comprobar()
        self.assertEqual(len(errores), 1, errores)
        self.assertIn("sha256 del zip", errores[0])

    def test_ceros_dice_que_falta_construir_en_la_ci(self):
        self._zip()
        self._instalar(sha="0" * 64)
        errores = self._comprobar()
        self.assertEqual(len(errores), 1, errores)
        self.assertIn("falta construir el zip en la CI (job app de .github/workflows/mac.yml)", errores[0])

    def test_info_plist_distinto(self):
        self._zip(plist=self.plist.replace(b"tenca", b"otra"))
        self._instalar()
        errores = self._comprobar()
        self.assertTrue(any("Info.plist del zip" in e for e in errores), errores)

    def test_icono_distinto(self):
        self._zip(icns=b"otro icono")
        self._instalar()
        self.assertTrue(any("Tenca.icns del zip" in e for e in self._comprobar()))

    def test_fuente_cambiada_sin_reconstruir(self):
        self._zip()
        self._instalar()
        self._escribe("lanzador/main.m", b'#define LANZADOR_VERSION "1"\n// un comentario nuevo\n')
        errores = self._comprobar()
        self.assertEqual(len(errores), 1, errores)
        self.assertIn("han cambiado sin reconstruir el zip", errores[0])
        self.assertIn("sube LANZADOR_VERSION", errores[0])

    def test_version_subida_solo_en_instalar(self):
        self._zip()
        self._instalar(version="2")
        errores = self._comprobar()
        self.assertTrue(any("CFBundleVersion" in e for e in errores), errores)
        self.assertTrue(any("el binario es la versión 1" in e for e in errores), errores)

    def test_falta_el_binario_o_su_cadena(self):
        with zipfile.ZipFile(self.zip, "w") as z:
            z.writestr("Tenca.app/Contents/Info.plist", self.plist)
            z.writestr("Tenca.app/Contents/Resources/Tenca.icns", self.icns)
        self._instalar()
        self.assertTrue(any("falta Tenca.app/Contents/MacOS/Tenca" in e for e in self._comprobar()))
        self._zip(fuente="no-es-un-sha")
        self._instalar()
        self.assertTrue(any("no lleva la cadena" in e for e in self._comprobar()))

    def test_instalar_sin_las_lineas(self):
        self._zip()
        with open(self.instalar, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nLANZADOR_VERSION=1\n")
        self.assertIn("no se puede leer instalar.sh", self._comprobar()[0])

    def test_orden_sale_con_1_y_lo_dice(self):
        self._zip()
        self._instalar(sha="0" * 64)
        r = subprocess.run([sys.executable, COMPROBAR, self.zip, "--instalar", self.instalar, "--fuentes",
                            self.fuentes], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertIn("falta construir el zip en la CI", r.stderr)


# python3 falso del venv: apunta lo que recibe en SOPORTE/registro.jsonl y se comporta según «--modo»
PYTHON_FALSO = r'''#!{python}
import json, os, signal, sys, time
REG = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, os.pardir, "registro.jsonl")


def apunta(**d):
    with open(REG, "a") as f:
        f.write(json.dumps(d) + "\n")


def nombre(h):
    return "dfl" if h == signal.SIG_DFL else "ign" if h == signal.SIG_IGN else \
        "int" if h is signal.default_int_handler else "otro"


apunta(args=sys.argv[1:], pid=os.getpid(), ppid=os.getppid(), pgid=os.getpgid(0),
       lanzador=os.environ.get("TENCA_LANZADOR"),
       lanzador_pid=os.environ.get("TENCA_LANZADOR_PID"),
       al_nacer={{s: nombre(signal.getsignal(getattr(signal, s))) for s in
                 ("SIGTERM", "SIGINT", "SIGHUP", "SIGQUIT", "SIGUSR1")}})
modo = sys.argv[sys.argv.index("--modo") + 1] if "--modo" in sys.argv else "duerme"
if modo.startswith("sale"):
    sys.exit(int(modo[4:]))


def term(n, f):  # apunta y muere por la propia señal: el lanzador debe salir con 128 + 15
    apunta(senal="TERM")
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    os.kill(os.getpid(), signal.SIGTERM)


def otra(n, f):
    apunta(senal=signal.Signals(n).name[3:])
    os._exit(128 + n)


signal.signal(signal.SIGTERM, term)
signal.signal(signal.SIGHUP, otra)
signal.signal(signal.SIGQUIT, otra)
signal.signal(signal.SIGUSR1, lambda n, f: apunta(senal="USR1"))
apunta(listo=True)
fin = time.time() + 60  # tope: si la prueba falla, no se queda vivo
while time.time() < fin:
    time.sleep(0.05)
sys.exit(9)
'''


@unittest.skipUnless(PUEDE_CONSTRUIR, "solo en macOS con clang y codesign")
class LanzadorEnMacTests(unittest.TestCase):
    """El bundle de verdad, construido en un temporal con construir_app.sh y ejecutado directamente."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="tenca-mac-lanzador-")
        env = {k: v for k, v in os.environ.items() if k != "TENCA_ARCHS"}  # universal, como en la CI
        r = subprocess.run(["bash", CONSTRUIR, os.path.join(cls.tmp, "build")], capture_output=True, text=True,
                           timeout=300, env=env)
        if r.returncode != 0:
            shutil.rmtree(cls.tmp, ignore_errors=True)
            raise AssertionError(f"construir_app.sh salió con {r.returncode}:\n{r.stdout}\n{r.stderr}")
        cls.salida_construir = r.stdout
        cls.zip = os.path.join(cls.tmp, "build", "Tenca.app.zip")
        cls.binario = os.path.join(cls.tmp, "build", "Tenca.app", "Contents", "MacOS", "Tenca")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="home-", dir=self.tmp)
        self.soporte = os.path.join(self.home, SOPORTE_REL)
        self.registro = os.path.join(self.soporte, "registro.jsonl")
        self.env = dict(os.environ, HOME=self.home, TENCA_SIN_DIALOGO="1")
        self.hijos = []
        self.addCleanup(self._matar_hijos)

    def _matar_hijos(self):
        for pid in self.hijos:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    def _instalar_falso(self, arranque=True):
        bin_ = os.path.join(self.soporte, "venv", "bin")
        os.makedirs(bin_)
        python = os.path.join(bin_, "python3")
        with open(python, "w", encoding="utf-8") as f:
            f.write(PYTHON_FALSO.format(python=sys.executable))
        os.chmod(python, 0o755)
        if arranque:
            with open(os.path.join(self.soporte, "arranque.py"), "w", encoding="utf-8") as f:
                f.write("# arranque falso: el python3 falso no lo lee\n")

    def _registro(self):
        if not os.path.isfile(self.registro):
            return []
        with open(self.registro, encoding="utf-8") as f:
            return [json.loads(ln) for ln in f if ln.strip()]

    def _esperar(self, cond, tope=20):
        fin = time.time() + tope
        while time.time() < fin:
            if cond():
                return True
            time.sleep(0.05)
        return False

    def _ejecutar(self, *args):
        r = subprocess.run([self.binario, *args], env=self.env, capture_output=True, text=True, timeout=30)
        self.hijos += [e["pid"] for e in self._registro() if "pid" in e]
        return r

    def test_zip_construido_pasa_comprobar_app(self):
        self.assertIn("designated => cdhash", self.salida_construir)
        with open(self.zip, "rb") as f:
            sha = hashlib.sha256(f.read()).hexdigest()
        instalar = os.path.join(self.home, "instalar.sh")
        with open(instalar, "w", encoding="utf-8") as f:
            f.write(f"LANZADOR_VERSION={version_de_main_m()}\nLANZADOR_SHA256={sha}\n")
        r = subprocess.run([sys.executable, COMPROBAR, self.zip, "--instalar", instalar], capture_output=True,
                           text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_sin_instalar_sale_con_3_y_lo_dice(self):
        r = self._ejecutar()
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("Tenca no está instalada del todo", r.stderr)
        self.assertIn("venv/bin/python3", r.stderr)
        self._instalar_falso(arranque=False)
        r = self._ejecutar()
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("arranque.py", r.stderr)
        self.assertEqual(self._registro(), [])  # no llegó a lanzar nada

    def test_sale_con_el_codigo_del_hijo(self):
        self._instalar_falso()
        for codigo in (0, 7, 3):
            with self.subTest(codigo=codigo):
                r = self._ejecutar("--modo", f"sale{codigo}")
                self.assertEqual(r.returncode, codigo, r.stderr)
                if codigo == 3:  # el hijo dice «instalación incompleta»: el mismo aviso (aquí, por stderr)
                    self.assertIn("Tenca no está instalada del todo", r.stderr)
                    self.assertIn("arranque.py salió con 3", r.stderr)

    def test_lanza_python_como_hijo_y_le_reenvia_las_senales(self):
        self._instalar_falso()
        arranque = os.path.join(self.soporte, "arranque.py")
        for senal, rc in ((signal.SIGTERM, 128 + 15), (signal.SIGINT, 128 + 2), (signal.SIGHUP, 128 + 1),
                          (signal.SIGQUIT, 128 + 3)):
            with self.subTest(senal=senal.name):
                if os.path.exists(self.registro):
                    os.remove(self.registro)
                p = subprocess.Popen([self.binario, "-psn_0_4242", "--modo", "duerme", "otro"], env=self.env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
                try:
                    self.assertTrue(self._esperar(lambda: any(e.get("listo") for e in self._registro())),
                                    "el python3 falso no arrancó")
                    inicio = self._registro()[0]
                    self.hijos.append(inicio["pid"])
                    self.assertEqual(inicio["args"], [arranque, "--modo", "duerme", "otro"])  # sin -psn_*
                    self.assertEqual(inicio["ppid"], p.pid)  # hijo directo del lanzador
                    self.assertEqual(inicio["pgid"], inicio["pid"])  # en su propio grupo de procesos
                    self.assertEqual(inicio["lanzador"], version_de_main_m())
                    self.assertEqual(inicio["lanzador_pid"], str(p.pid))
                    # nace con la acción por defecto en las cuatro (Python pone la suya en SIGINT) y SIGUSR1 ignorada
                    self.assertEqual(inicio["al_nacer"], {"SIGTERM": "dfl", "SIGINT": "int", "SIGHUP": "dfl",
                                                          "SIGQUIT": "dfl", "SIGUSR1": "ign"})
                    os.kill(p.pid, senal)
                    _, err = p.communicate(timeout=20)
                    self.assertEqual(p.returncode, rc, err)
                    if senal != signal.SIGINT:
                        self.assertIn({"senal": senal.name[3:]}, self._registro())
                    self.assertTrue(self._esperar(lambda: not _vivo(inicio["pid"]), tope=5), "el hijo sigue vivo")
                finally:
                    if p.poll() is None:
                        p.kill()
                        p.communicate(timeout=10)


def _vivo(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


if __name__ == "__main__":
    unittest.main()
