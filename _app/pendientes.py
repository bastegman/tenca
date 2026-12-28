# -*- coding: utf-8 -*-
"""«Mis pendientes»: las tareas sin hacer de todas las reuniones, en Hoy.

La fuente de verdad es el propio <audio>.resumen.md: una tarea es una línea «- [ ] Responsable: tarea — fecha
[mm:ss]» (el formato que pide engines al resumir; también «* [ ]», «+ [ ]» y «1. [ ]») y hacerla es cambiar esa línea a
«- [x]». Así «La última vez» de Hoy (plan.tareas_abiertas), la vista del resumen y «Mis pendientes» cuentan lo mismo,
sin otro fichero que se desincronice.

Al regenerar un resumen (trabajos.Jobs._run_summary) no se pierde lo hecho: conservar_hechas marca ya hechas las tareas
nuevas que son las mismas (mismo texto normalizado, artículos aparte: nunca por parecido) y añade como hechas al final
de los próximos pasos las que el resumen nuevo ya no trae. LOCK lo comparten esa escritura y «marcar» (leer, cambiar y
escribir): un clic durante una regeneración no se pierde.

Funciones puras (sin disco) salvo Cache, que relee un resumen solo si cambia su fecha o su tamaño y no abre los que
OneDrive tiene «solo en línea» (leerlos los descargaría y, sin conexión, puede bloquear)."""
import codecs
import os
import re
import threading
import time

from common import fold, read_text
from rutas import CLOUD_ONLY

# un leer-cambiar-escribir del .resumen.md a la vez: «marcar» (Hoy y la vista del resumen) y el resumen regenerado
LOCK = threading.Lock()
ESCRIBIR_INTENTOS = 3  # marcar: si el resumen está abierto en otro programa (OneDrive un instante), 3 × 0,2 s y se dice

# «- [ ] texto», «* [x] texto», «+ [X] texto», «1. [ ] texto», «2) [ ] texto», con sangría o sin ella; el texto no puede
# estar vacío. Las mismas líneas abiertas que cuenta plan.tareas_abiertas (test_pendientes lo comprueba).
_TAREA = re.compile(r"^([ \t]*(?:[-*+]|\d+[.)])[ \t]+\[)([ xX])\][ \t]*(\S.*)$")  # el final, rstrip (lineal)
# un minuto de la transcripción entre corchetes: [12:34], [1:02:10], [105:20], [12:34–13:10], [1:12, 3:40]
_MINUTOS = re.compile(r"\[\s*(?:\d+:)?\d{1,3}:\d{2}(?:[^\]\n]{0,60})\]")  # acotada: lineal
_PRIMER_MINUTO = re.compile(r"\[\s*(?:(\d+):)?(\d{1,3}):(\d{2})")
_CABECERA = re.compile(r"^[ \t]*#{1,6}[ \t]+(.*?)[ \t#]*$")
CABECERAS_PASOS = ("proximos pasos", "next steps")  # normalizadas (engines.SUMMARY_HEADINGS["next"])
NINGUNO = ("ninguno", "ninguna", "none", "nada", "ninguno claro", "ninguna clara", "none clear")
CABECERA_NUEVA = {"es": "## Próximos pasos", "en": "## Next steps"}
CABECERAS_EN = ("summary", "key points", "decisions", "next steps", "participants")  # engines.SUMMARY_HEADINGS["en"]
# quién eres tú en un responsable: «Yo» (como etiqueta el resumen al usuario) y «Tú»/«Tu» (normalizados)
YO = ("yo", "tu")
_PARTES_RESPONSABLE = re.compile(r"\s*(?:,|/|&|\+|;|\by\b|\be\b|\band\b)\s*")
# en un resumen en inglés, «Yo» sale como «Me» o «I»: cuentan solo como responsable entero o separado por comas, «/»,
# «and»… (y «+» o «&» con espacios), nunca dentro de «I+D» (partida por «+», «I» contaba como «Yo»)
YO_EN = ("me", "i")
_PARTES_EN = re.compile(r"\s*(?:,|/|;|\by\b|\be\b|\band\b|\s&\s|\s\+\s)\s*")


_ARTICULOS = frozenset("el la los las un una unos unas the".split())
_SIN_NOMBRE = re.compile(r"(?:persona|hablante|speaker|person) \d+$")  # sobre normalizar(): una voz sin nombre


