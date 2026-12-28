# -*- coding: utf-8 -*-
"""El servidor MCP de solo lectura (_app/mcp_tenca.py): el protocolo en sus dos épocas (initialize y la de
2026-07-28, sin sesión), las cinco herramientas con sus filtros, el apagado de serie (y que apagarlo corta al
momento), que nada sale de las carpetas de la app (rutas con «..», absolutas, enlaces), que no escribe nada en las
reuniones, el ajuste en la app (/api/mcp) y el servidor de verdad como subproceso, hablando por stdio."""
import hashlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from unittest import mock

from support import APP, TempTree, server, srt_text, wav_bytes

import mcp_tenca  # noqa: E402  (support ya ha puesto _app en sys.path)

MODERNA = "2026-07-28"
META = "io.modelcontextprotocol/"


def peticion(mid, metodo, params=None, moderna=False):
    msg = {"jsonrpc": "2.0", "id": mid, "method": metodo}
    if params is not None or moderna:
        msg["params"] = dict(params or {})
    if moderna:
        msg["params"]["_meta"] = {META + "protocolVersion": MODERNA, META + "clientCapabilities": {},
                                  META + "clientInfo": {"name": "cliente-moderno", "version": "1"}}
    return msg


def llamada(mid, herramienta, args=None, moderna=False):
    return peticion(mid, "tools/call", {"name": herramienta, "arguments": args or {}}, moderna)


def texto(resp):
    """(isError, lo que dice): el JSON de una herramienta ya leído, o el texto del error."""
    r = resp["result"]
    t = r["content"][0]["text"]
    return r["isError"], (t if r["isError"] else json.loads(t))


