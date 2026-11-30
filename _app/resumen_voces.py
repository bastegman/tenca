# -*- coding: utf-8 -*-
"""El resumen con las personas bien puestas (ronda del 29/11/2026, punto 12: «El resumen que se haga después de
reconocer las personas, y que si cambio las personas se ajuste").

1. Al escribir un resumen, su cabecera guarda con qué etiqueta iba cada hablante (`voces: {"h1": "Ana", "h2":
   "Persona 2"}`) y de qué identificación de voces era (`voces_de`: el «creado» del sidecar).
2. Al nombrar o cambiar a alguien (renombrar): el resumen cambia esa etiqueta por la nueva al momento, sin otra llamada
   a la IA. Solo el texto exacto de la etiqueta, entera (una «Persona 2» no toca la «Persona 21»); sin cambiar un «Yo»
   (es también una palabra) ni una etiqueta que lleve otro hablante a la vez (dos grupos de la misma persona). Lo que no
   se puede cambiar así deja el resumen marcado (`voces_desactualizado: sí`): la interfaz ofrece «Rehacer resumen».
3. Con voces que cuentan sin nombre (no las que hablan poco: voices.pocas), el resumen automático espera a que se
   nombren, como mucho ESPERA_S, en Esperas (persistente: sobrevive a cerrar Tenca). «Resumir ya» no espera.

Los resúmenes de antes de esto no llevan `voces`: no se tocan (no se sabe qué etiqueta llevaba cada uno).
"""
import json
import os
import re
import threading
import time

import voices
from common import log

CLAVE, CLAVE_DE, CLAVE_DESACT = "voces", "voces_de", "voces_desactualizado"
ESPERA_S = 2 * 3600  # «un par de horas después de la reu», como el borrado del audio (conservar.NOMBRES_S)
NO_SE_CAMBIA = {"Yo", "¿Yo?", "(breve)", "varios", ""}
_PERSONA = re.compile(r"^¿?Persona \d+\??$")


def etiquetas(data, names, usuario=None):
    """{h: etiqueta} de los hablantes de un sidecar, la misma que recibe el resumen (voices.label con for_llm)."""
    hs = (data or {}).get("hablantes") or {}
    return {h: voices.label(h, data, names, for_llm=True, usuario=usuario) or "" for h in hs if h != "varios"}


def faltan_nombres(data, usuario=None):
    """Cuántas voces que cuentan (ni breves ni de las que hablan poco, ni «Tú») no tienen persona."""
    hs = (data or {}).get("hablantes") or {}
    poca = voices.pocas(hs)
    return sum(1 for h, i in hs.items() if h != "varios" and h not in poca and h != (data or {}).get("tu")
               and not (i or {}).get("persona"))


def _nucleo(etq):
    return etq[1:-1] if etq.startswith("¿") and etq.endswith("?") else etq


def _patron(etq):
    flags = re.I if _PERSONA.match(etq) else 0
    return re.compile(r"(?<!\w)" + re.escape(etq) + r"(?!\w)", flags)


def renombrar(texto, antes, ahora):
    """(texto, cambiadas, desactualizado, hechos): el cuerpo de un resumen con cada etiqueta de `antes` que cambia
    en `ahora` sustituida; si queda algo que no se ha podido cambiar así (un hablante nuevo o que ya no está, un
    «Yo», una etiqueta que llevaban dos), y qué hablantes se han cambiado. En dos fases (con marcas), para que un
    intercambio (Ana↔Luis) no se pise."""
    antes, ahora = dict(antes or {}), dict(ahora or {})
    desact = set(antes) != set(ahora)
    usadas_antes = {}
    for h, e in antes.items():
        usadas_antes.setdefault(_nucleo(e), set()).add(h)
    cambios = []
    for h in sorted(set(antes) & set(ahora)):
        viejo, nuevo = antes[h] or "", ahora[h] or ""
        if viejo == nuevo:
            continue
        nv = _nucleo(viejo)
        if viejo in NO_SE_CAMBIA or nv in NO_SE_CAMBIA or nuevo in NO_SE_CAMBIA or len(usadas_antes.get(nv, ())) > 1:
            desact = True  # «Yo», «(breve)» o una etiqueta que llevaban dos hablantes: no se sabe de cuál habla
            continue
        formas = [viejo] + ([nv] if nv != viejo else [])
        cambios.append((h, formas, nuevo))
    # fase 1: se marcan TODAS las etiquetas de antes (también las que no cambian), de la más larga a la más corta;
    # así una que es el principio de otra («Juan» en «Juan Carlos», «Ana» en «Ana María») no se come el principio de la
    # otra. Fase 2: las que cambian, por su nombre nuevo; las demás, tal como estaban (mismas mayúsculas)
    destino = {h: nuevo for h, _, nuevo in cambios}
    formas = sorted({(f, h) for h, e in antes.items() for f in {e or "", _nucleo(e or "")} if f.strip()},
                    key=lambda x: (-len(x[0]), x[0], x[1]))
    vistos, cuenta = [], [0]

    def marca(m, h):
        vistos.append((h, m.group(0)))
        return f"\x00m{len(vistos) - 1}\x00"  # con letra: una etiqueta de solo dígitos («0») no casa dentro

    def pon(m):
        h, original = vistos[int(m.group(1))]
        if h in destino:
            cuenta[0] += 1
            return destino[h]
        return original

    marcado = texto
    for f, h in formas:
        marcado = _patron(f).sub(lambda m, h=h: marca(m, h), marcado)
    marcado = re.sub("\x00m(\\d+)\x00", pon, marcado)
    return marcado, cuenta[0], desact, {h for h, _, _ in cambios}