class NoEsta(ValueError):
    """La tarea que se quiere marcar ya no está en el resumen (se regeneró o se editó)."""


class NoSeToca(ValueError):
    """El .resumen.md no se puede marcar sin riesgo (no está en UTF-8, o lleva saltos de línea «\\r» sueltos): no se
    toca."""


def normalizar(s):
    """La clave para comparar tareas: sin los minutos [mm:ss], sin mayúsculas ni tildes, sin puntuación y con los
    espacios normalizados. «Ana: enviar el **acta** [12:34]» y «ana enviar el acta» son la misma tarea."""
    s = fold(_MINUTOS.sub(" ", s or ""))
    return " ".join(re.sub(r"[\W_]+", " ", s).split())


def clave_de(texto):
    """La clave de una tarea: normalizar y, si no queda nada (una tarea que es solo «✅» o solo un minuto), el texto tal
    cual con los espacios normalizados (marcado aparte: no choca con una clave normalizada)."""
    return normalizar(texto) or "=" + " ".join((texto or "").split())


def primer_segundo(s):
    """El primer minuto citado ([mm:ss] o [h:mm:ss]) en segundos, o None."""
    m = _PRIMER_MINUTO.search(s or "")
    if not m:
        return None
    h, mm, ss = int(m.group(1) or 0), int(m.group(2)), int(m.group(3))
    return h * 3600 + mm * 60 + ss


def partir(texto):
    """(responsable, tarea) de «Responsable: tarea — fecha [mm:ss]», para enseñarla: sin los minutos, sin negritas y
    sin el guion que queda al final. Sin «Algo: » corto delante, el responsable va vacío."""
    t = _MINUTOS.sub(" ", texto or "")
    t = " ".join(re.sub(r"\*\*|__", "", t).split())
    k = t.find(": ")
    resp = ""
    if k > 0:
        cabeza = t[:k].strip(" *_")
        if cabeza and len(cabeza) <= 40 and len(cabeza.split()) <= 5 and not re.search(r"https?$", cabeza, re.I):
            resp, t = cabeza, t[k + 2:]
    return resp, t.strip().rstrip(" —–-·,;:").strip()


def es_tuya(responsable, nombre_usuario=None):
    """La tarea es del usuario: su responsable (o uno de ellos, «Yo y Ana») es «Yo», «Tú»/«Tu» o el nombre de la
    persona «Soy yo» de las voces (exacto, sin mayúsculas ni tildes; «¿Ana?», la provisional, también)."""
    suyo = normalizar(nombre_usuario) if nombre_usuario else ""
    for parte in _PARTES_RESPONSABLE.split(fold(responsable or "")):
        p = normalizar(parte)
        if p and (p in YO or (suyo and p == suyo)):
            return True
    return any(normalizar(parte) in YO_EN for parte in _PARTES_EN.split(fold(responsable or "").strip()))


def extraer(texto):
    """Las tareas de un texto, en orden: [{i (línea, desde 0), hecha, texto (lo que va tras la casilla, tal cual),
    clave (normalizar), responsable, tarea, segundo}]. `pos` es dónde va la «x» en la línea (para marcarla)."""
    out = []
    for i, linea in enumerate((texto or "").split("\n")):
        m = _TAREA.match(linea)
        if not m:
            continue
        texto = m.group(3).rstrip(" \t\r")
        resp, tarea = partir(texto)
        out.append({"i": i, "hecha": m.group(2) != " ", "texto": texto, "clave": clave_de(texto),
                    "responsable": resp, "tarea": tarea, "segundo": primer_segundo(texto), "pos": m.end(1)})
    return out


def abiertas(texto):
    return sum(1 for t in extraer(texto) if not t["hecha"])


def _poner(linea, t, hecha):
    return linea[:t["pos"]] + ("x" if hecha else " ") + linea[t["pos"] + 1:]