class ProtocoloTests(unittest.TestCase):
    """Sin reuniones: lo que contesta el servidor a cada mensaje."""

    def setUp(self):
        self.s = mcp_tenca.Servidor(version="2026-12-08 · abc1234")

    def test_initialize_de_la_epoca_anterior(self):
        r = self.s.manejar(peticion(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                                      "clientInfo": {"name": "Claude Code", "version": "2"}}))
        res = r["result"]
        self.assertEqual(res["protocolVersion"], "2025-06-18")  # una que conoce: la misma
        self.assertEqual(res["serverInfo"], {"name": "tenca", "title": "Tenca", "version": "2026-12-08 · abc1234"})
        self.assertEqual(res["capabilities"], {"tools": {"listChanged": False}})
        self.assertIn("read-only", res["instructions"].lower())
        self.assertEqual(self.s.cliente, "Claude Code")
        r = self.s.manejar(peticion(2, "initialize", {"protocolVersion": "1999-01-01"}))
        self.assertEqual(r["result"]["protocolVersion"], "2025-11-25")  # una que no: la más nueva de esa época
        self.assertEqual(self.s.manejar(peticion(3, "ping")), {"jsonrpc": "2.0", "id": 3, "result": {}})

    def test_discover_y_peticiones_modernas(self):
        r = self.s.manejar(peticion("d", "server/discover", moderna=True))["result"]
        self.assertEqual(r["resultType"], "complete")
        self.assertEqual(r["supportedVersions"][0], MODERNA)
        self.assertIn("2025-11-25", r["supportedVersions"])  # dual: también la de initialize
        self.assertEqual(r["capabilities"], {"tools": {}})
        self.assertEqual(r["_meta"][META + "serverInfo"]["name"], "tenca")
        self.assertEqual((r["ttlMs"], r["cacheScope"]), (0, "private"))
        lista = self.s.manejar(peticion(2, "tools/list", moderna=True))["result"]
        self.assertEqual((lista["resultType"], lista["cacheScope"]), ("complete", "private"))
        self.assertEqual(self.s.cliente, "cliente-moderno")

    def test_version_moderna_que_no_conoce(self):
        msg = peticion(1, "tools/list", moderna=True)
        msg["params"]["_meta"][META + "protocolVersion"] = "2031-01-01"
        e = self.s.manejar(msg)["error"]
        self.assertEqual(e["code"], -32022)  # UnsupportedProtocolVersionError: el cliente reintenta con otra
        self.assertEqual(e["data"]["requested"], "2031-01-01")
        self.assertIn(MODERNA, e["data"]["supported"])
        msg["params"]["_meta"][META + "protocolVersion"] = MODERNA
        del msg["params"]["_meta"][META + "clientCapabilities"]
        self.assertEqual(self.s.manejar(msg)["error"]["code"], -32602)  # falta un campo obligatorio

    def test_lista_de_herramientas(self):
        a = self.s.manejar(peticion(1, "tools/list"))["result"]["tools"]
        b = self.s.manejar(peticion(2, "tools/list", moderna=True))["result"]["tools"]
        self.assertEqual(a, b)
        nombres = [t["name"] for t in a]
        self.assertEqual(nombres, sorted(nombres))  # orden fijo (la especificación lo pide para la caché)
        self.assertEqual(set(nombres), {"list_projects", "list_meetings", "search_meetings", "get_meeting",
                                        "get_transcript"})
        for t in a:
            self.assertTrue(t["annotations"]["readOnlyHint"], t["name"])
            self.assertFalse(t["annotations"]["destructiveHint"], t["name"])
            self.assertEqual(t["inputSchema"]["type"], "object")
            self.assertTrue(t["description"])
        self.assertNotIn("audio", " ".join(nombres))

    def test_mensajes_raros(self):
        self.assertEqual(self.s.manejar(peticion(1, "resources/list"))["error"]["code"], -32601)
        self.assertEqual(self.s.manejar(peticion(1, "logging/setLevel", {"level": "info"}))["error"]["code"], -32601)
        self.assertIsNone(self.s.manejar({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertIsNone(self.s.manejar({"jsonrpc": "2.0", "method": "notifications/cancelled",
                                          "params": {"requestId": 3}}))
        self.assertIsNone(self.s.manejar({"jsonrpc": "2.0", "id": 9, "result": {}}))  # una respuesta del cliente
        self.assertEqual(self.s.manejar({"jsonrpc": "1.0", "id": 1, "method": "ping"})["error"]["code"], -32600)
        self.assertEqual(self.s.manejar([1, 2])["error"]["code"], -32600)
        self.assertEqual(self.s.manejar({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": []})
                         ["error"]["code"], -32602)

    def test_herramienta_que_no_existe_o_argumentos_malos(self):
        r = self.s.manejar(llamada(1, "delete_meeting"))
        self.assertEqual(r["error"]["code"], -32602)  # error de protocolo (especificación de tools)
        r = self.s.manejar(peticion(2, "tools/call", {"name": "list_meetings", "arguments": [1]}))
        self.assertEqual(r["error"]["code"], -32602)

    def test_entradas_que_no_tumban_el_servidor(self):
        """Un sustituto suelto en el id o en el nombre, NaN o Infinity, un anidamiento de miles de niveles y un entero
        infinito: el servidor contesta (con un error si toca), sigue vivo y por stdout solo sale JSON estricto."""
        lineas = [b'{"jsonrpc":"2.0","id":"\\ud800","method":"ping"}',
                  b'{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"\\ud800x","arguments":{}}}',
                  b'{"jsonrpc":"2.0","id":NaN,"method":"ping"}',
                  b'{"jsonrpc":"2.0","id":3,"method":"ping","params":{"x":Infinity}}',
                  b"[" * 100000 + b"]" * 100000,
                  b'{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"list_meetings",'
                  b'"arguments":{"offset":1e400}}}',
                  json.dumps(peticion(5, "ping")).encode("utf-8")]
        salida = io.BytesIO()
        mcp_tenca.servir(io.BytesIO(b"\n".join(lineas) + b"\n"), salida, self.s)

        def estricto(nombre):
            raise ValueError(nombre)
        msgs = [json.loads(l, parse_constant=estricto) for l in salida.getvalue().decode("utf-8").splitlines()]
        self.assertEqual(msgs[-1], {"jsonrpc": "2.0", "id": 5, "result": {}})  # sigue vivo
        self.assertEqual(msgs[0]["id"], "\ud800")
        self.assertEqual(msgs[1]["error"]["code"], -32602)
        self.assertEqual([m["error"]["code"] for m in msgs[2:5]], [-32700, -32700, -32700])
        r = msgs[5]["result"]  # apagado o no, nunca un error interno
        self.assertTrue(r["isError"])

    def test_servir_una_linea_por_mensaje(self):
        entrada = io.BytesIO(b"\n".join([
            json.dumps(peticion(1, "initialize", {"protocolVersion": "2025-11-25"})).encode("utf-8"),
            b"",
            b"{esto no es json",
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode("utf-8"),
            json.dumps([peticion(2, "ping"), peticion(3, "tools/list")]).encode("utf-8"),
            "\ufeff".encode("utf-8") + json.dumps(peticion(4, "ping")).encode("utf-8"),
        ]) + b"\n")
        salida = io.BytesIO()
        mcp_tenca.servir(entrada, salida, self.s)
        lineas = salida.getvalue().decode("utf-8").split("\n")
        self.assertEqual(lineas[-1], "")  # cada mensaje acaba en \n y ninguno lleva un \n dentro
        msgs = [json.loads(l) for l in lineas[:-1]]
        self.assertEqual([m.get("id") for m in msgs], [1, None, 2, 3, 4])
        self.assertEqual(msgs[1]["error"]["code"], -32700)


class _Reuniones(TempTree):
    """Una biblioteca de prueba: Alfa (con resumen, notas, quién habla y participantes sugeridos sin confirmar), Beta
    (solo .txt, participantes confirmados) y Privada (excluida para los asistentes)."""

    ALFA = "Alfa/2026-12-01 10-00 Comité de ventas.wav"
    BETA = "Beta/2026-11-20 09-30 Kickoff.m4a"
    PRIVADA = "Privada/2026-11-25 12-00 Secreta.wav"

    def setUp(self):
        super().setUp()
        self.wav(self.ALFA, seconds=2.0)
        base = os.path.join(self.root, os.path.splitext(self.ALFA)[0])
        segs = [(1, 4, "Hola, empezamos con el presupuesto del tercer trimestre."),
                (5, 9, "Ana lleva la propuesta a dirección el lunes."),
                (10, 14, "Perfecto, yo reviso el margen."),
                (15, 18, "Y el presupuesto de marketing lo vemos el jueves.")]
        self.write(self.ALFA[:-4] + ".srt", srt_text(segs))
        self.write(self.ALFA[:-4] + ".md", "---\ntitulo: Comité de ventas\nproyecto: Alfa\nworkstream: Ventas\n"
                                           "etiquetas: [presupuesto, q3]\nparticipantes: Ana Pérez, Luis Gómez "
                                           "(sugeridos por Outlook, sin confirmar)\n---\n\nMis notas: revisar el "
                                           "margen bruto.\n")
        self.write(self.ALFA[:-4] + ".resumen.md", "---\nmodelo: x\nproveedor: y\n---\n\n## Resumen\nSe revisa el "
                                                   "presupuesto del Q3.\n\n## Decisiones\n- Subir el precio un 5 %"
                                                   "\n\n## Próximos pasos\n- Ana: propuesta a dirección el lunes\n"
                                                   "- Revisar el margen\n")
        with open(base + ".hablantes.json", "w", encoding="utf-8") as f:
            json.dump({"version": 1, "tramos": [{"inicio": 0.5, "fin": 9.5, "h": "h1"},
                                                {"inicio": 9.6, "fin": 14.5, "h": "h2"},
                                                {"inicio": 14.6, "fin": 19, "h": "h3"}],
                       "hablantes": {"h1": {"persona": "p-ana"}, "h2": {"persona": "p-yo"}, "h3": {}}}, f)
        with open(os.path.join(self.data_dir, "voces.json"), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "personas": [{"id": "p-ana", "nombre": "Ana Pérez", "huellas": [[0.1, 0.2]]},
                                                  {"id": "p-yo", "nombre": "Laura", "es_usuario": True}]}, f)
        p = os.path.join(self.root, self.BETA)
        os.makedirs(os.path.dirname(p))
        with open(p, "wb") as f:
            f.write(b"\0" * 64)
        self.write(self.BETA[:-4] + ".txt", "Arranque del proyecto Beta.\nEl presupuesto queda aprobado.\n")
        self.write(self.BETA[:-4] + ".md", "---\nproyecto: Beta\nparticipantes: Elena, Jorge\n---\n")
        self.wav(self.PRIVADA, seconds=0.2)
        self.wav("Privada/Sub/2026-11-26 12-00 Otra secreta.wav", seconds=0.2)  # las de dentro, también fuera
        self.write(self.PRIVADA[:-4] + ".srt", srt_text([(0, 3, "El presupuesto secreto de la fusión.")]))
        self.ajustes({"mcp_activado": True, "mcp_excluidas": ["Privada"]})
        self.s = mcp_tenca.Servidor(version="prueba")
        self.s.manejar(peticion(0, "initialize", {"protocolVersion": "2025-11-25",
                                                  "clientInfo": {"name": "Claude Desktop"}}))

    def ajustes(self, d):
        with open(os.path.join(self.data_dir, "settings.json"), "w", encoding="utf-8") as f:
            json.dump(d, f)
        self.s = getattr(self, "s", None)
        if self.s:
            self.s.lib.at = 0  # sin esperar a que caduque el escaneo

    def usar(self, herramienta, args=None, moderna=False):
        return texto(self.s.manejar(llamada(1, herramienta, args, moderna)))


class HerramientasTests(_Reuniones):
    def test_list_meetings_y_filtros(self):
        err, r = self.usar("list_meetings")
        self.assertFalse(err)
        self.assertEqual([m["id"] for m in r["meetings"]], [self.ALFA, self.BETA])  # la más nueva primero
        self.assertEqual(r["total"], 2)  # Privada no: está excluida
        alfa = r["meetings"][0]
        self.assertEqual((alfa["title"], alfa["date"], alfa["project"], alfa["workstream"], alfa["folder"]),
                         ("Comité de ventas", "2026-12-01T10:00:00", "Alfa", "Ventas", "Alfa"))
        self.assertEqual(alfa["tags"], ["presupuesto", "q3"])
        self.assertEqual(alfa["duration"], "0:00:02")  # de la cabecera del WAV, sin leer el audio
        self.assertIsNone(r["meetings"][1]["duration"])  # un .m4a sin la caché de la app: no se decodifica
        self.assertIsNone(alfa["participants"])  # sugeridos por Outlook sin confirmar: no salen
        self.assertTrue(alfa["has_transcript"] and alfa["has_summary"] and alfa["has_notes"])
        self.assertFalse([k for m in r["meetings"] for k in m if k.startswith("_")])  # nada interno
        self.assertEqual(r["meetings"][1]["participants"], "Elena, Jorge")
        ids = lambda a: [m["id"] for m in self.usar("list_meetings", a)[1]["meetings"]]  # noqa: E731
        self.assertEqual(ids({"project": "alfa"}), [self.ALFA])  # sin mayúsculas ni tildes
        self.assertEqual(ids({"project": "Alfa", "workstream": "ventas"}), [self.ALFA])
        self.assertEqual(ids({"workstream": "Otra"}), [])
        self.assertEqual(ids({"date_from": "2026-11-21"}), [self.ALFA])
        self.assertEqual(ids({"date_to": "2026-11-30"}), [self.BETA])
        self.assertEqual(ids({"folder": "Beta"}), [self.BETA])
        self.assertEqual(ids({"text": "comite ventas"}), [self.ALFA])
        self.assertEqual(ids({"text": "jorge"}), [self.BETA])
        self.assertEqual(ids({"text": "Luis"}), [])  # un participante sin confirmar tampoco se busca
        r = self.usar("list_meetings", {"limit": 1})[1]
        self.assertEqual((len(r["meetings"]), r["next_offset"]), (1, 1))
        r = self.usar("list_meetings", {"limit": 1, "offset": 1})[1]
        self.assertEqual(([m["id"] for m in r["meetings"]], r["next_offset"]), ([self.BETA], None))
        err, msg = self.usar("list_meetings", {"date_from": "1 de diciembre"})
        self.assertTrue(err)
        self.assertIn("2026-12-31", msg)  # dice cómo tiene que ser: el modelo puede corregirlo
        err, msg = self.usar("list_meetings", {"limit": "muchas"})
        self.assertTrue(err)
        for raro in (float("inf"), float("nan"), 1e400, True, 2.5):  # un error para el modelo, no uno interno
            self.assertTrue(self.usar("list_meetings", {"offset": raro})[0], raro)

    def test_excluida_sin_mayusculas_y_con_subcarpetas(self):
        for folder, excl, sale in (("Privada", ["Privada"], True), ("Privada/Sub", ["Privada"], True),
                                   ("privada/sub/x", ["Privada/"], True), ("Privadas", ["Privada"], False),
                                   ("Otra/Privada", ["Privada"], False), (":ab12cd/Clientes", [":ab12cd"], True),
                                   ("Alfa", [], False), ("", ["Alfa"], False)):
            self.assertEqual(mcp_tenca.excluida(folder, excl), sale, (folder, excl))

    def test_list_projects(self):
        err, r = self.usar("list_projects")
        self.assertFalse(err)
        self.assertEqual([p["name"] for p in r["projects"]], ["Alfa", "Beta"])
        self.assertEqual(r["projects"][0]["workstreams"], [{"name": "Ventas", "meetings": 1}])
        self.assertEqual([c["folder"] for c in r["folders"]], ["Alfa", "Beta"])
        self.assertEqual(r["meetings_total"], 2)

    def test_get_meeting(self):
        err, r = self.usar("get_meeting", {"meeting_id": self.ALFA})
        self.assertFalse(err)
        self.assertTrue(r["summary"].startswith("## Resumen\nSe revisa el presupuesto"))
        self.assertNotIn("modelo:", r["summary"])  # sin la cabecera técnica
        self.assertEqual(r["decisions"], ["Subir el precio un 5 %"])
        self.assertEqual(r["next_steps"], ["Ana: propuesta a dirección el lunes", "Revisar el margen"])
        self.assertEqual(r["notes"], "Mis notas: revisar el margen bruto.")
        self.assertIsNone(r["participants"])
        self.assertNotIn("Luis", json.dumps(r, ensure_ascii=False))
        self.assertGreater(r["transcript_chars"], 100)
        self.assertNotIn("huellas", json.dumps(r))
        err, r = self.usar("get_meeting", {"meeting_id": self.BETA}, moderna=True)
        self.assertFalse(err)
        self.assertIsNone(r["summary"])
        self.assertEqual(r["participants"], "Elena, Jorge")

    def test_get_transcript_con_quien_habla_y_por_paginas(self):
        err, r = self.usar("get_transcript", {"meeting_id": self.ALFA})
        self.assertFalse(err)
        lineas = r["text"].strip().split("\n")
        self.assertEqual(lineas[0], "[0:00:01] Ana Pérez: Hola, empezamos con el presupuesto del tercer trimestre. "
                                    "Ana lleva la propuesta a dirección el lunes.")  # un párrafo por turno
        self.assertEqual(lineas[1], "[0:00:10] Laura: Perfecto, yo reviso el margen.")  # el usuario, con su nombre
        self.assertEqual(lineas[2], "[0:00:15] Persona 3: Y el presupuesto de marketing lo vemos el jueves.")
        self.assertIsNone(r["next_offset"])
        err, r = self.usar("get_transcript", {"meeting_id": self.BETA})
        # el .txt: sin tiempos
        self.assertEqual(r["text"], "Arranque del proyecto Beta.\nEl presupuesto queda aprobado.\n")
        # una larga, por páginas: juntas dan el texto entero y ninguna corta un párrafo
        segs = [(i * 10, i * 10 + 9, f"Frase número {i} " + "con bastante texto " * 6) for i in range(200)]
        self.write(self.BETA[:-4] + ".srt", srt_text(segs))
        entero = self.usar("get_transcript", {"meeting_id": self.BETA, "max_chars": 60000})[1]
        self.assertGreater(entero["total_chars"], 20000)
        trozos, off = [], 0
        while off is not None:
            p = self.usar("get_transcript", {"meeting_id": self.BETA, "offset": off, "max_chars": 5000})[1]
            self.assertLessEqual(len(p["text"]), 5000)
            self.assertTrue(p["text"].endswith("\n"))
            trozos.append(p["text"])
            off = p["next_offset"]
        self.assertEqual("".join(trozos), entero["text"])
        self.assertGreater(len(trozos), 4)

    def test_voces_ilegibles_sin_nombres_y_se_reintenta(self):
        """voces.json cifrado en otro equipo (o el Llavero que no contesta): «Persona N» y «Yo», sin fallar; cuando se
        puede leer, los nombres, sin esperar a que cambie el fichero."""
        mcp_tenca._VOCES.update(clave=None)
        with mock.patch("common.unprotect", side_effect=OSError("no se puede descifrar")):
            with open(os.path.join(self.data_dir, "voces.json"), "w", encoding="utf-8") as f:
                f.write("dpapi:AAAA")
            t = self.usar("get_transcript", {"meeting_id": self.ALFA})[1]["text"]
            self.assertTrue(t.startswith("[0:00:01] Persona 1: Hola"), t)
            self.assertNotIn("Ana Pérez:", t)
        with mock.patch("common.unprotect", return_value=json.dumps(
                {"personas": [{"id": "p-ana", "nombre": "Ana Pérez"}]}).encode("utf-8")):
            t = self.usar("get_transcript", {"meeting_id": self.ALFA})[1]["text"]
            self.assertTrue(t.startswith("[0:00:01] Ana Pérez: Hola"), t)
        mcp_tenca._VOCES.update(clave=None)

    def test_search_meetings(self):
        err, r = self.usar("search_meetings", {"query": "presupuesto"})
        self.assertFalse(err)
        self.assertEqual([x["id"] for x in r["results"]], [self.ALFA, self.BETA])  # Privada no, aunque lo diga
        alfa = r["results"][0]
        donde = {(h["where"], h["time"]) for h in alfa["hits"]}
        self.assertIn(("transcript", "0:00:01"), donde)
        self.assertIn(("summary", None), donde)
        self.assertNotIn("secreto", json.dumps(r, ensure_ascii=False))
        r = self.usar("search_meetings", {"query": "margen bruto"})[1]
        self.assertEqual([(x["id"], x["hits"][0]["where"]) for x in r["results"]], [(self.ALFA, "notes")])
        self.assertEqual(self.usar("search_meetings", {"query": "Luis Gómez"})[1]["results"], [])  # sin confirmar
        self.assertEqual(self.usar("search_meetings", {"query": "fusión"})[1]["results"], [])  # excluida
        r = self.usar("search_meetings", {"query": "presupuesto", "project": "Beta"})[1]
        self.assertEqual([x["id"] for x in r["results"]], [self.BETA])
        self.assertTrue(self.usar("search_meetings", {"query": "a"})[0])

    def test_busqueda_sin_bajar_resumen_ni_notas_solo_en_linea(self):
        """Un resumen o unas notas «solo en línea» (OneDrive) no se leen al buscar, porque leerlos los bajaría: se
        busca en lo demás de la reunión. Si ahí no sale, se cuenta en skipped_online_only (como una transcripción
        «solo en línea»); si sale, va en los resultados y no se cuenta como saltada."""
        resumen = os.path.join(self.root, self.ALFA[:-4] + ".resumen.md")
        notas = os.path.join(self.root, self.ALFA[:-4] + ".md")
        mismo = lambda a, b: os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))  # noqa
        for lejos, termino, donde in ((resumen, "precio", "summary"), (notas, "margen bruto", "notes")):
            with self.subTest(donde):
                leidos = []
                leer = mcp_tenca.leer

                def espia(path, base):
                    leidos.append(path)
                    return leer(path, base)
                with mock.patch.object(mcp_tenca, "_solo_en_linea", lambda p, l=lejos: mismo(p, l)), \
                        mock.patch.object(mcp_tenca, "leer", espia):
                    self.s.lib.at = 0
                    err, r = self.usar("search_meetings", {"query": termino})
                    self.assertFalse(err)
                    self.assertEqual(r["results"], [])  # solo estaba en ese fichero
                    self.assertEqual(r.get("skipped_online_only"), 1)
                    self.assertFalse([p for p in leidos if p and mismo(p, lejos)])
                    r = self.usar("search_meetings", {"query": "margen"})[1]  # lo demás de Alfa sí se busca
                    self.assertEqual([x["id"] for x in r["results"]], [self.ALFA])
                    self.assertNotIn("skipped_online_only", r)  # sale en los resultados: no se saltó
                    self.assertNotIn(donde, {h["where"] for h in r["results"][0]["hits"]})
                    self.assertIn("transcript", {h["where"] for h in r["results"][0]["hits"]})
        self.s.lib.at = 0
        self.assertNotIn("skipped_online_only", self.usar("search_meetings", {"query": "precio"})[1])

    def test_audio_de_menos_de_un_segundo_no_dura_cero(self):
        """Un audio de 0,4 s dura «0:00:01», no «0:00:00» (que parecería vacío); los momentos de la transcripción
        siguen truncando: un turno que empieza a los 0,4 s empieza en «0:00:00»."""
        corta = "Gamma/2026-12-02 08-00 Prueba corta.wav"
        self.wav(corta, seconds=0.4)
        self.s.lib.at = 0
        r = self.usar("get_meeting", {"meeting_id": corta})[1]
        self.assertEqual(r["duration"], "0:00:01")
        self.assertEqual(mcp_tenca._hms(0.4), "0:00:00")

    def test_secciones_del_resumen(self):
        """El formato del resumen de la app (engines): casillas en los próximos pasos y «Ninguna clara»."""
        r = mcp_tenca.secciones("## Resumen\nAlgo.\n\n## Decisiones\nNinguna clara\n\n## Próximos pasos\n"
                                "- [ ] Ana: propuesta — lunes [00:05]\n- [x] Luis: margen [01:10]\n\n"
                                "## Participantes\n- Ana (ventas)\n")
        self.assertEqual(r, {"decisions": [], "next_steps": ["Ana: propuesta — lunes [00:05]", "Luis: margen [01:10]"]})
        r = mcp_tenca.secciones("**Decisions:**\n1. Ship it\n\n### Next steps\n* None\n")
        self.assertEqual(r, {"decisions": ["Ship it"], "next_steps": []})
        self.assertEqual(mcp_tenca.secciones(None), {})

    def test_audio_en_la_papelera_sigue_siendo_reunion(self):
        """Una reunión cuyo audio ya se mandó a la papelera (conservar.py) conserva sus textos: se lee igual."""
        os.remove(os.path.join(self.root, self.ALFA))
        self.write(self.ALFA[:-4] + ".audio.json", json.dumps({"fase": "borrado", "ext": ".wav",
                                                               "duracion_s": 1800, "borrado": "2026-12-04T10:00"}))
        self.s.lib.at = 0
        r = self.usar("get_meeting", {"meeting_id": self.ALFA})[1]
        self.assertTrue(r["audio_deleted"])
        self.assertEqual(r["duration"], "0:30:00")
        self.assertEqual(r["decisions"], ["Subir el precio un 5 %"])


class SeguridadTests(_Reuniones):
    def test_apagado_de_serie(self):
        self.assertIs(server.DEFAULT_SETTINGS["mcp_activado"], False)
        self.assertEqual(server.DEFAULT_SETTINGS["mcp_excluidas"], [])
        self.ajustes({})  # una instalación sin tocar nada
        with mock.patch.object(mcp_tenca.biblioteca, "scan", side_effect=AssertionError("ha mirado el disco")):
            for h, a in (("list_meetings", {}), ("get_meeting", {"meeting_id": self.ALFA}),
                         ("search_meetings", {"query": "presupuesto"}), ("list_projects", {})):
                err, msg = self.usar(h, a)
                self.assertTrue(err, h)
                self.assertIn("turned off", msg)
        self.assertFalse(os.path.exists(os.path.join(self.data_dir, mcp_tenca.REGISTRO)))  # ni un acceso
        # tools/list sí: la app de IA enseña qué podría hacer, y la llamada dice cómo encenderlo
        self.assertEqual(len(self.s.manejar(peticion(5, "tools/list"))["result"]["tools"]), 5)
        self.ajustes({"mcp_activado": "true"})  # solo True de verdad enciende
        self.assertTrue(self.usar("list_meetings")[0])

    def test_apagarlo_corta_al_momento(self):
        self.assertFalse(self.usar("list_meetings")[0])
        self.ajustes({"mcp_activado": False})  # sin reiniciar el proceso ni esperar a la caché
        err, msg = self.usar("get_transcript", {"meeting_id": self.ALFA})
        self.assertTrue(err)
        self.assertIn("turned off", msg)

    def test_solo_ids_de_la_biblioteca(self):
        fuera = os.path.join(self.tmp, "fuera.srt")
        with open(fuera, "w", encoding="utf-8") as f:
            f.write("1\n00:00:00,000 --> 00:00:01,000\nCONTRASEÑA DEL BANCO\n")
        for mid in ("../fuera.wav", "Alfa/../../fuera.wav", fuera[:-4] + ".wav", "/etc/passwd", "C:\\Windows\\win.ini",
                    ":zzzzzz/a.wav", self.PRIVADA, "Privada", "Alfa", self.ALFA[:-4] + ".srt", "", "   "):
            for h in ("get_meeting", "get_transcript"):
                err, msg = self.usar(h, {"meeting_id": mid})
                self.assertTrue(err, (h, mid))
                self.assertNotIn("CONTRASEÑA", msg)
        self.assertTrue(self.usar("get_meeting", {"meeting_id": 42})[0])
        self.assertTrue(self.usar("get_meeting", {})[0])

    def _enlace(self, destino, enlace):
        try:
            os.symlink(destino, enlace, target_is_directory=os.path.isdir(destino))
        except (OSError, NotImplementedError) as e:  # Windows sin el modo de desarrollador
            self.skipTest(f"sin enlaces simbólicos aquí ({e.__class__.__name__})")

    def test_enlaces_que_salen_de_la_carpeta(self):
        secreto = os.path.join(self.tmp, "secreto")
        os.makedirs(secreto)
        with open(os.path.join(secreto, "notas.srt"), "w", encoding="utf-8") as f:
            f.write("1\n00:00:00,000 --> 00:00:01,000\nCONTRASEÑA DEL BANCO\n")
        with open(os.path.join(secreto, "2026-12-03 10-00 Otra.wav"), "wb") as f:
            f.write(wav_bytes(0.1))
        with open(os.path.join(secreto, "2026-12-03 10-00 Otra.srt"), "w", encoding="utf-8") as f:
            f.write("1\n00:00:00,000 --> 00:00:01,000\nCONTRASEÑA DEL BANCO\n")
        # la transcripción de una reunión de verdad, cambiada por un enlace a un fichero de fuera
        srt = os.path.join(self.root, self.ALFA[:-4] + ".srt")
        os.remove(srt)
        self._enlace(os.path.join(secreto, "notas.srt"), srt)
        # y una carpeta entera enlazada desde dentro
        self._enlace(secreto, os.path.join(self.root, "Atajo"))
        self.s.lib.at = 0
        ids = [m["id"] for m in self.usar("list_meetings")[1]["meetings"]]
        self.assertNotIn("Atajo/2026-12-03 10-00 Otra.wav", ids)  # el escaneo no entra en carpetas enlazadas
        err, msg = self.usar("get_transcript", {"meeting_id": self.ALFA})
        self.assertTrue(err)
        self.assertIn("outside", msg)
        self.assertNotIn("CONTRASEÑA", msg)
        r = self.usar("search_meetings", {"query": "contraseña"})[1]
        self.assertEqual(r["results"], [])
        self.assertNotIn("CONTRASEÑA", json.dumps(self.usar("get_meeting", {"meeting_id": self.ALFA})))

    def test_carpeta_vinculada(self):
        fuera = os.path.join(self.tmp, "OneDrive Proyecto")
        os.makedirs(fuera)
        with open(os.path.join(fuera, "2026-12-05 16-00 Cliente.wav"), "wb") as f:
            f.write(wav_bytes(0.1))
        with open(os.path.join(fuera, "2026-12-05 16-00 Cliente.txt"), "w", encoding="utf-8") as f:
            f.write("Reunión con el cliente.\n")
        self.ajustes({"mcp_activado": True, "links": [{"path": fuera, "name": "Proyecto Gamma"}]})
        m = self.usar("list_meetings", {"folder": "Proyecto Gamma"})[1]["meetings"]
        self.assertEqual(len(m), 1)
        self.assertTrue(m[0]["id"].startswith(":"))
        self.assertEqual(m[0]["folder"], "Proyecto Gamma")
        self.assertEqual(self.usar("get_transcript", {"meeting_id": m[0]["id"]})[1]["text"],
                         "Reunión con el cliente.\n")
        self.ajustes({"mcp_activado": True, "links": [{"path": fuera, "name": "Proyecto Gamma"}],
                      "mcp_excluidas": [m[0]["folder_id"]]})
        self.assertEqual(self.usar("list_meetings", {"folder": "Proyecto Gamma"})[1]["meetings"], [])

    def test_no_escribe_nada_en_las_reuniones(self):
        def foto(base):
            out = {}
            for d, _, fs in os.walk(base):
                for n in fs:
                    p = os.path.join(d, n)
                    with open(p, "rb") as f:
                        out[os.path.relpath(p, base)] = (os.stat(p).st_mtime_ns, hashlib.sha256(f.read()).hexdigest())
            return out
        antes, datos = foto(self.root), foto(self.data_dir)
        for h, a in (("list_projects", {}), ("list_meetings", {}), ("search_meetings", {"query": "presupuesto"}),
                     ("get_meeting", {"meeting_id": self.ALFA}), ("get_transcript", {"meeting_id": self.ALFA}),
                     ("get_meeting", {"meeting_id": self.BETA})):
            self.assertFalse(self.usar(h, a)[0], h)
        self.assertEqual(foto(self.root), antes)
        despues = foto(self.data_dir)
        # solo su registro de accesos y qué se veía con las excluidas en su sitio
        self.assertEqual(set(despues) - set(datos), {mcp_tenca.REGISTRO, mcp_tenca.FOTO})
        self.assertEqual({k: v for k, v in despues.items() if k in datos}, datos)

    def test_excluida_tampoco_por_un_enlace_ni_vinculada_por_otro_camino(self):
        """La exclusión es de la carpeta de verdad. Un enlace a una reunión de una excluida, o la excluida
        vinculada con otra ruta (un enlace o con otras mayúsculas), no la enseñan."""
        privada = os.path.join(self.root, "Privada")
        base_secreta = os.path.join(privada, os.path.basename(self.PRIVADA)[:-4])
        os.makedirs(os.path.join(self.root, "Publica"))
        alias = os.path.join(self.root, "Publica", "2026-11-29 10-00 Alias")
        self._enlace(base_secreta + ".wav", alias + ".wav")
        self._enlace(base_secreta + ".srt", alias + ".srt")
        atajo = os.path.join(self.tmp, "AtajoPrivada")
        self._enlace(privada, atajo)
        # una reunión de verdad en una carpeta visible, con la transcripción enlazada a la de una excluida
        mixta = os.path.join(self.root, "Publica", "2026-11-30 10-00 Mixta")
        with open(mixta + ".wav", "wb") as f:
            f.write(wav_bytes(0.1))
        self._enlace(base_secreta + ".srt", mixta + ".srt")
        self.ajustes({"mcp_activado": True, "mcp_excluidas": ["privada"],
                      "links": [{"path": atajo, "name": "Atajo"}]})
        ids = [m["id"] for m in self.usar("list_meetings")[1]["meetings"]]
        self.assertEqual(ids, [self.ALFA, "Publica/2026-11-30 10-00 Mixta.wav", self.BETA])  # la más nueva primero
        self.assertEqual(self.usar("search_meetings", {"query": "fusión"})[1]["results"], [])
        for mid in ("Publica/2026-11-29 10-00 Alias.wav", "Publica/2026-11-30 10-00 Mixta.wav"):
            err, msg = self.usar("get_transcript", {"meeting_id": mid})
            self.assertTrue(err)
            self.assertNotIn("fusión", msg)
        self.assertEqual([c["folder"] for c in self.usar("list_projects")[1]["folders"]], ["Alfa", "Beta", "Publica"])

    def test_sugeridos_escritos_de_otra_forma_tampoco(self):
        """«Participantes:», «participantes :» o una cabecera que no se reconoce (otro programa, a mano): los
        sugeridos sin confirmar no salen en la búsqueda ni en las notas."""
        self.write(self.BETA[:-4] + ".md", "---\nParticipantes: Ana Sugerida2 (sugeridos por Outlook, sin confirmar)\n"
                                           "---\n\nNotas de Beta.\n")
        self.write(self.ALFA[:-4] + ".md", "---\ntitulo: P4\nparticipantes : Ana Sugerida3 (sugeridos por Teams, sin "
                                           "confirmar)\nUna línea sin dos puntos\n---\nnotas sugerida\n")
        self.s.lib.at = 0
        r = self.usar("search_meetings", {"query": "sugerida"})[1]
        self.assertNotIn("Ana Sugerida", json.dumps(r, ensure_ascii=False))
        self.assertEqual([h["text"] for x in r["results"] for h in x["hits"]], ["notas sugerida"])
        for mid in (self.ALFA, self.BETA):
            g = self.usar("get_meeting", {"meeting_id": mid})[1]
            self.assertNotIn("Ana Sugerida", json.dumps(g, ensure_ascii=False))
        self.assertIn("Notas de Beta.", self.usar("get_meeting", {"meeting_id": self.BETA})[1]["notes"])

    def test_excluida_en_otra_forma_unicode(self):
        """La carpeta en NFD en el disco (Mac) y la exclusión en NFC (o al revés)."""
        nfd = unicodedata.normalize("NFD", "Reunión")
        self.wav(f"{nfd}/2026-11-21 10-00 Acentos.wav", seconds=0.2)
        self.write(f"{nfd}/2026-11-21 10-00 Acentos.srt", srt_text([(0, 2, "texto acentos")]))
        self.ajustes({"mcp_activado": True, "mcp_excluidas": [unicodedata.normalize("NFC", "Reunión")]})
        self.assertEqual(self.usar("search_meetings", {"query": "acentos"})[1]["results"], [])

    def test_hablantes_raros_no_dejan_la_reunion_ilegible(self):
        """Un .hablantes.json editado a mano o de otra versión: la transcripción sale sin quién habla."""
        base = os.path.join(self.root, self.ALFA[:-4])
        for raro in ({"tramos": [{"inicio": "x", "fin": 2, "h": "h1"}]}, {"tramos": [{"inicio": 0, "h": "h1"}]},
                     {"tramos": [{"inicio": 0, "fin": 2, "h": "h1"}], "hablantes": [1]},
                     {"tramos": [{"inicio": 0, "fin": 9, "h": ["x"]}]}):
            with open(base + ".hablantes.json", "w", encoding="utf-8") as f:
                json.dump(raro, f)
            err, r = self.usar("get_transcript", {"meeting_id": self.ALFA})
            self.assertFalse(err, (raro, r))
            self.assertTrue(r["text"].startswith("[0:00:01] Hola"), r["text"][:80])
            self.assertFalse(self.usar("get_meeting", {"meeting_id": self.ALFA})[0])

    def test_resumen_y_notas_enormes_con_tope(self):
        """get_meeting no devuelve megas de una vez: el resumen y las notas, con tope y la marca de que sigue."""
        self.write(self.ALFA[:-4] + ".resumen.md", "## Resumen\n" + "palabra " * 400000)
        self.write(self.ALFA[:-4] + ".md", "---\ntitulo: X\n---\n" + "nota " * 400000)
        self.s.lib.at = 0
        err, r = self.usar("get_meeting", {"meeting_id": self.ALFA})
        self.assertFalse(err)
        for k in ("summary", "notes"):
            self.assertLess(len(r[k]), mcp_tenca.MAX_CHARS + 100)
            self.assertIn("truncated", r[k][-60:])

    def test_registro_de_accesos(self):
        self.usar("get_meeting", {"meeting_id": self.ALFA})
        self.usar("search_meetings", {"query": "presupuesto"})
        self.usar("get_meeting", {"meeting_id": "../x.wav"})
        ult = mcp_tenca.ultimos_accesos(self.data_dir)
        self.assertEqual([(a["herramienta"], a["ok"]) for a in ult],
                         [("get_meeting", False), ("search_meetings", True), ("get_meeting", True)])
        self.assertEqual(ult[2]["reunion"], self.ALFA)
        self.assertEqual(ult[2]["cliente"], "Claude Desktop")
        self.assertEqual(ult[1]["busqueda"], "presupuesto")
        with open(os.path.join(self.data_dir, mcp_tenca.REGISTRO), encoding="utf-8") as f:
            crudo = f.read()
        self.assertNotIn("dirección", crudo)  # qué se leyó, nunca el texto leído
        with mock.patch.object(mcp_tenca, "REGISTRO_MAX", 600):  # crece hasta el tope y se queda con lo último
            for _ in range(30):
                self.usar("list_projects")
        tam = os.path.getsize(os.path.join(self.data_dir, mcp_tenca.REGISTRO))
        self.assertLess(tam, 800)
        self.assertEqual(mcp_tenca.ultimos_accesos(self.data_dir, 1)[0]["herramienta"], "list_projects")


class FaltaUnaExcluidaTests(_Reuniones):
    """Una carpeta excluida que ya no está en su sitio puede ser cualquiera de las nuevas: hasta que vuelva o se
    confirme en Ajustes, los asistentes solo ven lo que ya veían."""
    NUEVA = "Confidencial/2026-11-25 12-00 Secreta.wav"

    def setUp(self):
        super().setUp()
        self.app = server.App.__new__(server.App)
        self.app.settings = server.Store(os.path.join(self.data_dir, "settings.json"), server.DEFAULT_SETTINGS)
        p = mock.patch.object(server, "log")
        p.start()
        self.addCleanup(p.stop)

    def ids(self):
        self.s.lib.at = 0
        err, r = self.usar("list_meetings")
        self.assertFalse(err, r)
        return [m["id"] for m in r["meetings"]], "notice" in r

    def renombrar(self, de, a):  # fuera de Tenca: los ajustes no se enteran
        os.rename(os.path.join(self.root, de), os.path.join(self.root, a))

    def test_renombrada_fuera_de_tenca_no_se_ve_hasta_confirmarlo(self):
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], False))
        self.renombrar("Privada", "Confidencial")
        self.wav("Alfa/2026-12-02 10-00 Otra.wav", seconds=0.1)
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], True))  # lo de antes, sí; lo nuevo, nada
        self.assertEqual(self.usar("search_meetings", {"query": "fusión"})[1]["results"], [])
        self.assertEqual([c["folder"] for c in self.usar("list_projects")[1]["folders"]], ["Alfa", "Beta"])
        for h in ("get_meeting", "get_transcript"):
            err, msg = self.usar(h, {"meeting_id": self.NUEVA})
            self.assertTrue(err)
            self.assertIn("No meeting with id", msg)
            self.assertIn("Settings", msg)
            self.assertNotIn("fusión", msg)
        self.s = mcp_tenca.Servidor()  # la app de IA se cierra y se abre: igual
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], True))
        st = self.app.mcp_ajuste(None)
        self.assertEqual((st["faltan"], st["conocidas"]),
                         ([{"path": "Privada", "nombre": "Privada"}], ["Alfa", "Beta"]))
        # cambiar otra casilla no la olvida; se marca la nueva y se confirma
        self.app.mcp_ajuste({"excluidas": ["Privada", "Confidencial"]})
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], True))
        st = self.app.mcp_ajuste({"revisadas": ["Privada"]})
        self.assertEqual((st["excluidas"], st["faltan"]), (["Privada", "Confidencial"], []))
        self.assertEqual(self.ids(), (["Alfa/2026-12-02 10-00 Otra.wav", self.ALFA, self.BETA], False))

    def test_dada_por_buena_sigue_excluida_cuando_vuelve(self):
        """El disco no estaba conectado, se pulsa «Ya está revisado» y luego vuelve: no se ve. Y si vuelve a faltar,
        se vuelve a avisar."""
        self.ids()
        self.renombrar("Privada", "../Privada desconectada")
        self.assertTrue(self.ids()[1])
        self.app.mcp_ajuste({"revisadas": ["Privada"]})
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], False))
        self.renombrar("../Privada desconectada", "Privada")
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], False))
        self.renombrar("Privada", "Confidencial")
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], True))

    def test_movida_mientras_se_escanea(self):
        """El escaneo ya ha pasado por Privada y se mueve a una carpeta que aún no ha mirado."""
        os.makedirs(os.path.join(self.root, "Zeta"))
        for con_foto, ven in ((False, []), (True, [self.ALFA, self.BETA])):
            with self.subTest(con_foto=con_foto):
                if con_foto:
                    self.renombrar("Zeta/Archivo", "Privada")
                    self.ids()
                self.movida_al_escanear(ven)

    def movida_al_escanear(self, ven):
        real, hecho = os.scandir, []

        def scandir(p):
            if os.path.basename(str(p)) == "Zeta" and not hecho:
                hecho.append(1)
                self.renombrar("Privada", "Zeta/Archivo")
            return sorted(real(p), key=lambda e: e.name)  # Zeta, la última
        with mock.patch.object(mcp_tenca.biblioteca.os, "scandir", scandir):
            r = self.ids()
        self.assertEqual((hecho, r), ([1], (ven, True)))
        self.assertEqual(self.ids(), (ven, True))

    def test_excluida_en_ajustes_y_recreada_antes_de_la_primera_lectura(self):
        """Lo que se marca en Ajustes queda apuntado ya, sin esperar a que un asistente lea."""
        self.ids()
        self.app.mcp_ajuste({"excluidas": ["Privada", "Beta"]})
        self.renombrar("Beta", "Beta 2")
        os.makedirs(os.path.join(self.root, "Beta"))
        self.assertEqual(self.ids(), ([self.ALFA], True))

    def test_excluir_se_guarda_aunque_no_se_pueda_apuntar(self):
        with mock.patch.object(mcp_tenca, "guardar_foto", side_effect=PermissionError("ocupado")), \
                mock.patch("app_ajustes.log_exc"):
            self.assertEqual(self.app.mcp_ajuste({"excluidas": ["Privada", "Beta"]})["excluidas"], ["Privada", "Beta"])

    def test_recien_actualizada_abrir_la_app_ya_las_apunta(self):
        self.app.mcp_ajuste(None)
        self.renombrar("Privada", "Confidencial")
        os.makedirs(os.path.join(self.root, "Privada"))
        self.assertEqual(self.ids(), ([], True))

    def test_guardar_ajustes_con_el_arbol_de_antes_no_la_da_por_buena(self):
        """Renombrada en Tenca con Ajustes abierto en otra ventana, que aún manda el nombre viejo."""
        self.ids()
        self.renombrar("Privada", "Reservada")
        self.app._rename_refs("Privada", "Reservada", folder=True)
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], False))
        self.app.mcp_ajuste({"excluidas": ["Privada"]})
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], True))

    def test_con_los_nombres_cambiados_no_se_lee_la_otra(self):
        """Dos reuniones con el mismo nombre de fichero: la carpeta que ocupa el sitio de una visible no es ella."""
        self.wav("Alfa/audio.wav", seconds=0.1)
        self.wav("Privada/audio.wav", seconds=0.1)
        self.write("Privada/audio.srt", srt_text([(0, 3, "Lo de la fusión.")]))
        self.assertIn("Alfa/audio.wav", self.ids()[0])
        self.renombrar("Alfa", "Alfa vieja")
        self.renombrar("Privada", "Alfa")
        self.assertEqual(self.ids(), ([self.BETA], True))
        self.assertTrue(self.usar("get_transcript", {"meeting_id": "Alfa/audio.wav"})[0])
        self.renombrar("Alfa vieja", "Privada")  # y con los dos nombres intercambiados, igual
        self.assertEqual(self.ids(), ([self.BETA], True))

    def test_vuelve_a_su_sitio_y_todo_como_antes(self):
        self.ids()
        self.renombrar("Privada", "Confidencial")
        self.assertTrue(self.ids()[1])
        self.renombrar("Confidencial", "Privada")
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], False))

    def test_la_carpeta_de_encima_renombrada(self):
        self.ajustes({"mcp_activado": True, "mcp_excluidas": ["Privada/Sub"]})
        self.assertEqual(self.ids(), ([self.ALFA, self.PRIVADA, self.BETA], False))
        self.renombrar("Privada", "Confidencial")
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], True))

    def test_renombrada_y_vuelta_a_crear_con_el_mismo_nombre(self):
        self.ids()
        self.renombrar("Privada", "Confidencial")
        self.wav("Privada/2026-12-03 10-00 Nueva.wav", seconds=0.1)
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], True))
        self.assertEqual([f["path"] for f in self.app.mcp_ajuste(None)["faltan"]], ["Privada"])
        # solo se da por revisado lo que se enseñó; la que está sigue excluida
        self.app.mcp_ajuste({"revisadas": ["Otra"]})
        self.assertTrue(self.ids()[1])
        st = self.app.mcp_ajuste({"excluidas": ["Privada", "Confidencial"]})
        st = self.app.mcp_ajuste({"revisadas": ["Privada"]})
        self.assertEqual((st["excluidas"], st["faltan"]), (["Privada", "Confidencial"], []))
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], False))

    def test_recreada_con_parte_de_lo_que_tenia(self):
        self.ids()
        self.renombrar("Privada", "Confidencial")
        os.makedirs(os.path.join(self.root, "Privada"))
        self.renombrar(self.NUEVA, self.PRIVADA)
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], True))

    def test_sin_foto_o_ilegible_no_se_ve_nada(self):
        self.renombrar("Privada", "Confidencial")
        self.assertEqual(self.ids(), ([], True))
        for malo in ("", "[]", "{}", '{"vistas": [1], "excluidas": {}}', '{"vistas": {}, "excluidas": [1]}'):
            with open(os.path.join(self.data_dir, mcp_tenca.FOTO), "w", encoding="utf-8") as f:
                f.write(malo)
            self.assertEqual(self.ids(), ([], True), malo)
            self.assertEqual([f["path"] for f in self.app.mcp_ajuste(None)["faltan"]], ["Privada"], malo)

    def test_no_se_puede_escribir_la_foto(self):
        self.ids()
        self.wav("Alfa/2026-12-02 10-00 Otra.wav", seconds=0.1)
        with mock.patch.object(mcp_tenca.os, "replace", side_effect=PermissionError("ocupado")):
            self.assertEqual(len(self.ids()[0]), 3)
        self.renombrar("Privada", "Confidencial")
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], True))  # la de antes: de menos, no de más

    def test_vinculada_que_se_quita_y_se_vuelve_a_vincular_por_otra_ruta(self):
        fuera = os.path.join(self.tmp, "Fuera")
        os.makedirs(os.path.join(fuera, "Privada2"))
        with open(os.path.join(fuera, "Privada2", "2026-11-26 10-00 X.wav"), "wb") as f:
            f.write(wav_bytes(0.1))
        lid = ":" + mcp_tenca.rutas.link_id(fuera)
        self.ajustes({"mcp_activado": True, "mcp_excluidas": [lid + "/Privada2"],
                      "links": [{"path": fuera, "name": "Fuera"}]})
        antes = self.ids()[0]
        self.assertEqual(len(antes), 4)  # las cuatro de la carpeta de Tenca; la vinculada, no
        otra = os.path.join(self.tmp, "Fuera 2")
        os.rename(fuera, otra)
        self.ajustes({"mcp_activado": True, "mcp_excluidas": [lid + "/Privada2"],
                      "links": [{"path": otra, "name": "Fuera 2"}]})
        self.assertEqual(self.ids(), (antes, True))
        self.app.settings = server.Store(os.path.join(self.data_dir, "settings.json"), server.DEFAULT_SETTINGS)
        st = self.app.mcp_ajuste({"excluidas": []})  # cambiar otra casilla no la olvida (en Ajustes no se enseña)
        self.assertEqual(st["faltan"], [{"path": lid + "/Privada2", "nombre": "una carpeta que ya no está vinculada"}])
        self.assertEqual(self.ids(), (antes, True))

    def test_desvinculada_desde_tenca_falta_hasta_confirmarlo_y_al_volver_sigue_excluida(self):
        fuera = os.path.join(self.tmp, "Fuera")
        os.makedirs(fuera)
        with open(os.path.join(fuera, "2026-11-26 10-00 X.wav"), "wb") as f:
            f.write(wav_bytes(0.1))
        lid = ":" + mcp_tenca.rutas.link_id(fuera)
        con = {"mcp_activado": True, "mcp_excluidas": ["Privada", lid], "links": [{"path": fuera, "name": "Fuera"}]}
        self.ajustes(con)
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], False))
        self.app.settings = server.Store(os.path.join(self.data_dir, "settings.json"), server.DEFAULT_SETTINGS)
        self.app.jobs, self.app.rec, self.app.library = mock.Mock(snapshot=lambda: []), None, mock.Mock()
        self.app._link_remove({"path": lid})
        self.assertEqual([f["path"] for f in self.app.mcp_ajuste(None)["faltan"]], [lid])
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], True))
        self.assertEqual(self.app.mcp_ajuste({"revisadas": [lid]})["faltan"], [])
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], False))
        self.ajustes(dict(con, mcp_excluidas=self.app.settings.get()["mcp_excluidas"]))  # se vuelve a vincular
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], False))

    def vinculada(self, excl):
        """Una carpeta de fuera vinculada, con `excl` (dentro de ella) excluida. Devuelve su ruta."""
        d = os.path.join(self.tmp, "Fuera")
        os.makedirs(os.path.join(d, "Privada2"))
        with open(os.path.join(d, "Privada2", "2026-11-26 10-00 X.wav"), "wb") as f:
            f.write(wav_bytes(0.1))
        self.ajustes({"mcp_activado": True, "mcp_excluidas": [self.lid(d) + excl],
                      "links": [{"path": d, "name": "Fuera"}]})
        self.app.settings = server.Store(os.path.join(self.data_dir, "settings.json"), server.DEFAULT_SETTINGS)
        self.app.jobs, self.app.rec, self.app.library = mock.Mock(snapshot=lambda: []), None, mock.Mock()
        self.app._load_links()
        return d

    @staticmethod
    def lid(p):
        return ":" + mcp_tenca.rutas.link_id(p)

    def test_desvinculada_y_vinculada_en_su_sitio_nuevo(self):
        """Con la carpeta movida antes o después de quitarla de Tenca; vinculada otra vez o arrastrada dentro de la
        de Tenca."""
        for excl in ("", "/Privada2"):
            for movida_antes in (True, False):
                with self.subTest(excl=excl, movida_antes=movida_antes):
                    d = self.vinculada(excl)
                    antes = self.ids()
                    self.assertFalse(antes[1])
                    if movida_antes:
                        os.rename(d, d + " 2")
                        self.assertEqual(self.ids(), (antes[0], True))
                    self.app._link_remove({"path": self.lid(d)})
                    self.assertEqual(self.ids(), (antes[0], True))
                    if not movida_antes:
                        os.rename(d, d + " 2")
                    self.app.link_add({"path": d + " 2"})
                    self.assertEqual(self.ids(), (antes[0], True))
                    self.app._link_remove({"path": self.lid(d + " 2")})
                    os.rename(d + " 2", os.path.join(self.root, "Dentro"))
                    self.assertEqual(self.ids(), (antes[0], True))
                    shutil.rmtree(os.path.join(self.root, "Dentro"))
                    os.remove(os.path.join(self.data_dir, mcp_tenca.FOTO))

    def test_vinculada_otra_vez_y_renombrada_antes_de_leer(self):
        d = self.vinculada("/Privada2")
        antes = self.ids()[0]
        self.app._link_remove({"path": self.lid(d)})
        self.app.link_add({"path": d})
        self.assertEqual(self.app.mcp_ajuste(None)["faltan"], [])  # la misma, en su sitio
        os.rename(os.path.join(d, "Privada2"), os.path.join(d, "Otra"))
        self.assertEqual(self.ids(), (antes, True))

    def test_la_que_vuelve_se_apunta_al_abrir_ajustes(self):
        self.ids()
        self.renombrar("Privada", "../Privada desconectada")
        self.app.mcp_ajuste({"revisadas": ["Privada"]})
        self.renombrar("../Privada desconectada", "Privada")
        self.assertEqual(self.app.mcp_ajuste(None)["faltan"], [])
        self.renombrar("Privada", "Confidencial")
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], True))

    def test_renombrada_en_tenca_y_otra_vez_fuera(self):
        self.ids()
        self.renombrar("Privada", "Reservada")
        self.app._rename_refs("Privada", "Reservada", folder=True)
        self.renombrar("Reservada", "Confidencial")
        os.makedirs(os.path.join(self.root, "Reservada"))
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], True))

    def test_renombrar_en_tenca_la_de_encima_no_da_por_buena_la_que_falta(self):
        os.makedirs(os.path.join(self.root, "Beta", "Dentro"))
        self.app.mcp_ajuste({"excluidas": ["Beta/Dentro"]})
        self.renombrar("Beta/Dentro", "Beta/Otra")
        self.assertTrue(self.ids()[1])
        self.renombrar("Beta", "Beta 2")
        self.app._rename_refs("Beta", "Beta 2", folder=True)
        self.assertEqual([f["path"] for f in self.app.mcp_ajuste(None)["faltan"]], ["Beta 2/Dentro"])
        self.assertTrue(self.ids()[1])

    def test_otra_excluida_ocupa_el_nombre_de_la_que_falta(self):
        for orden in (["Privada", "Beta"], ["Beta", "Privada"]):
            with self.subTest(orden=orden):
                self.app.settings.update(lambda d: d.update(mcp_excluidas=[]))
                self.app.mcp_ajuste({"excluidas": orden})
                self.assertEqual(self.ids(), ([self.ALFA], False))
                self.renombrar("Privada", "Privada vieja")
                self.renombrar("Beta", "Privada")
                self.app._rename_refs("Beta", "Privada", folder=True)
                self.assertEqual(self.ids(), ([self.ALFA], True))
                self.assertEqual([f["path"] for f in self.app.mcp_ajuste(None)["faltan"]], ["Privada"])
                self.renombrar("Privada", "Beta")
                self.renombrar("Privada vieja", "Privada")
                os.remove(os.path.join(self.data_dir, mcp_tenca.FOTO))

    def test_desmarcar_y_volver_a_marcar_no_la_confirma(self):
        self.ids()
        self.renombrar("Privada", "Confidencial")
        os.makedirs(os.path.join(self.root, "Privada"))
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], True))
        self.app.mcp_ajuste({"excluidas": []})
        self.app.mcp_ajuste({"excluidas": ["Privada"]})
        self.assertEqual(self.ids(), ([self.ALFA, self.BETA], True))

    def test_recien_excluida_que_vuelve_a_su_nombre_de_antes(self):
        """Lo que se veía de ella antes de excluirla ya no cuenta como «ya se veía»."""
        self.ids()
        self.app.mcp_ajuste({"excluidas": ["Privada", "Beta"]})
        self.renombrar("Beta", "Beta 2")
        self.app._rename_refs("Beta", "Beta 2", folder=True)
        self.renombrar("Beta 2", "Beta")
        self.assertEqual(self.ids(), ([self.ALFA], True))


