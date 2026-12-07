# -*- coding: utf-8 -*-
"""Cambio del modelo de huellas de «Quién habla»: de TitaNet small a CAM++ zh_en. Las
huellas guardadas con el anterior no se comparan con las nuevas (las dos tienen 192 valores: compararlas daría
parecidos sin sentido); cada persona conserva id, nombre, «Soy yo» y consentimiento, y sus huellas se rehacen desde el
audio de sus reuniones.

tests/voces_titanet/voces.json lo escribió el código de antes (70a3e0c, MODEL_ID de TitaNet small) con
Voices.create/remember: es el estado que deja una instalación de antes del cambio.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import unittest.mock

import numpy as np

from support import APP, HERE, server  # noqa: F401  (pone _app en sys.path)
import paquete  # noqa: E402
import voices  # noqa: E402

VIEJO = os.path.join(HERE, "voces_titanet", "voces.json")
ANTERIOR = "pyannote-seg-3.0 + nemo_en_titanet_small"


def vec(seed):
    x = np.random.default_rng(seed).standard_normal(voices.DIM)
    return (x / np.linalg.norm(x)).tolist()


class MigracionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tenca-voces-modelo-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.path = os.path.join(self.tmp, "voces.json")
        shutil.copy(VIEJO, self.path)
        with open(VIEJO, encoding="utf-8") as f:
            self.antes = json.loads(voices.unprotect(f.read().strip()).decode("utf-8"))

    def test_el_fichero_es_del_modelo_de_antes(self):
        self.assertEqual(self.antes["modelo"], ANTERIOR)
        self.assertNotEqual(voices.MODEL_ID, ANTERIOR)
        self.assertEqual(sum(len(p["huellas"]) for p in self.antes["personas"]), 4)

    def test_se_conservan_las_personas_y_las_huellas_pasan_a_rehacer(self):
        v = voices.Voices(self.path)
        self.assertIsNone(v.error)
        antes = {p["id"]: p for p in self.antes["personas"]}
        ahora = {p["id"]: p for p in v.personas()}
        self.assertEqual(set(ahora), set(antes))
        for pid, p in antes.items():
            q = ahora[pid]
            for k in ("nombre", "es_usuario", "consentimiento", "creada"):
                self.assertEqual(q.get(k), p.get(k), (pid, k))
            self.assertEqual(q["huellas"], [])  # ningún vector del modelo de antes
            self.assertEqual([(x["reunion"], x["fecha"], x["segundos"]) for x in q.get("rehacer") or []],
                             [(h["reunion"], h["fecha"], h["segundos"]) for h in p["huellas"]])
        self.assertEqual((v.data["modelo"], v.data["modelo_anterior"]), (voices.MODEL_ID, ANTERIOR))
        self.assertEqual(v.data["contador"], self.antes["contador"])  # «Persona N» sigue contando desde donde iba
        self.assertEqual(len(v.pendientes()), 4)
        pub = {p["nombre"]: p for p in v.public()}
        self.assertEqual((pub["Persona Alfa"]["huellas"], pub["Persona Alfa"]["por_rehacer"]), (0, 2))

    def test_queda_escrito_y_la_copia_es_la_de_antes(self):
        voices.Voices(self.path)
        with open(self.path, encoding="utf-8") as f:
            escrito = json.loads(voices.unprotect(f.read().strip()).decode("utf-8"))
        self.assertEqual(escrito["modelo"], voices.MODEL_ID)
        self.assertFalse(any(p["huellas"] for p in escrito["personas"]))
        with open(self.path + ".bak", encoding="utf-8") as f:
            self.assertEqual(json.loads(voices.unprotect(f.read().strip()).decode("utf-8")), self.antes)
        # al volver a abrirlo no se migra otra vez (ni se pierden las por rehacer)
        with open(self.path, encoding="utf-8") as f:
            ya = f.read()
        v = voices.Voices(self.path)
        self.assertEqual(len(v.pendientes()), 4)
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(f.read(), ya)  # no se ha vuelto a escribir

    def test_una_voz_de_antes_ya_no_reconoce_a_nadie(self):
        viejo = next(p for p in self.antes["personas"] if p["nombre"] == "Persona Alfa")["huellas"][0]["vector"]
        self.assertEqual(voices.match(viejo, self.antes["personas"])["persona"] is not None, True)  # antes, sí
        v = voices.Voices(self.path)
        self.assertIsNone(voices.match(viejo, v.personas())["persona"])

    def test_rehacer_desde_el_audio_de_sus_reuniones(self):
        v = voices.Voices(self.path)
        alfa = next(p for p in v.personas() if p["nombre"] == "Persona Alfa")
        yo = v.user()
        # una reunión de Alfa sigue en disco (con su sidecar); la otra ya no; la del usuario falla al calcular
        audio = os.path.join(self.tmp, "Proyecto", "2026-11-05 Proyecto.m4a")
        os.makedirs(os.path.dirname(audio))
        open(audio, "wb").close()
        manual = {"origen": "manual", "provisional": False}
        voices.write_sidecar(voices.sidecar_path(audio), {"tramos": [{"inicio": 0, "fin": 30, "h": "h2"}],
                                                          "hablantes": {"h1": dict(manual, persona=yo["id"]),
                                                                        "h2": dict(manual, persona=alfa["id"])}})
        audio_yo = os.path.join(self.tmp, "2026-11-01 Semanal.wav")
        open(audio_yo, "wb").close()
        voices.write_sidecar(voices.sidecar_path(audio_yo), {"tramos": [],
                                                             "hablantes": {"h1": dict(manual, persona=yo["id"])}})
        calculadas = []

        def buscar(nombre):
            return [p for p in (audio, audio_yo) if os.path.basename(p) == nombre]

        def calcular(a, h, sidecar):
            calculadas.append((os.path.basename(a), h, sorted(sidecar["hablantes"])))
            if a == audio_yo:
                raise MemoryError("bad allocation")
            return vec(5), 58.0
        out = voices.rehacer_huellas(v, buscar, calcular)
        self.assertEqual(out, {"rehechas": 1, "sin_audio": 2, "fallidas": 1, "corregidas": 0})
        self.assertIn(("2026-11-05 Proyecto.m4a", "h2", ["h1", "h2"]), calculadas)
        alfa = v.find(alfa["id"])
        fecha = next(h["fecha"] for p in self.antes["personas"] for h in p["huellas"]
                     if h["reunion"] == "2026-11-05 Proyecto.m4a")
        self.assertEqual([(h["reunion"], h["fecha"], h["segundos"]) for h in alfa["huellas"]],
                         [("2026-11-05 Proyecto.m4a", fecha, 58.0)])  # con la fecha de cuando se guardó
        # la que no tiene audio y la que falló se quedan por rehacer (se vuelven a buscar la próxima vez)
        self.assertEqual(sorted(x["reunion"] for _, x in v.pendientes()),
                         ["2026-11-01 Semanal.wav", "2026-11-02 Proyecto.wav", "2026-11-03 Cliente.wav"])
        self.assertEqual(alfa["huellas"][0]["modelo"], voices.MODEL_ID)
        self.assertEqual(voices.match(vec(5), v.personas())["persona"], alfa["id"])  # y ya reconoce a Alfa
        self.assertEqual(sorted(p["nombre"] for p in v.personas()),
                         ["Persona Alfa", "Persona Beta", "Persona Gamma", "Yo"])

    def test_dos_a_la_vez_no_pierden_el_fichero(self):
        # con un .tmp compartido y la copia moviendo el fichero, 402 de 2000 dejaban solo el .bak
        for i in range(40):
            shutil.copy(VIEJO, self.path)
            barrera, errores = threading.Barrier(2), []

            def abrir():
                try:
                    barrera.wait()
                    voices.Voices(self.path)
                except Exception as e:  # pragma: no cover
                    errores.append(e)
            hilos = [threading.Thread(target=abrir) for _ in range(2)]
            for t in hilos:
                t.start()
            for t in hilos:
                t.join(10)
            self.assertEqual(errores, [])
            self.assertTrue(os.path.isfile(self.path), i)
            self.assertEqual(len(voices.Voices(self.path).personas()), 4, i)
            self.assertEqual(len(voices.Voices(self.path).pendientes()), 4, i)  # una sola migración

    def test_un_fallo_al_escribir_no_deja_copias_y_olvidar_las_borra(self):
        # el .tmp de una escritura que no se pudo poner en su sitio llevaba huellas
        v = voices.Voices(self.path)
        p = v.create("Persona Delta", consentimiento="2026-11-15T10:00:00")
        real = os.replace

        def falla(a, b):
            if str(a).endswith(".tmp"):
                raise PermissionError("antivirus")
            return real(a, b)
        with unittest.mock.patch.object(voices.os, "replace", falla):
            with self.assertRaises(PermissionError):
                v.remember(p["id"], vec(1), 30.0, "r.wav", "2026-11-15T10:00:00")
        restos = [f for f in os.listdir(self.tmp) if f.endswith(".tmp")]
        self.assertEqual(restos, [])
        with open(self.path + ".77.1.tmp", "w") as f:  # uno de una version anterior o de un cierre a mitad
            f.write("huellas")
        open(self.path + ".tmp", "w").close()
        v.forget_all()
        self.assertEqual(sorted(f for f in os.listdir(self.tmp) if f.startswith("voces.json")), ["voces.json"])

    def test_ilegible_no_se_recupera_de_la_copia_ni_se_pisa(self):
        # voces.json ilegible y apartado: la siguiente vez se empieza de cero, no con el .bak viejo
        with open(self.path, "w") as f:
            f.write("{roto")
        shutil.copy(VIEJO, self.path + ".bak")
        self.assertIsNotNone(voices.Voices(self.path).error)
        self.assertTrue(os.path.isfile(self.path + ".ilegible"))
        self.assertEqual(voices.Voices(self.path).personas(), [])
        with open(self.path + ".ilegible") as f:
            self.assertEqual(f.read(), "{roto")

    def test_sin_el_fichero_se_recupera_de_la_copia(self):
        os.replace(self.path, self.path + ".bak")  # una escritura de antes cortada entre las dos operaciones
        v = voices.Voices(self.path)
        self.assertEqual(len(v.personas()), 4)
        self.assertTrue(os.path.isfile(self.path))

    def test_una_huella_que_guarda_la_version_de_antes_tampoco_se_usa(self):
        # instalar la versión de antes sobre un voces.json ya migrado y volver a esta
        v = voices.Voices(self.path)
        alfa = next(p for p in v.personas() if p["nombre"] == "Persona Alfa")["id"]
        with open(self.path, encoding="utf-8") as f:
            data = json.loads(voices.unprotect(f.read().strip()).decode("utf-8"))
        viejo = vec(11)
        for p in data["personas"]:  # lo que añade remember() en 70a3e0c: sin «modelo»
            if p["id"] == alfa:
                p["huellas"].append({"vector": viejo, "fecha": "2026-11-20T10:00:00", "reunion": "r.wav",
                                     "segundos": 40.0})
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(voices.protect(json.dumps(data).encode("utf-8")))
        w = voices.Voices(self.path)
        self.assertEqual(w.find(alfa)["huellas"], [])
        self.assertIn("r.wav", [x["reunion"] for pid, x in w.pendientes() if pid == alfa])
        self.assertIsNone(voices.match(viejo, w.personas())["persona"])

    def test_el_hablante_es_el_que_se_puso_a_mano(self):
        # no uno que la app solo propuso (por voz, por el micro o provisional)
        data = {"hablantes": {"h1": {"persona": "p1", "origen": "huella", "provisional": True, "segundos": 60},
                              "h2": {"persona": "p1", "origen": "huella", "provisional": False, "segundos": 61},
                              "h3": {"persona": "p1", "origen": "manual", "provisional": False, "segundos": 30},
                              "h4": {"persona": "p1", "origen": "manual", "provisional": False, "segundos": 58},
                              "h5": {"persona": "p2", "origen": "manual"}}}
        self.assertEqual(voices.hablante_de(data, "p1", 57.0), "h4")  # el de segundos más cercanos
        self.assertEqual(voices.hablante_de(data, "p1", 31.0), "h3")
        self.assertIsNone(voices.hablante_de({"hablantes": {"h1": {"persona": "p1", "origen": "micro"}}}, "p1"))
        self.assertIsNone(voices.hablante_de({"hablantes": ["raro"]}, "p1"))
        self.assertIsNone(voices.hablante_de(None, "p1"))

    def test_rehacer_no_lanza_y_no_duplica(self):
        v = voices.Voices(self.path)
        alfa = next(p for p in v.personas() if p["nombre"] == "Persona Alfa")["id"]
        v.find(alfa)["rehacer"].append(dict(v.find(alfa)["rehacer"][0]))  # la misma reunión dos veces
        audio = os.path.join(self.tmp, "2026-11-02 Proyecto.wav")
        open(audio, "wb").close()
        voices.write_sidecar(voices.sidecar_path(audio), {"hablantes": {"h1": {"persona": alfa, "origen": "manual"}}})
        out = voices.rehacer_huellas(v, lambda n: [audio] if n == os.path.basename(audio) else [],
                                     lambda a, h, d: (vec(3), 40.0))
        self.assertEqual(out["rehechas"], 1)
        self.assertEqual(len(v.find(alfa)["huellas"]), 1)  # una, no dos iguales
        # una huella de otro tamaño o un sidecar raro no lanzan ni quitan la pendiente
        out = voices.rehacer_huellas(v, lambda n: [audio], lambda a, h, d: ([1.0, 2.0], 1.0))
        self.assertGreaterEqual(out["fallidas"], 1)
        self.assertIn("2026-11-05 Proyecto.m4a", [x["reunion"] for pid, x in v.pendientes() if pid == alfa])
        with open(voices.sidecar_path(audio), "w", encoding="utf-8") as f:
            f.write('{"hablantes": [1, 2]}')
        voices.rehacer_huellas(v, lambda n: [audio], lambda a, h, d: (vec(3), 40.0))
        # segundos raros en el sidecar o un vector con None tampoco lanzan
        voices.write_sidecar(voices.sidecar_path(audio), {"hablantes": {
            "h1": {"persona": alfa, "origen": "manual", "segundos": "mucho"},
            "h2": {"persona": alfa, "origen": "manual", "segundos": None}}})
        out = voices.rehacer_huellas(v, lambda n: [audio], lambda a, h, d: ([None] * voices.DIM, 40.0))
        self.assertGreaterEqual(out["fallidas"], 1)

    def test_buscar_los_audios_por_su_nombre(self):
        raiz = os.path.join(self.tmp, "Reuniones")
        for rel in ("Alfa/2026-11-02 Proyecto.wav", "Beta/2026-11-02 Proyecto.wav", ".oculta/2026-11-03 Cliente.wav",
                    "Alfa/2026-11-02 Proyecto.srt", "Papelera/nota de voz.waptt", "_app/2026-11-03 Cliente.wav"):
            os.makedirs(os.path.dirname(os.path.join(raiz, rel)), exist_ok=True)
            open(os.path.join(raiz, rel), "wb").close()
        buscar = voices.buscar_por_nombre([raiz])
        self.assertEqual(sorted(os.path.relpath(p, raiz) for p in buscar("2026-11-02 Proyecto.wav")),
                         [os.path.join(x, "2026-11-02 Proyecto.wav") for x in ("Alfa", "Beta")])
        self.assertEqual(buscar("2026-11-03 Cliente.wav"), [])  # en una carpeta oculta o en _app: no
        self.assertEqual(buscar("no.wav"), [])
        # las extensiones de la app (server.AUDIO_EXT), también en una carpeta suya que se llame «Papelera»
        self.assertEqual(len(buscar("nota de voz.waptt")), 1)
        self.assertEqual(set(voices.AUDIO_EXT), set(server.AUDIO_EXT))

    def test_fusionar_no_pierde_las_por_rehacer(self):
        v = voices.Voices(self.path)
        ids = {p["nombre"]: p["id"] for p in v.personas()}
        v.merge(ids["Persona Alfa"], ids["Persona Beta"])
        self.assertEqual(sorted(x["reunion"] for pid, x in v.pendientes() if pid == ids["Persona Alfa"]),
                         ["2026-11-02 Proyecto.wav", "2026-11-03 Cliente.wav", "2026-11-05 Proyecto.m4a"])

    def test_un_fichero_del_modelo_de_ahora_no_se_toca(self):
        v = voices.Voices(os.path.join(self.tmp, "nuevo.json"))
        p = v.create("Persona Delta", consentimiento="2026-11-15T10:00:00")
        v.remember(p["id"], vec(9), 30.0, "r.wav", "2026-11-15T10:00:00")
        w = voices.Voices(os.path.join(self.tmp, "nuevo.json"))
        self.assertEqual(len(w.find(p["id"])["huellas"]), 1)
        self.assertEqual(w.pendientes(), [])
        self.assertNotIn("modelo_anterior", w.data)


class RecordarTrasActualizarTests(unittest.TestCase):
    def test_el_subproceso_baja_el_modelo_si_falta(self):
        # «Recordar» (voices.py --fingerprint) tras actualizar, antes de ninguna identificación
        tmp = tempfile.mkdtemp(prefix="tenca-voces-recordar-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import voices\n"
                "def ensure(d, progress=None, cancelled=None):\n"
                "    raise voices.VoicesError('BAJANDO ' + d)\n"
                "voices.ensure_models = ensure\n"
                "sys.exit(voices.main(['--diarize', 'r.wav', '--out', 'r.hablantes.json', '--fingerprint', 'h1',"
                " '--data', sys.argv[2]]))")
        r = subprocess.run([sys.executable, "-c", code, APP, tmp], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 1, r.stderr)
        msgs = [json.loads(line) for line in r.stdout.splitlines() if line.strip().startswith("{")]
        self.assertIn({"type": "error", "error": "BAJANDO " + tmp}, msgs)  # en Windows, la ruta va con «\\» en el JSON


class ModeloFijadoTests(unittest.TestCase):
    def test_modelo_de_huellas_y_su_sha256(self):
        m = voices.MODELS[1]
        self.assertEqual(m["name"], "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx")
        self.assertEqual(m["size"], 28281164)
        # el del checksum.txt del release speaker-recongition-models de sherpa-onnx (15/11/2026, hasta el 19/11)
        self.assertEqual(m["sha256"], "aa3cfc16963a10586a9393f5035d6d6b57e98d358b347f80c2a30bf4f00ceba2")
        # el release se re-subio el 19/11 con otro sha256; los bytes de siempre, en la
        # copia de Hugging Face fijada por commit (una URL que no cambia), de respaldo de la copia propia
        self.assertRegex(m["urls"][1], r"^https://huggingface\.co/csukuangfj/speaker-embedding-models/resolve/"
                                       r"0743f301363dec56491a490f6d6cbc9d67f9a3bf/")
        self.assertTrue(m["urls"][1].endswith("/" + m["name"]))
        self.assertIn("campplus", voices.MODEL_ID)

    def test_primero_la_copia_propia_y_despues_el_origen(self):
        # la Release de modelos de este repo (no una de la app: su tag no es vAAAA.MM.DD-sha y no es la «latest»)
        self.assertEqual(voices.COPIA_PROPIA,
                         "https://github.com/bastegman/tenca/releases/download/modelo-voces-2026-12-07/")
        seg, emb = voices.MODELS
        self.assertEqual(seg["urls"], (
            voices.COPIA_PROPIA + "sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
            "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/"
            "sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"))
        self.assertEqual(emb["urls"], (voices.COPIA_PROPIA + emb["name"], voices.HF_HUELLAS + emb["name"]))
        for m in voices.MODELS:
            self.assertNotIn("url", m)  # una sola lista de fuentes: nada baja de una URL suelta
            # el .part se llama como el fichero: el mismo en todas las fuentes
            self.assertEqual({u.rsplit("/", 1)[1] for u in m["urls"]}, {os.path.basename(m["urls"][0])})
            self.assertTrue(all(u.startswith("https://") for u in m["urls"]), m["urls"])
        self.assertEqual(seg["sha256"], "24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488")
        self.assertIsNone(paquete.TAG_RE.fullmatch("modelo-voces-2026-12-07"))  # «Buscar actualización» no la toma

    def test_una_instalacion_de_antes_baja_el_modelo_nuevo(self):
        tmp = tempfile.mkdtemp(prefix="tenca-voces-modelos-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        d = voices.models_dir(tmp)
        os.makedirs(d)
        for name in ("segmentation.onnx", "nemo_en_titanet_small.onnx"):  # lo que dejó la app de antes
            with open(os.path.join(d, name), "wb") as f:
                f.write(b"x")
        self.assertFalse(voices.models_ready(tmp))  # el servidor llama a ensure_models al diarizar (server.py:4275)


class _Resp:
    """Lo que devuelve requests.get(..., stream=True) para la descarga de un modelo."""

    def __init__(self, data, status=200):
        self.data, self.status_code = data, status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_content(self, n):
        for i in range(0, len(self.data), n):
            yield self.data[i:i + n]


class ModeloInstaladoTests(unittest.TestCase):
    """El fichero del modelo de huellas ya instalado se comprueba (tamaño en cada
    consulta, sha256 una vez con una marca), no solo que exista. El de segmentacion sale de un tarball (su size y su
    sha256 son los del .tar.bz2): ese solo tiene que existir, como antes."""

    BUENO = b"modelo de huellas bueno " * 40

    def setUp(self):
        import hashlib
        self.tmp = tempfile.mkdtemp(prefix="tenca-voces-instalado-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.d = voices.models_dir(self.tmp)
        os.makedirs(self.d)
        seg = dict(voices.MODELS[0])
        emb = dict(voices.MODELS[1], size=len(self.BUENO), sha256=hashlib.sha256(self.BUENO).hexdigest())
        p = unittest.mock.patch.object(voices, "MODELS", (seg, emb))
        p.start()
        self.addCleanup(p.stop)
        self.seg = os.path.join(self.d, seg["name"])
        self.emb = os.path.join(self.d, emb["name"])
        with open(self.seg, "wb") as f:
            f.write(b"seg")  # el de un tarball: cualquier tamaño vale (no es el del .tar.bz2)
        self.gets = []

    def _get(self, url, **kw):
        self.gets.append(url)
        return _Resp(self.BUENO)

    def _escribe(self, data):
        with open(self.emb, "wb") as f:
            f.write(data)

    def test_instalacion_de_antes_con_el_bueno_no_se_baja_y_se_comprueba_una_vez(self):
        # el estado que deja una instalacion de c14d041: el fichero bueno, sin marca
        self._escribe(self.BUENO)
        self.assertTrue(voices.models_ready(self.tmp))
        reales = voices._sha256
        n = []
        with unittest.mock.patch("requests.get", self._get), \
                unittest.mock.patch.object(voices, "_sha256", side_effect=lambda p: n.append(p) or reales(p)):
            voices.ensure_models(self.tmp)
            voices.ensure_models(self.tmp)  # la segunda vez vale la marca: no se lee el fichero
        self.assertEqual(self.gets, [])
        self.assertEqual(n, [self.emb])
        self.assertTrue(os.path.isfile(self.emb + voices.VERIFICADO_EXT))

    def test_otro_tamano_no_esta_listo_y_se_baja_otra_vez(self):
        # p. ej. el fichero re-subido el 19/11/2026 (un byte mas) o una descarga cortada que se quedo
        self._escribe(self.BUENO + b"x")
        self.assertFalse(voices.models_ready(self.tmp))
        with unittest.mock.patch("requests.get", self._get):
            voices.ensure_models(self.tmp)
        self.assertEqual(len(self.gets), 1)
        with open(self.emb, "rb") as f:
            self.assertEqual(f.read(), self.BUENO)
        self.assertTrue(voices.models_ready(self.tmp))

    def test_mismo_tamano_otro_sha_se_quita_y_se_baja(self):
        malo = bytearray(self.BUENO)
        malo[3] ^= 1
        self._escribe(bytes(malo))
        self.assertTrue(voices.models_ready(self.tmp))  # un stat no lo ve: lo ve el subproceso antes de usarlo
        with unittest.mock.patch("requests.get", self._get):
            voices.ensure_models(self.tmp)
        self.assertEqual(len(self.gets), 1)
        with open(self.emb, "rb") as f:
            self.assertEqual(f.read(), self.BUENO)

    def test_si_el_fichero_cambia_la_marca_ya_no_vale(self):
        self._escribe(self.BUENO)
        with unittest.mock.patch("requests.get", self._get):
            voices.ensure_models(self.tmp)
        self.assertTrue(voices._verificado(self.emb, voices.MODELS[1]))
        malo = bytearray(self.BUENO)
        malo[0] ^= 1
        self._escribe(bytes(malo))
        st = os.stat(self.emb)
        os.utime(self.emb, ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9))
        self.assertFalse(voices._verificado(self.emb, voices.MODELS[1]))
        with unittest.mock.patch("requests.get", self._get):
            voices.ensure_models(self.tmp)
        self.assertEqual(len(self.gets), 1)

    def test_descarga_con_otro_sha_falla_y_no_deja_nada(self):
        def otro(url, **kw):
            return _Resp(b"y" * len(self.BUENO))
        with unittest.mock.patch("requests.get", otro):
            with self.assertRaises(voices.VoicesError):
                voices.ensure_models(self.tmp)
        self.assertEqual(sorted(os.listdir(self.d)), ["segmentation.onnx"])
        self.assertFalse(voices.models_ready(self.tmp))

    def test_el_subproceso_comprueba_siempre_antes_de_usar(self):
        # voices.py --diarize llama a ensure_models aunque models_ready diga que si (el sha256 de una instalacion
        # de antes solo se mira ahi, en prioridad baja, y no en el servidor)
        src = open(os.path.join(APP, "voices.py"), encoding="utf-8").read()
        main = src[src.index("def main("):]
        self.assertIn("        ensure_models(a.data, progress)\n", main)


def sin_red(test):
    """Hasta el final de `test`, una consulta DNS o una conexión a algo que no sea este PC falla (y el test también,
    al terminar): ninguna petición de red de verdad, ni aunque un doble se quede corto."""
    import socket
    locales = {"127.0.0.1", "::1", "localhost"}
    intentos = []
    connect, connect_ex, getaddrinfo = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def fuera(addr):
        return isinstance(addr, tuple) and addr[0] not in locales

    def guarda_connect(sock, addr, *a):
        if fuera(addr):
            intentos.append(addr[:2])
            raise OSError(f"test sin red: conexión a {addr[:2]}")
        return connect(sock, addr, *a)

    def guarda_connect_ex(sock, addr, *a):
        if fuera(addr):
            intentos.append(addr[:2])
            raise OSError(f"test sin red: conexión a {addr[:2]}")
        return connect_ex(sock, addr, *a)

    def guarda_getaddrinfo(host, *a, **k):
        if host not in locales and host is not None:
            intentos.append(host)
            raise socket.gaierror(f"test sin red: {host}")
        return getaddrinfo(host, *a, **k)
    test.addCleanup(lambda: test.assertEqual(intentos, [], "peticiones de red de verdad"))
    for nombre, f in (("connect", guarda_connect), ("connect_ex", guarda_connect_ex)):
        p = unittest.mock.patch.object(socket.socket, nombre, f)
        p.start()
        test.addCleanup(p.stop)
    p = unittest.mock.patch.object(socket, "getaddrinfo", guarda_getaddrinfo)
    p.start()
    test.addCleanup(p.stop)
    return intentos


class FuentesTests(unittest.TestCase):
    """De dónde se baja cada modelo: primero la copia propia (la Release de modelos de este repo) y, si no contesta, da
    un error o da otros bytes, el origen. En las dos se exige el sha256 anclado: una re-subida en cualquiera de las
    dos se detecta y no se usa. Si fallan las dos, un error que dice qué pasó en cada una. Sin red de verdad."""

    BUENO = b"modelo de huellas bueno " * 4000

    def setUp(self):
        import hashlib
        sin_red(self)
        self.tmp = tempfile.mkdtemp(prefix="tenca-voces-fuentes-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.d = voices.models_dir(self.tmp)
        os.makedirs(self.d)
        self.seg = dict(voices.MODELS[0])
        self.m = dict(voices.MODELS[1], size=len(self.BUENO), sha256=hashlib.sha256(self.BUENO).hexdigest())
        self.propia, self.origen = self.m["urls"]
        p = unittest.mock.patch.object(voices, "MODELS", (self.seg, self.m))
        p.start()
        self.addCleanup(p.stop)
        with open(os.path.join(self.d, self.seg["name"]), "wb") as f:
            f.write(b"seg")  # el de segmentacion ya esta: solo se baja el de huellas
        self.emb = os.path.join(self.d, self.m["name"])
        self.gets, self.logs = [], []
        p = unittest.mock.patch.object(voices, "log", self.logs.append)
        p.start()
        self.addCleanup(p.stop)

    def servir(self, por_url):
        """Un requests.get doble: por_url[url] es lo que da esa URL (bytes, un código HTTP o una excepción)."""
        def get(url, **kw):
            self.gets.append(url)
            r = por_url[url]
            if isinstance(r, BaseException):
                raise r
            return r if isinstance(r, _Resp) else (_Resp(b"", r) if isinstance(r, int) else _Resp(r))
        return unittest.mock.patch("requests.get", get)

    def instalado(self):
        with open(self.emb, "rb") as f:
            return f.read() == self.BUENO

    def restos(self):
        return sorted(n for n in os.listdir(self.d) if n.endswith(".part"))

    def test_primero_la_copia_propia(self):
        self.assertTrue(self.propia.startswith(voices.COPIA_PROPIA))
        with self.servir({self.propia: self.BUENO, self.origen: self.BUENO}):
            voices.ensure_models(self.tmp)
        self.assertEqual(self.gets, [self.propia])  # el origen ni se toca
        self.assertTrue(self.instalado())
        self.assertEqual(self.logs, [])

    def test_la_copia_con_otro_sha_no_se_usa_y_se_baja_del_origen(self):
        otro = b"y" * len(self.BUENO)  # p. ej. un fichero cambiado o una pagina de un portal de la red
        with self.servir({self.propia: otro, self.origen: self.BUENO}):
            voices.ensure_models(self.tmp)
        self.assertEqual(self.gets, [self.propia, self.origen])
        self.assertTrue(self.instalado())
        self.assertTrue(voices._verificado(self.emb, self.m))
        self.assertEqual(self.restos(), [])
        self.assertTrue(any("github.com: no coincide" in x and "se prueba en huggingface.co" in x
                            for x in self.logs), self.logs)

    def test_el_origen_con_otro_sha_tampoco(self):
        # la copia no contesta y el origen ha re-subido el fichero (lo del 19/11/2026): no se instala
        import requests
        otro = self.BUENO + b"x"
        with self.servir({self.propia: requests.ConnectionError("sin red"), self.origen: otro}):
            with self.assertRaises(voices.VoicesError) as e:
                voices.ensure_models(self.tmp)
        self.assertIn("huggingface.co: no coincide con el esperado", str(e.exception))
        self.assertFalse(os.path.exists(self.emb))
        self.assertEqual(self.restos(), [])
        self.assertFalse(voices.models_ready(self.tmp))

    def test_las_dos_con_otro_sha(self):
        with self.servir({self.propia: b"a" * 10, self.origen: b"b" * 10}):
            with self.assertRaises(voices.VoicesError) as e:
                voices.ensure_models(self.tmp)
        msg = str(e.exception)
        self.assertTrue(msg.startswith("El modelo descargado no coincide con el esperado"), msg)
        self.assertIn("github.com: no coincide", msg)
        self.assertIn("huggingface.co: no coincide", msg)
        self.assertEqual(sorted(os.listdir(self.d)), [self.seg["name"]])

    def test_si_cae_la_copia_se_usa_el_origen(self):
        import requests

        class Cortada(_Resp):  # la conexion se corta a mitad de la descarga
            def iter_content(self, n):
                yield self.data[:n]
                raise requests.exceptions.ChunkedEncodingError("conexión cortada")
        caidas = {"404": 404, "503": 503, "sin red": requests.ConnectionError("Failed to resolve 'github.com'"),
                  "lenta": requests.Timeout("read timed out"), "cortada": Cortada(self.BUENO),
                  "certificado": requests.exceptions.SSLError("certificate verify failed")}
        for caso, caida in caidas.items():
            with self.subTest(caso):
                voices._quitar(self.emb)
                del self.gets[:], self.logs[:]
                with self.servir({self.propia: caida, self.origen: self.BUENO}):
                    voices.ensure_models(self.tmp)
                self.assertEqual(self.gets, [self.propia, self.origen])
                self.assertTrue(self.instalado())
                self.assertEqual(self.restos(), [])
                self.assertEqual(len(self.logs), 1, self.logs)
                self.assertIn("se prueba en huggingface.co", self.logs[0])

    def test_si_caen_las_dos_error_claro(self):
        import requests
        import explicar
        progreso = []
        with self.servir({self.propia: requests.ConnectionError("sin red"), self.origen: 404}):
            with self.assertRaises(voices.VoicesError) as e:
                voices.ensure_models(self.tmp, lambda **k: progreso.append(k))
        msg = str(e.exception)
        self.assertEqual(msg, f"No se pudo descargar el modelo de voces {self.m['name']} (github.com: "
                              "ConnectionError; huggingface.co: HTTP 404). Comprueba la conexión y vuelve a probar "
                              "más tarde.")
        self.assertEqual(self.gets, [self.propia, self.origen])
        self.assertEqual(sorted(os.listdir(self.d)), [self.seg["name"]])  # ni .part ni marca
        self.assertFalse(voices.models_ready(self.tmp))
        self.assertEqual(explicar.explicar(msg)["accion"]["tipo"], "reintentar_descarga")  # el botón «Reintentar»
        self.assertNotIn(1.0, [k.get("frac") for k in progreso])  # no se dice «listos»

    def test_cancelar_no_prueba_el_origen(self):
        with self.servir({self.propia: self.BUENO, self.origen: self.BUENO}):
            with self.assertRaises(voices.VoicesError) as e:
                voices.ensure_models(self.tmp, cancelled=lambda: True)
        self.assertEqual(str(e.exception), "cancelado")
        self.assertEqual(self.gets, [self.propia])
        self.assertEqual(self.restos(), [])

    def test_el_tarball_de_segmentacion_tambien(self):
        # el de segmentacion sale de un .tar.bz2 (su sha256 es el del tarball): la copia rota no se usa, el origen si
        import hashlib
        import io
        import tarfile
        onnx = b"modelo de segmentacion " * 300
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:bz2") as t:
            info = tarfile.TarInfo(self.seg["member"])
            info.size = len(onnx)
            t.addfile(info, io.BytesIO(onnx))
        tar = buf.getvalue()
        seg = dict(self.seg, size=len(tar), sha256=hashlib.sha256(tar).hexdigest())
        os.remove(os.path.join(self.d, seg["name"]))
        with open(self.emb, "wb") as f:
            f.write(self.BUENO)
        with unittest.mock.patch.object(voices, "MODELS", (seg, self.m)), \
                self.servir({seg["urls"][0]: tar[:-1] + b"!", seg["urls"][1]: tar}):
            voices.ensure_models(self.tmp)
        self.assertEqual(self.gets, list(seg["urls"]))
        with open(os.path.join(self.d, seg["name"]), "rb") as f:
            self.assertEqual(f.read(), onnx)
        self.assertEqual(self.restos(), [])


class FuentesHttpTests(unittest.TestCase):
    """Lo mismo con requests de verdad contra un servidor en 127.0.0.1 (las excepciones y las redirecciones de
    requests, no las de un doble): la copia en un puerto cerrado o con un 404, el origen con una redirección como las
    de GitHub y Hugging Face. Ninguna conexión sale de este PC."""

    BUENO = b"modelo de huellas por http " * 2000

    @classmethod
    def setUpClass(cls):
        import http.server

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(h):
                if h.path.startswith("/origen/"):
                    h.send_response(302)
                    h.send_header("Location", "/cdn/" + h.path.rsplit("/", 1)[1])
                    h.end_headers()
                elif h.path.startswith("/cdn/"):
                    h.send_response(200)
                    h.send_header("Content-Length", str(len(cls.BUENO)))
                    h.end_headers()
                    h.wfile.write(cls.BUENO)
                else:
                    h.send_error(404)

            def log_message(h, *a):
                pass
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        import hashlib
        import socket
        sin_red(self)
        # sin proxy para 127.0.0.1 aunque el entorno tenga uno (la suite tambien se corre con un proxy cerrado)
        p = unittest.mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"})
        p.start()
        self.addCleanup(p.stop)
        self.tmp = tempfile.mkdtemp(prefix="tenca-voces-http-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.d = voices.models_dir(self.tmp)
        os.makedirs(self.d)
        with open(os.path.join(self.d, "segmentation.onnx"), "wb") as f:
            f.write(b"seg")
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.cerrado = f"http://127.0.0.1:{s.getsockname()[1]}"  # nadie escucha: conexion rechazada
        s.close()
        self.nombre = voices.MODELS[1]["name"]
        self.m = dict(voices.MODELS[1], size=len(self.BUENO), sha256=hashlib.sha256(self.BUENO).hexdigest())

    def bajar(self, urls):
        m = dict(self.m, urls=tuple(u + "/" + self.nombre for u in urls))
        with unittest.mock.patch.object(voices, "MODELS", (dict(voices.MODELS[0]), m)), \
                unittest.mock.patch.object(voices, "log"):
            voices.ensure_models(self.tmp)
        with open(os.path.join(self.d, self.nombre), "rb") as f:
            return f.read() == self.BUENO

    def test_copia_en_un_puerto_cerrado(self):
        self.assertTrue(self.bajar([self.cerrado + "/copia", self.base + "/origen"]))

    def test_copia_con_404(self):
        self.assertTrue(self.bajar([self.base + "/copia", self.base + "/origen"]))

    def test_las_dos_caidas(self):
        with self.assertRaises(voices.VoicesError) as e:
            self.bajar([self.cerrado + "/copia", self.base + "/nada"])
        self.assertIn("127.0.0.1: ConnectionError; 127.0.0.1: HTTP 404", str(e.exception))
        self.assertEqual(os.listdir(self.d), ["segmentation.onnx"])


if __name__ == "__main__":
    unittest.main()