def marcar(texto, i, tarea, hecha):
    """(texto nuevo, línea, cambiado): la tarea `tarea` (su texto, como lo dio extraer) hecha o sin hacer. Se busca en
    la línea `i`; si ya no está ahí (el resumen se editó), la misma tarea en otra línea (la más cercana que aún no esté
    así). Si no está en ninguna, NoEsta: nunca se marca otra por parecido."""
    clave = clave_de(tarea)
    tareas = [t for t in extraer(texto) if t["clave"] == clave]
    if not tareas:
        raise NoEsta("Esa tarea ya no está en el resumen: puede que se haya regenerado o editado. Vuelve a abrirlo.")
    seg, exacto = primer_segundo(tarea), " ".join((tarea or "").split())
    t = next((t for t in tareas if t["i"] == i and " ".join(t["texto"].split()) == exacto), None)
    if t is None:  # se movió (o en su línea está ahora su gemela, la misma tarea en otro minuto): la del mismo texto
        cambian = [t for t in tareas if t["hecha"] != hecha] or tareas
        t = min(cambian, key=lambda x: (" ".join(x["texto"].split()) != exacto,
                                        abs(x["segundo"] - seg) if x["segundo"] is not None and seg is not None
                                        else 1e12, abs(x["i"] - i), x["i"]))
    if t["hecha"] == hecha:
        return texto, t["i"], False
    lineas = texto.split("\n")
    lineas[t["i"]] = _poner(lineas[t["i"]], t, hecha)
    return "\n".join(lineas), t["i"], True


def marcar_fichero(path, i, tarea, hecha):
    """(línea, cambiado): marcar en el fichero, cambiando solo el carácter de la casilla. Se lee en UTF-8 estricto y se
    conservan el BOM y los saltos de línea (\\r\\n): read_text los normaliza y, con errors="replace", reescribir con lo
    leído estropeaba todas las tildes de un fichero guardado a mano en otra codificación. Así, un
    fichero que no es UTF-8 no se toca (NoSeToca); tampoco uno con un «\\r» suelto, que read_text (y con él Hoy y la
    vista del resumen) cuenta como salto de línea y aquí no: la línea `i` sería otra. Se llama con
    LOCK."""
    with open(path, "rb") as f:
        datos = f.read()
    bom = datos.startswith(codecs.BOM_UTF8)
    try:
        texto = datos[len(codecs.BOM_UTF8) if bom else 0:].decode("utf-8")
    except UnicodeDecodeError:
        raise NoSeToca("Ese resumen no está guardado en UTF-8 (se editó fuera de la app): márcalo a mano en el "
                       "fichero.")
    if re.search(r"\r(?!\n)", texto):
        raise NoSeToca("Ese resumen tiene saltos de línea raros (se editó fuera de la app): márcalo a mano en el "
                       "fichero.")
    nuevo, linea, cambiado = marcar(texto, i, tarea, hecha)
    if cambiado:
        datos = (codecs.BOM_UTF8 if bom else b"") + nuevo.encode("utf-8")
        for intento in range(ESCRIBIR_INTENTOS):  # pocos: se tienen cogidos los candados
            try:
                with open(path, "r+b") as f:  # en su sitio, como write_bytes (OneDrive y el Explorador no lo ven irse)
                    f.write(datos)
                    f.truncate()
                break
            except PermissionError:
                if intento == ESCRIBIR_INTENTOS - 1:
                    raise
                time.sleep(0.2)
    return linea, cambiado


def _seccion_pasos(lineas):
    """Índice de la cabecera «Próximos pasos» / «Next steps», o None."""
    for k, linea in enumerate(lineas):
        m = _CABECERA.match(linea)
        if m and normalizar(m.group(1)) in CABECERAS_PASOS:
            return k
    return None


def _tras(lineas, t):
    """La línea tras la tarea t y lo que lleve sangrado debajo (es suyo)."""
    k = t["i"] + 1
    while k < len(lineas) and lineas[k][:1] in (" ", "\t") and lineas[k].strip() and not _TAREA.match(lineas[k]):
        k += 1
    return k


def _cerca(segundo):
    """Para ordenar por cercanía al minuto `segundo`: las que no citan minuto, al final y en su orden."""
    return lambda t: (abs(t["segundo"] - segundo) if t["segundo"] is not None and segundo is not None else 1e12, t["i"])


def _emparejar(hechas, tareas):
    """Las tareas sin hacer de `tareas` que hay que marcar: por cada clave, tantas como hechas del viejo con esa clave
    (menos las que el nuevo ya trae hechas), y de las repetidas, las del minuto más cercano al de cada hecha (una
    hecha a las 10:00 y otra abierta a las 50:00 siguen así aunque el nuevo las traiga en otro orden)."""
    marcar = []
    for clave, viejas in _por_clave(hechas).items():
        segundos = [t["segundo"] for t in viejas]
        nuevas = [t for t in tareas if t["clave"] == clave]
        for t in nuevas:  # las que el nuevo ya trae hechas se llevan la hecha más cercana
            if t["hecha"] and segundos:
                segundos.remove(min(segundos, key=lambda s: _cerca(s)(t)))
        libres = [t for t in nuevas if not t["hecha"]]
        for s in segundos:
            if not libres:
                break
            t = min(libres, key=_cerca(s))
            libres.remove(t)
            marcar.append(t)
    return marcar


