# -*- coding: utf-8 -*-
"""Lock de dependencias de macOS (mac/requirements-mac.txt) y su comprobador de ruedas (mac/comprobar_ruedas.py).

Corre en Linux, Windows y Mac: solo lee ficheros y crea dist-info falsos en un temporal, sin instalar nada."""
import contextlib
import importlib.util
import io
import os
import re
import shutil
import sys
import tempfile
import unittest

# Sin importar support: estos tests no necesitan el servidor y así no cargan _app/
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAC = os.path.join(REPO, "mac")
LOCK = os.path.join(MAC, "requirements-mac.txt")
ENTRADA = os.path.join(MAC, "requirements-mac.in")
REQ_WINDOWS = os.path.join(REPO, "requirements.txt")
PIN_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)")


def cargar_comprobador():
    spec = importlib.util.spec_from_file_location("comprobar_ruedas", os.path.join(MAC, "comprobar_ruedas.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def normalizar(nombre):
    return re.sub(r"[-_.]+", "-", nombre).lower()


def requisitos_del_lock():
    """Líneas lógicas de requisito del lock (las de continuación «\\» unidas), sin comentarios ni opciones."""
    with open(LOCK, encoding="utf-8") as f:
        texto = f.read()
    logicas = re.sub(r"\\\r?\n", " ", texto).splitlines()
    return [ln.strip() for ln in logicas if ln.strip() and not ln.lstrip().startswith(("#", "--"))]


def fijadas(ruta):
    """{nombre normalizado: versión} de las líneas «paquete==versión» de un fichero de requisitos."""
    out = {}
    with open(ruta, encoding="utf-8") as f:
        for linea in f:
            m = PIN_RE.match(linea.strip())
            if m:
                out[normalizar(m.group(1))] = m.group(2)
    return out


class LockMacTests(unittest.TestCase):
    def test_todas_las_lineas_fijadas_con_hash(self):
        reqs = requisitos_del_lock()
        self.assertGreater(len(reqs), 20)
        for r in reqs:
            self.assertRegex(r, PIN_RE, f"sin versión fijada con ==: {r[:80]}")
            self.assertIn("--hash=sha256:", r, f"sin hash: {r[:80]}")
            for h in re.findall(r"--hash=sha256:(\S+)", r):
                self.assertRegex(h, r"^[0-9a-f]{64}$", f"hash mal formado en {r[:40]}")

    def test_versiones_clave(self):
        lock = fijadas(LOCK)
        self.assertEqual(lock.get("onnxruntime"), "1.23.2")  # la última con rueda macOS x86_64
        for p in ("pyobjc-core", "pyobjc-framework-coreaudio"):
            self.assertEqual(lock.get(p), "13.1", p)
        # pyobjc-framework-AVFoundation arrastra CoreMedia 13.1, cuyas ruedas cp311-cp313 enlazan mal y no importan
        # con Python 3.12: el permiso del micro se lee con objc.loadBundle (pyobjc-core)
        for p in ("pyobjc-framework-avfoundation", "pyobjc-framework-coremedia"):
            self.assertNotIn(p, lock)
        for p in ("faster-whisper", "ctranslate2", "av", "numpy", "soundcard", "sherpa-onnx", "keyring",
                  "cryptography", "requests", "truststore"):
            self.assertIn(p, lock)

    def test_sin_paquetes_de_windows(self):
        lock = fijadas(LOCK)
        for p in ("pywin32", "pythonnet", "clr-loader"):
            self.assertNotIn(p, lock)

    def test_versiones_comunes_iguales_que_windows(self):
        lock, win = fijadas(LOCK), fijadas(REQ_WINDOWS)
        for p in ("faster-whisper", "pywebview", "sherpa-onnx"):
            self.assertIn(p, win, p)
            self.assertEqual(lock.get(p), win[p], f"{p}: macOS y Windows tienen que ir con la misma versión")

    def test_lock_respeta_la_entrada(self):
        """Lo que fija el .in está en el lock con esa versión (un lock sin regenerar tras tocar el .in falla)."""
        lock = fijadas(LOCK)
        entrada = fijadas(ENTRADA)
        self.assertIn("onnxruntime", entrada)
        for p, v in entrada.items():
            self.assertEqual(lock.get(p), v, p)

    def test_cabecera_dice_como_regenerar(self):
        with open(LOCK, encoding="utf-8") as f:
            cabecera = "".join(ln for ln in f if ln.startswith(("#", "--")))
        for trozo in ("MACOSX_DEPLOYMENT_TARGET=14.0", "--python-version 3.12", "aarch64-apple-darwin",
                      "x86_64-apple-darwin", "--generate-hashes", "uv pip sync --require-hashes", "proxy-tools"):
            self.assertIn(trozo, cabecera)


class ComprobarRuedasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cr = cargar_comprobador()

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tenca-ruedas-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def dist(self, nombre, version, *tags):
        di = os.path.join(self.tmp, f"{nombre.replace('-', '_')}-{version}.dist-info")
        os.makedirs(di)
        with open(os.path.join(di, "METADATA"), "w", encoding="utf-8") as f:
            f.write(f"Metadata-Version: 2.1\nName: {nombre}\nVersion: {version}\n\nDescripción larga\nName: otro\n")
        with open(os.path.join(di, "WHEEL"), "w", encoding="utf-8") as f:
            f.write("Wheel-Version: 1.0\nGenerator: prueba\nRoot-Is-Purelib: false\n")
            f.write("".join(f"Tag: {t}\n" for t in tags))

    def correr(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = self.cr.main([self.tmp, *args])
        return rc, out.getvalue() + err.getvalue()

    def test_suelo_14_pasa(self):
        self.dist("numpy", "2.5.5", "cp312-cp312-macosx_14_0_x86_64")
        self.assertEqual(self.correr("--arch", "x86_64")[0], 0)

    def test_mas_nueva_que_el_suelo_falla(self):
        self.dist("numpy", "2.5.5", "cp312-cp312-macosx_15_0_arm64")
        rc, salida = self.correr("--arch", "arm64")
        self.assertEqual(rc, 1)
        self.assertIn("numpy 2.5.5", salida)

    def test_suelo_configurable(self):
        self.dist("numpy", "2.5.5", "cp312-cp312-macosx_15_0_arm64")
        self.assertEqual(self.correr("--arch", "arm64", "--suelo", "15.0")[0], 0)

    def test_universal2_pasa_en_las_dos(self):
        self.dist("pyobjc-core", "13.1", "cp312-cp312-macosx_10_13_universal2")
        self.assertEqual(self.correr("--arch", "arm64")[0], 0)
        self.assertEqual(self.correr("--arch", "x86_64")[0], 0)

    def test_pura_pasa(self):
        self.dist("requests", "2.34.2", "py3-none-any")
        self.assertEqual(self.correr("--arch", "arm64")[0], 0)

    def test_otra_arquitectura_falla(self):
        self.dist("av", "19.0.2", "cp312-cp312-macosx_11_0_x86_64")
        self.assertEqual(self.correr("--arch", "arm64")[0], 1)
        self.assertEqual(self.correr("--arch", "x86_64")[0], 0)

    def test_tag_de_otro_sistema_falla(self):
        self.dist("av", "19.0.2", "cp312-cp312-manylinux_2_28_x86_64")
        self.assertEqual(self.correr("--arch", "x86_64")[0], 1)

    def test_basta_un_tag_valido(self):
        """Una rueda con varios tags la instala pip si casa uno: no falla por el de la otra arquitectura."""
        self.dist("x", "1.0", "cp312-cp312-macosx_11_0_arm64", "cp312-cp312-macosx_10_9_x86_64")
        self.assertEqual(self.correr("--arch", "x86_64")[0], 0)
        self.assertEqual(self.correr("--arch", "arm64")[0], 0)

    def escribir_lock(self, texto):
        ruta = os.path.join(self.tmp, "lock.txt")
        with open(ruta, "w", encoding="utf-8") as f:
            f.write(texto)
        return ruta

    def test_lock_igual_pasa(self):
        self.dist("jaraco.classes", "3.4.0", "py3-none-any")
        self.dist("pip", "25.0", "py3-none-any")  # herramienta del venv: no cuenta como sobrante
        lock = self.escribir_lock("# cabecera\n--only-binary :all:\njaraco-classes==3.4.0 \\\n"
                                  "    --hash=sha256:" + "0" * 64 + "\n")
        self.assertEqual(self.correr("--arch", "x86_64", "--lock", lock)[0], 0)

    def test_version_distinta_del_lock_falla(self):
        self.dist("requests", "2.34.1", "py3-none-any")
        lock = self.escribir_lock("requests==2.34.2 \\\n    --hash=sha256:" + "0" * 64 + "\n")
        rc, salida = self.correr("--arch", "x86_64", "--lock", lock)
        self.assertEqual(rc, 1)
        self.assertIn("2.34.1", salida)

    def test_falta_o_sobra_respecto_al_lock_falla(self):
        self.dist("requests", "2.34.2", "py3-none-any")
        lock = self.escribir_lock("idna==3.21\n")
        rc, salida = self.correr("--arch", "x86_64", "--lock", lock)
        self.assertEqual(rc, 1)
        self.assertIn("idna: falta", salida)
        self.assertIn("requests 2.34.2: instalada y no está en el lock", salida)

    def test_sin_dist_info_es_error_de_uso(self):
        self.assertEqual(self.correr("--arch", "x86_64")[0], 2)

    def test_python_de_un_venv(self):
        """Con el python en vez del directorio, encuentra sus site-packages (los del intérprete de los tests)."""
        dirs = self.cr.site_packages(sys.executable)
        self.assertTrue(dirs)
        self.assertTrue(all(os.path.isdir(d) for d in dirs))


if __name__ == "__main__":
    unittest.main()