class AjusteEnLaAppTests(_Reuniones):
    def setUp(self):
        super().setUp()
        self.app = server.App.__new__(server.App)
        self.app.settings = server.Store(os.path.join(self.data_dir, "settings.json"), server.DEFAULT_SETTINGS)

    def test_post_enciende_apaga_y_excluye(self):
        with mock.patch.object(server, "log"):
            st = self.app.mcp_ajuste({"activado": False})
            self.assertIs(self.app.settings.get()["mcp_activado"], False)
            self.assertFalse(st["activado"])
            self.assertTrue(self.usar("list_meetings")[0])  # el servidor MCP lo ve al momento
            self.app.mcp_ajuste({"activado": "sí"})  # solo True de verdad enciende
            self.assertIs(self.app.settings.get()["mcp_activado"], False)
            st = self.app.mcp_ajuste({"activado": True, "excluidas": ["Beta/", "Beta", "Privada"]})
            self.assertEqual(st["excluidas"], ["Beta", "Privada"])
            self.assertEqual([m["id"] for m in self.usar("list_meetings")[1]["meetings"]], [self.ALFA])
            for malo in (["../fuera"], "Beta", [3]):
                with self.assertRaises(server.ApiError):
                    self.app.mcp_ajuste({"excluidas": malo})
            self.assertEqual(self.app.settings.get()["mcp_excluidas"], ["Beta", "Privada"])
            antes = dict(self.app.settings.get())
            self.app.mcp_ajuste(None)  # el GET: solo lee
            self.app.mcp_ajuste({"cualquier": 1})
            self.assertEqual(self.app.settings.get(), antes)

    def test_renombrar_una_carpeta_excluida_la_mantiene_excluida(self):
        self.app.settings.update(lambda d: d.update(mcp_excluidas=["Privada", "Alfa/Sub"]))
        self.app._rename_refs("Privada", "Confidencial", folder=True)
        self.app._rename_refs("Alfa", "Alfa 2026", folder=True)
        self.assertEqual(self.app.settings.get()["mcp_excluidas"], ["Confidencial", "Alfa 2026/Sub"])
        # guardada con otras mayúsculas (el servidor MCP no las distingue): también sigue al renombrado
        self.app.settings.update(lambda d: d.update(mcp_excluidas=["confidencial", "CONFIDENCIAL/Sub"]))
        self.app._rename_refs("Confidencial", "Secreta", folder=True)
        self.assertEqual(self.app.settings.get()["mcp_excluidas"], ["Secreta", "Secreta/Sub"])

    def test_excluidas_se_guardan_normalizadas(self):
        """«./Privada» o «Alfa/../Beta» se guardan como la ruta interna de siempre; una carpeta que ya no está
        vinculada se olvida sin bloquear el cambio; una ruta que sale de la app, no."""
        with mock.patch.object(server, "log"):
            st = self.app.mcp_ajuste({"excluidas": ["./Privada", "Alfa/../Beta", ":zz99zz", ":zz99zz/Sub", "Beta"]})
        self.assertEqual(st["excluidas"], ["Privada", "Beta"])
        self.assertEqual([m["id"] for m in self.usar("list_meetings")[1]["meetings"]], [self.ALFA])
        with self.assertRaises(server.ApiError):
            self.app.mcp_ajuste({"excluidas": ["Privada", "../../fuera"]})

    def test_bloques_para_copiar(self):
        st = mcp_tenca.estado({"mcp_activado": True}, mcp_tenca.datos_base(), exe="/opt/py/bin/python3")
        d = json.loads(st["claude_desktop"])
        self.assertEqual(d["mcpServers"]["tenca"]["command"], "/opt/py/bin/python3")
        self.assertEqual(d["mcpServers"]["tenca"]["args"], [os.path.join(mcp_tenca.APP_DIR, "mcp_tenca.py")])
        self.assertTrue(st["activado"])
        otra = os.path.join(self.tmp, "otros datos")
        args = json.loads(mcp_tenca.estado({}, otra, exe="py")["claude_desktop"])["mcpServers"]["tenca"]["args"]
        self.assertEqual(args[1:], ["--datos", os.path.abspath(otra)])  # la app arrancada con --data
        # al pegarlo en una terminal de Mac o Linux, sale lo mismo, también con $( ), $VAR, ` o comillas en la ruta
        raro = "/Apps/Tenca $(echo EXPANDIDO) `id` $HOME 'x\" y/bin/python3"
        with mock.patch.object(mcp_tenca, "WINDOWS", False):
            for exe in ("/opt/py/bin/python3", raro):
                st = mcp_tenca.estado({}, otra, exe=exe)
                self.assertEqual(shlex.split(st["claude_code"]),
                                 ["claude", "mcp", "add", "--scope", "user", "tenca", "--", exe,
                                  os.path.join(mcp_tenca.APP_DIR, "mcp_tenca.py"), "--datos", os.path.abspath(otra)])
                if sys.platform != "win32":  # y una shell de verdad no ejecuta nada
                    sh = subprocess.run(["sh", "-c", 'printf "%s\\n" ' + st["claude_code"][len("claude mcp add "):]],
                                        capture_output=True, text=True, timeout=30)
                    self.assertIn(exe, sh.stdout.splitlines())
                    self.assertNotIn("EXPANDIDO\n", sh.stdout.replace(exe, ""))
        with mock.patch.object(mcp_tenca, "WINDOWS", True):
            st = mcp_tenca.estado({}, mcp_tenca.datos_base(), exe="C:\\Program Files\\Python312\\python.exe")
            self.assertTrue(st["claude_code"].startswith(
                'claude mcp add --scope user tenca -- "C:\\Program Files\\Python312\\python.exe" '))

    def test_pythonw_pasa_a_python(self):
        """La app va con pythonw.exe (sin consola: sin entrada ni salida estándar). La app de IA, con python.exe."""
        d = os.path.join(self.tmp, "Python312")
        os.makedirs(d)
        for n in ("python.exe", "pythonw.exe"):
            open(os.path.join(d, n), "wb").close()
        with mock.patch.object(mcp_tenca, "WINDOWS", True):
            self.assertEqual(mcp_tenca.comando(None, os.path.join(d, "pythonw.exe"))[0], os.path.join(d, "python.exe"))
            self.assertEqual(mcp_tenca.comando(None, os.path.join(d, "python.exe"))[0], os.path.join(d, "python.exe"))
        os.remove(os.path.join(d, "python.exe"))
        with mock.patch.object(mcp_tenca, "WINDOWS", True):  # sin python.exe al lado: el que hay
            self.assertEqual(mcp_tenca.comando(None, os.path.join(d, "pythonw.exe"))[0], os.path.join(d, "pythonw.exe"))

    def test_rutas_y_config(self):
        from support import codigo_del_servidor
        src = codigo_del_servidor()
        self.assertIn('"/api/mcp": lambda q: a.mcp_ajuste(None),', src)  # GET: solo lee
        self.assertIn('"/api/mcp": a.mcp_ajuste,', src)
        self.assertIn('"mcp": mcp_tenca.estado(st, DATA_DIR),', src)
        with open(os.path.join(APP, "static", "app.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertIn("${ajMcpHtml()}", js)
        self.assertIn("bindAjMcp(d);", js)


class ProcesoDeVerdadTests(unittest.TestCase):
    """El servidor como lo lanza una app de IA: `python _app/mcp_tenca.py --datos …`, con una copia de _app en una
    carpeta «Tenca» con reuniones. Por stdout solo sale el protocolo; al cerrar la entrada, termina."""

    def test_por_stdio(self):
        tmp = tempfile.mkdtemp(prefix="tenca-mcp-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        root, datos = os.path.join(tmp, "Tenca"), os.path.join(tmp, "datos")
        shutil.copytree(APP, os.path.join(root, "_app"), ignore=shutil.ignore_patterns("__pycache__"))
        os.makedirs(os.path.join(root, "Alfa"))
        os.makedirs(datos)
        with open(os.path.join(root, "Alfa", "2026-12-01 10-00 Comité.wav"), "wb") as f:
            f.write(wav_bytes(0.1))
        with open(os.path.join(root, "Alfa", "2026-12-01 10-00 Comité.srt"), "w", encoding="utf-8") as f:
            f.write(srt_text([(1, 3, "Cerramos el presupuesto.")]))
        with open(os.path.join(datos, "settings.json"), "w", encoding="utf-8") as f:
            json.dump({"mcp_activado": True}, f)
        mensajes = [peticion(1, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                               "clientInfo": {"name": "prueba", "version": "1"}}),
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    peticion(2, "tools/list"),
                    llamada(3, "search_meetings", {"query": "presupuesto"}),
                    peticion(4, "server/discover", moderna=True),
                    llamada(5, "get_transcript", {"meeting_id": "Alfa/2026-12-01 10-00 Comité.wav"}, moderna=True)]
        entrada = "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in mensajes).encode("utf-8")
        env = {k: v for k, v in os.environ.items() if k not in ("CHULETA_DATOS", "PYTHONPATH")}
        p = subprocess.run([sys.executable, os.path.join(root, "_app", "mcp_tenca.py"), "--datos", datos],
                           input=entrada, capture_output=True, timeout=120, env=env, cwd=tmp)
        self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace")[-2000:])
        lineas = p.stdout.decode("utf-8").splitlines()
        resp = [json.loads(l) for l in lineas]  # todo lo de stdout es JSON-RPC
        self.assertEqual([r["id"] for r in resp], [1, 2, 3, 4, 5])
        self.assertEqual(resp[0]["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(len(resp[1]["result"]["tools"]), 5)
        err, r = texto(resp[2])
        self.assertFalse(err, r)
        self.assertEqual(r["results"][0]["hits"][0]["text"], "Cerramos el presupuesto.")
        self.assertEqual(resp[3]["result"]["supportedVersions"][0], MODERNA)
        err, r = texto(resp[4])
        self.assertEqual(r["text"], "[0:00:01] Cerramos el presupuesto.\n")
        self.assertIn("mcp_tenca:", p.stderr.decode("utf-8", "replace"))  # lo suyo va a stderr
        with open(os.path.join(datos, mcp_tenca.REGISTRO), encoding="utf-8") as f:
            self.assertEqual(len(f.readlines()), 2)


if __name__ == "__main__":
    unittest.main()