def _casi(k):
    """La clave sin artículos: «enviar acta» y «enviar el acta» son la misma tarea. Nada más se perdona: otra
    preposición, otro número o un «no» la hacen otra."""
    return " ".join(p for p in k.split() if p not in _ARTICULOS)


def _responsable_casa(viejo, nuevo):
    """¿Puede ser la misma tarea? El mismo responsable, uno sin responsable o una voz sin nombre («Persona 2») que
    ahora lo tiene. De «Persona 2» a «Persona 3», o de «Luis» a «Ana», no: pueden ser dos tareas iguales de dos
    personas."""
    a, b = normalizar(viejo), normalizar(nuevo)
    return a == b or not a or not b or bool(_SIN_NOMBRE.match(a) and not _SIN_NOMBRE.match(b))


def _misma_tarea(vieja, tareas, usadas, viejas=(), minuto_s=60):
    """La tarea del resumen nuevo que es `vieja` con otro responsable o sin un artículo, o None (ver
    conservar_hechas). El responsable tiene que casar (_responsable_casa) y, si las dos citan su minuto, ser el mismo.
    Nunca una que ya estaba tal cual en el resumen viejo (`viejas`, sus tareas), ni si allí había otra igual sin hacer
    que ya no sale: la del nuevo puede ser esa. En la duda, ninguna: quedan las dos tareas."""
    k, claves = normalizar(vieja["tarea"]), {t["clave"] for t in tareas}
    if len(k.split()) < 3 or any(not t["hecha"] and _casi(normalizar(t["tarea"])) == _casi(k)
                                 and t["clave"] not in claves for t in viejas):
        return None
    claves_viejas = {t["clave"] for t in viejas}

    def encaja(t):
        return _responsable_casa(vieja["responsable"], t["responsable"]) and (
            None in (vieja["segundo"], t["segundo"]) or abs(t["segundo"] - vieja["segundo"]) <= minuto_s)
    cand = [t for t in tareas if not t["hecha"] and t["i"] not in usadas and _casi(normalizar(t["tarea"])) == _casi(k)
            and t["clave"] not in claves_viejas and encaja(t)]
    return cand[0] if len(cand) == 1 else None


def _por_clave(tareas):
    out = {}
    for t in tareas:
        out.setdefault(t["clave"], []).append(t)
    return out


