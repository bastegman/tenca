# -*- coding: utf-8 -*-
"""Lo que Whisper escribe cuando no hay voz que leer: repite su propio prompt (los nombres y términos que le pasamos)
o pone una línea de créditos de subtítulos. engines.clean_segments lo quita.

Portado a Python de `app/src/main/asr/hallucination.ts` (y de `tokens` de `app/src/main/asr/echo.ts`) de Yogurt
(https://github.com/FrigadeHQ/yogurt, `main` = 9ef71a3a, 8/12/2026), con su licencia MIT:

    MIT License

    Copyright (c) 2026 Frigade

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE.

Cambios frente al original: en Tenca el prompt lleva también la frase de estilo («Vale, perfecto…»), el contexto libre
y, en directo, lo último que se dijo, que son frases que la gente dice de verdad. Por eso es_eco y sin_etiqueta se
comparan solo con los términos (vocabulario, nombres de la reunión y palabras del título), nunca con el prompt entero
(engines.clean_segments). La etiqueta de hablante solo se quita si son nombres de la reunión. Las «frases de silencio»
de Yogurt («gracias», «thank you», «bye») no se portan: aquí no se sabe si ese trozo era voz, y se dicen de verdad.
"""
import functools
import re
import unicodedata

MIN_ECO = 2          # una tirada de tantas palabras del prompt, y nada más, es el prompt leído (un nombre suelto no)
ECO_LARGO = 4        # una lectura así de larga puede llevar una palabra suelta propia
MIN_CORTE = 3        # Whisper corta la lectura a media palabra: la última puede ser el principio de una del prompt
ECO_SUELTO = 4       # lectura deformada: al menos tantas palabras, casi todas del prompt y en su orden
ECO_SUELTO_PARTE = 0.8
MIN_RAIZ = 4         # dos palabras son la misma si una empieza la otra y la corta tiene al menos esto («Fundacion»)
CREDITO_MAX = 80     # un crédito es un nombre o dos detrás de sus palabras

_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿]")


def tokens(text):
    """Palabras en minúsculas y sin puntuación; el texto sin espacios (chino, japonés) va carácter a carácter."""
    out = []
    for w in re.findall(r"[^\W_]+", str(text or "").lower()):
        out.extend(list(w) if _CJK.search(w) else [w])
    return out


@functools.lru_cache(maxsize=8192)
def _plegada(w):
    """Sin tildes: Whisper escribe la «Fundación» del prompt como «Fundacion»."""
    return "".join(c for c in unicodedata.normalize("NFD", w) if not unicodedata.category(c).startswith("M"))


def plegar(s):
    """Minúsculas y sin tildes (para comparar nombres)."""
    return _plegada(" ".join(str(s or "").split())).casefold()


def _misma(a, b):
    x, y = _plegada(a), _plegada(b)
    if x == y:
        return True
    corta, larga = (x, y) if len(x) <= len(y) else (y, x)
    return len(corta) >= MIN_RAIZ and larga.startswith(corta)


def _seguidas(linea, prompt):
    """Cuántas palabras de la línea siguen las del prompt, en su orden (la subsecuencia común más larga)."""
    fila = [0] * (len(prompt) + 1)
    for w in linea:
        sig = [0]
        for j, q in enumerate(prompt):
            sig.append(fila[j] + 1 if _misma(w, q) else max(fila[j + 1], sig[j]))
        fila = sig
    return fila[len(prompt)]


@functools.lru_cache(maxsize=64)
def _del_prompt(prompt):
    """Las palabras del prompt, plegadas y sus tres primeras letras: para descartar deprisa (es_eco)."""
    p = tokens(prompt)
    return p, frozenset(_plegada(w) for w in p), frozenset(_plegada(w)[:3] for w in p if len(w) >= 3)