def partir(texto):
    """(lineas de la cabecera «---» sin los ---, cuerpo) de un .resumen.md; ([], texto) si no la tiene."""
    if texto.startswith("---\n"):
        fin = texto.find("\n---\n", 4)
        if fin >= 0:
            return texto[4:fin].split("\n"), texto[fin + 5:]
    return [], texto


def juntar(cabecera, cuerpo):
    return "---\n" + "\n".join(cabecera) + "\n---\n" + cuerpo if cabecera else cuerpo


def leer_meta(cabecera):
    meta = {}
    for linea in cabecera:
        k, _, v = linea.partition(":")
        meta[k.strip()] = v.strip()
    return meta


def poner(cabecera, clave, valor):
    """La cabecera con `clave: valor` (sustituye la que hubiera; None la quita)."""
    out = [l for l in cabecera if l.partition(":")[0].strip() != clave]
    if valor is not None:
        out.append(f"{clave}: {valor}")
    return out


def lineas_de_cabecera(data, names, usuario=None):
    """Lo que va en la cabecera de un resumen recién hecho (trabajos._run_summary)."""
    if not data or not data.get("hablantes"):
        return []
    etq = etiquetas(data, names, usuario)
    out = [f"{CLAVE}: {json.dumps(etq, ensure_ascii=False, sort_keys=True)}"]
    if data.get("creado"):
        out.append(f"{CLAVE_DE}: {data['creado']}")
    return out


def ajustar(texto, data, names, usuario=None):
    """(texto nuevo o None si no cambia nada, cambiadas): el .resumen.md entero con las etiquetas de ahora."""
    cab, cuerpo = partir(texto)
    meta = leer_meta(cab)
    try:
        antes = json.loads(meta.get(CLAVE) or "")
    except ValueError:
        return None, 0  # un resumen de antes de esto (o con la cabecera editada a mano): no se toca
    if not isinstance(antes, dict):
        return None, 0
    ahora = etiquetas(data, names, usuario)
    otro = bool(data.get("creado") and meta.get(CLAVE_DE) and meta.get(CLAVE_DE) != str(data.get("creado")))
    if otro:  # otra identificación de voces (h1, h2… vuelven a empezar): los mismos ids son otras voces
        nuevo, n, desact, hechos = cuerpo, 0, True, set()
        ahora = antes
    else:
        nuevo, n, desact, hechos = renombrar(cuerpo, antes, ahora)
    # lo que no se ha cambiado sigue con su etiqueta de antes (para el siguiente intento); lo nuevo, con la de ahora
    guardadas = {h: ahora[h] if h in ahora and (h in hechos or h not in antes or antes[h] == ahora[h]) else antes[h]
                 for h in set(antes) | set(ahora)}
    cab2 = poner(cab, CLAVE, json.dumps(guardadas, ensure_ascii=False, sort_keys=True))
    if desact or meta.get(CLAVE_DESACT):
        cab2 = poner(cab2, CLAVE_DESACT, "sí" if desact else None)
    out = juntar(cab2, nuevo)
    return (out if out != texto else None), n


class Esperas:
    """Resúmenes automáticos que esperan a que se nombre a quien habla: {ruta: hasta (epoch)}, en un JSON del
    DATA_DIR. Sigue a la reunión si se mueve (moved) y se quita al resumirla."""

    def __init__(self, path):
        self.path, self.lock = path, threading.Lock()
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            self.data = {str(k): float(v) for k, v in d.items()} if isinstance(d, dict) else {}
        except (OSError, ValueError, TypeError):
            self.data = {}

    def poner(self, rel, hasta):
        with self.lock:
            self._save(dict(self.data, **{rel: float(hasta)}))

    def quitar(self, rel):
        with self.lock:
            if rel in self.data:
                d = dict(self.data)
                d.pop(rel)
                self._save(d)
                return True
        return False

    def hasta(self, rel):
        return self.data.get(rel)

    def vencidas(self, ahora=None):
        ahora = time.time() if ahora is None else ahora
        return [r for r, t in list(self.data.items()) if t <= ahora]

    def moved(self, old, new, folder=False):
        def dest(k):
            if k == old:
                return new
            if folder and k.startswith(old + "/"):
                return new + k[len(old):]
            return k
        with self.lock:
            self._save({dest(k): v for k, v in self.data.items()})

    def _save(self, data):
        if data == self.data:
            return
        self.data = data
        try:
            with open(self.path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(self.path + ".tmp", self.path)
        except OSError as e:
            log(f"   no se pudo guardar {os.path.basename(self.path)} ({e.__class__.__name__})")


_ESPERAS, _ESPERAS_LOCK = {}, threading.Lock()


def esperas(data_dir):
    path = os.path.join(data_dir, "resumen_espera.json")
    with _ESPERAS_LOCK:
        e = _ESPERAS.get(path)
        if e is None:
            e = _ESPERAS[path] = Esperas(path)
        return e