def conservar_hechas(viejo, nuevo):
    """El resumen `nuevo` sin perder lo que estaba hecho en `viejo`:
    (a) sus tareas con el mismo texto normalizado que una hecha del viejo salen ya hechas, tantas como había hechas
        con ese texto (dos «Yo: llamar a Ana» en distintos minutos, una hecha y otra no, siguen una y una);
    (b) las hechas del viejo cuyo texto no está en el nuevo (ni hecho ni sin hacer) se añaden hechas al final de sus
        próximos pasos: tras la última tarea de esa sección o, sin tareas, tras su cabecera (sin el «Ninguno» que
        hubiera); sin esa cabecera, tras la última tarea, o al final con la cabecera en el idioma del resumen.
    Nunca se marca hecha una tarea nueva por parecido: solo por igualdad normalizada."""
    viejas = extraer(viejo)
    hechas = [t for t in viejas if t["hecha"]]
    if not hechas:
        return nuevo
    lineas = nuevo.split("\n")
    tareas = extraer(nuevo)
    marcadas = _emparejar(hechas, tareas)
    for t in marcadas:
        lineas[t["i"]] = _poner(lineas[t["i"]], t, True)
    en_el_nuevo, sobran = {t["clave"] for t in tareas}, []
    usadas = {t["i"] for t in marcadas}
    for t in hechas:
        if t["clave"] not in en_el_nuevo:
            en_el_nuevo.add(t["clave"])  # (una vez aunque el viejo la tuviera repetida)
            # la misma tarea con otro responsable: «Persona 2: enviar el acta» y, tras poner nombre a esa voz y
            # regenerar, «Ana: enviar el acta». Solo si la tarea, sin el responsable ni los artículos, es la misma,
            # tiene al menos tres palabras y una sola del nuevo encaja (el responsable casa y, si las dos lo citan, es
            # el mismo minuto): nunca por parecido
            otra = _misma_tarea(t, tareas, usadas, viejas)
            if otra is not None:
                usadas.add(otra["i"])
                lineas[otra["i"]] = _poner(lineas[otra["i"]], otra, True)
                continue
            sobran.append("- [x] " + t["texto"])
    if not sobran:
        return "\n".join(lineas)
    h = _seccion_pasos(lineas)
    if h is not None:
        fin = next((k for k in range(h + 1, len(lineas)) if _CABECERA.match(lineas[k])), len(lineas))
        suyas = [t for t in tareas if h < t["i"] < fin]
        if suyas:
            k = _tras(lineas, suyas[-1])
        else:
            llenas = [k for k in range(h + 1, fin) if lineas[k].strip()]
            if len(llenas) == 1 and normalizar(re.sub(r"^\s*(?:[-*+•]|\d+[.)])\s*", "", lineas[llenas[0]])) in NINGUNO:
                del lineas[llenas[0]]
            k = h + 1
    elif tareas:
        k = _tras(lineas, tareas[-1])
    else:
        en = any(m and normalizar(m.group(1)) in CABECERAS_EN for m in map(_CABECERA.match, lineas))
        return "\n".join(lineas).rstrip("\n") + "\n\n" + CABECERA_NUEVA["en" if en else "es"] + "\n" + "\n".join(sobran)
    lineas[k:k] = sobran
    return "\n".join(lineas)


def separar_cabecera(texto):
    """(meta, cuerpo, desde) de un .resumen.md: la cabecera «---» modelo/proveedor/generado, el resumen sin ella (sin
    los espacios de los extremos) y la línea del fichero en la que empieza el cuerpo (la vista del resumen marca las
    tareas por su línea: la del fichero es la del cuerpo + desde)."""
    meta, desde = {}, 0
    lineas = texto.split("\n")
    end = next((k for k in range(1, len(lineas)) if lineas[k].strip() == "---"), None) \
        if lineas and lineas[0].strip() == "---" else None
    if end is not None:  # sin la «---» de cierre no es cabecera (como parse_notes): todo es el cuerpo, tal cual
        for linea in lineas[1:end]:
            k, _, v = linea.partition(":")
            meta[k.strip()] = v.strip()
        resto = lineas[end + 1:]
        desde = end + 1 + next((k for k, linea in enumerate(resto) if linea.strip()), len(resto))
        texto = "\n".join(resto).strip()
    return meta, texto, desde


def solo_en_linea(st):
    return bool(getattr(st, "st_file_attributes", 0) & CLOUD_ONLY)


def solo_en_linea_ruta(path):
    try:
        return solo_en_linea(os.stat(path))
    except OSError:
        return False


class Cache:
    """Las tareas de cada .resumen.md, releídas solo si cambian su fecha o su tamaño. Un resumen «solo en línea» de
    OneDrive no se abre (None); tampoco uno que no se puede leer."""

    def __init__(self, stat=os.stat):
        self.lock, self.datos, self.stat = threading.Lock(), {}, stat

    def tareas(self, path):
        try:
            st = self.stat(path)
        except OSError:
            return None
        clave = (st.st_mtime_ns, st.st_size)
        with self.lock:
            hit = self.datos.get(path)
        if hit and hit[0] == clave:  # (también si OneDrive lo ha pasado a «solo en línea» sin cambiarlo)
            return hit[1]
        if solo_en_linea(st):
            return None
        try:
            tareas = extraer(read_text(path))
        except OSError:
            return None
        with self.lock:
            self.datos[path] = (clave, tareas)
        return tareas

    def olvidar(self, path):
        """Tras escribir el resumen: con la misma fecha (discos con fechas de 2 s) y el mismo tamaño («[ ]» y «[x]»
        miden lo mismo) la caché no vería el cambio."""
        with self.lock:
            self.datos.pop(path, None)

    def podar(self, vivos):
        """Fuera lo de los resúmenes que ya no están en la biblioteca (borrados, movidos)."""
        with self.lock:
            for p in [p for p in self.datos if p not in vivos]:
                del self.datos[p]


CACHE = Cache()