def es_eco(text, prompt):
    """La línea es el prompt, o un tramo de dos o más de sus palabras en orden, sin palabras propias (una, en un tramo
    largo); o una lectura deformada de cuatro palabras o más casi todas del prompt y en su orden."""
    t = tokens(text)
    p, enteras, inicios = _del_prompt(str(prompt or ""))
    if len(t) < MIN_ECO or not p or len(t) > 2 * len(p) + 1:
        return False
    # deprisa: cada caso de abajo exige que casi todas las palabras de la línea sean del prompt (enteras, o que
    # empiecen igual, que es lo que admiten _misma y el corte final). Si no llegan, no es eco y no se compara más
    # (una reunión de una hora pasaba de ~12 s a casi nada)
    posibles = sum(1 for w in t if _plegada(w) in enteras or (len(w) >= 3 and _plegada(w)[:3] in inicios))
    if posibles < min(len(t) - 1, ECO_SUELTO_PARTE * len(t)):
        return False

    def igual(k, w):
        return w == t[k] or (k == len(t) - 1 and len(t[k]) >= MIN_CORTE and w.startswith(t[k]))
    tirada = 0
    for a in range(len(t)):
        for i in range(len(p)):
            n = 0
            while a + n < len(t) and i + n < len(p) and igual(a + n, p[i + n]):
                n += 1
            tirada = max(tirada, n)
    if tirada == len(t) or (tirada >= ECO_LARGO and len(t) - tirada <= 1):
        return True
    # deformada, vista en reuniones en español: palabras del prompt cambiadas («Fundacionalba» por «Fundacion»), alguna
    # inventada o leída dos veces. Una frase real puede estar hecha de palabras del prompt («Hablamos de Orion con
    # Marta»), pero no sigue su orden: se cuenta frase a frase, en el orden del prompt
    if len(t) < ECO_SUELTO:
        return False
    en_orden = sum(_seguidas(tokens(frase), p) for frase in re.split(r"[.!?。]+", str(text)))
    return en_orden / len(t) >= ECO_SUELTO_PARTE


# La línea de créditos del final de un vídeo subtitulado, que Whisper escribe sobre audio callado con un nombre
# distinto cada vez. Tiene que empezar por el crédito y ser corta: una frase sobre subtítulos se queda
_CREDITOS = [re.compile(x, re.I) for x in (
    r"^редактор субтитров(?![^\W\d_])", r"^субтитры (?:сделал|создавал|подготовил|делал|выполнил|создал)",
    r"^(?:subtitles|subtitled|captions|captioned|captioning) by(?![^\W\d_])",
    r"^untertitel(?:ung)?\s+(?:im auftrag|des|der|von)(?![^\W\d_])",
    r"^sous[- ]titr(?:age|es?)(?![^\W\d_])(?!\s+(?:sont|est|en|du|de la|pour)(?![^\W\d_]))",
    r"^sottotitoli (?:creati|a cura|di|e revisione)(?![^\W\d_])",
    r"^subt[ií]tulos (?:realizados|por|hechos|creados)(?![^\W\d_])", r"^legendas (?:pela|por|feitas)(?![^\W\d_])",
    r"^napisy (?:wykonane|stworzone|przygotowa)", r"^ondertiteling (?:door|van)(?![^\W\d_])", r"^字幕(?:由|提供|制作|製作)")]
_CORRECTOR = re.compile(r"^[Кк]орректор\s+[А-ЯЁA-Z]\.\s?[А-ЯЁA-Z]")


def es_credito(text):
    t = unicodedata.normalize("NFKC", str(text or "")).strip()
    return len(t) <= CREDITO_MAX and (any(r.search(t) for r in _CREDITOS) or bool(_CORRECTOR.search(t)))


_ETIQUETA = re.compile(r"^([^:\n]{1,120}):\s+(\S[\s\S]*)$")
_ENLACES = frozenset(("y", "e", "and", "et", "und", "i"))  # «Ana y Luis:»: el prompt de Tenca no lleva la «y»


def sin_etiqueta(text, nombres):
    """Whisper a veces pone nombres del prompt como etiqueta de hablante delante de la voz real («Ana y Luis: vale,
    empezamos»). Se quita la etiqueta si son, palabra a palabra, los nombres de la reunión (en su orden o mezclados sin
    las palabras pequeñas); con una palabra propia, se queda."""
    m = _ETIQUETA.match(str(text or ""))
    if not m:
        return text
    etiqueta, p = [w for w in tokens(m.group(1)) if w not in _ENLACES], tokens(nombres)
    if not etiqueta or not p:
        return text
    en_orden = any(all(i + k < len(p) and p[i + k] == w for k, w in enumerate(etiqueta)) for i in range(len(p)))
    return m.group(2) if en_orden or all(w in set(p) for w in etiqueta) else text
