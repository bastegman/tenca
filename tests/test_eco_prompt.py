# -*- coding: utf-8 -*-
"""El filtro de «Whisper leyendo su prompt» (eco_prompt.py, portado de hallucination.ts de Yogurt): quita la lectura
de los términos y nombres del prompt, también deformada, los créditos de subtítulos y los nombres puestos como etiqueta
de hablante; y NO quita frases reales, aunque estén hechas con esas palabras o con las de la frase de estilo."""
import unittest

from support import engines  # noqa: F401  (support prepara sys.path)

import eco_prompt  # noqa: E402

NOMBRES = ["Orvalia", "Ana Pérez", "Luis Gómez", "Fundación Alba"]
VOCAB = engines.con_nombres("SAP, cutover, hypercare", NOMBRES)
ESTILO = engines.STYLE_PROMPT["es"]
PROMPT = engines.build_prompt(ESTILO, VOCAB, count=lambda t: len(t.split()), context="vale, seguimos con el plan")[0]
LISTA, SOLO_NOMBRES = engines.terminos_del_prompt(PROMPT, VOCAB)

# frases de reuniones de verdad, hechas con palabras del prompt (términos, nombres, la frase de estilo, lo último dicho)
REALES = [
    "Hablamos con Luis y con Ana sobre el cutover de SAP.",
    "El hypercare de Orvalia empieza el lunes.",
    "Ana, ¿puedes compartir pantalla?",
    "Bueno, vale.",
    "Vale, seguimos.",
    "Hola, ¿qué tal?, ¿me oís bien?",
    "La Fundación Alba nos ha mandado el contrato firmado.",
    "Gracias, Ana.",
    "Lo importante: el plazo es el viernes.",
    "Orvalia quiere el cutover antes de Navidad, ¿no?",
    "Sí, sí, claro.",
    "Los subtítulos de la demo estaban mal, hay que rehacerlos.",
]
# lo que Whisper escribe sobre silencio con ese prompt
ECOS = [
    "SAP, cutover, hypercare, Orvalia, Ana Pérez, Luis Gómez, Fundación Alba",
    "Ana Pérez, Luis Gómez.",
    "Luis Gómez, Fundación Alba.",
    "Ana Perez, Luis Gomez, Fundacion Alba.",          # sin tildes
    "Ana Pérez, Luis Gómez, Fundacionalba, Fundac",      # deformada y cortada
    "Orvalia, Ana Pérez. Orvalia, Ana Pérez.",             # leída dos veces
    "Ana Pérez Luis Gómez Fundación",                    # cortada a media palabra («Fundación» entera, «Alba» no)
]


class EcoTests(unittest.TestCase):
    def test_la_lista_es_solo_terminos_y_nombres(self):
        self.assertEqual(LISTA, "SAP, cutover, hypercare, Orvalia, Ana Pérez, Luis Gómez, Fundación Alba")
        self.assertEqual(SOLO_NOMBRES, "Orvalia, Ana Pérez, Luis Gómez, Fundación Alba")
        self.assertNotIn("vale", LISTA.lower())  # ni la frase de estilo ni lo último dicho

    def test_quita_las_lecturas_del_prompt(self):
        for t in ECOS:
            self.assertTrue(eco_prompt.es_eco(t, LISTA), t)

    def test_no_quita_frases_reales(self):
        for t in REALES:
            self.assertFalse(eco_prompt.es_eco(t, LISTA), t)

    def test_un_nombre_suelto_puede_decirse(self):
        self.assertFalse(eco_prompt.es_eco("Orvalia.", LISTA))
        self.assertFalse(eco_prompt.es_eco("", LISTA))
        self.assertFalse(eco_prompt.es_eco("Ana Pérez", ""))


class CreditosYEtiquetasTests(unittest.TestCase):
    def test_creditos(self):
        for t in ("Subtítulos realizados por la comunidad de Amara.org", "Subtitles by the Amara.org community",
                  "Sous-titres réalisés par la communauté d'Amara.org", "Untertitel im Auftrag des ZDF, 2021",
                  "Legendas pela comunidade Amara.org", "Редактор субтитров А.Семкин Корректор А.Егорова"):
            self.assertTrue(eco_prompt.es_credito(t), t)
        for t in ("Los subtítulos de la película estaban mal", "Sous-titres sont disponibles en français",
                  "Subtítulos realizados por " + "x" * 90):
            self.assertFalse(eco_prompt.es_credito(t), t)

    def test_etiqueta_de_hablante_con_nombres_de_la_reunion(self):
        self.assertEqual(eco_prompt.sin_etiqueta("Ana Pérez y Luis Gómez: vale, empezamos", SOLO_NOMBRES),
                         "vale, empezamos")
        self.assertEqual(eco_prompt.sin_etiqueta("Luis Gómez, Ana: lo vemos el viernes", SOLO_NOMBRES),
                         "lo vemos el viernes")
        for t in ("Lo importante: el plazo es el viernes.", "Ana dijo: lo vemos el viernes",
                  "SAP: lo vemos el viernes", "Sin etiqueta"):
            self.assertEqual(eco_prompt.sin_etiqueta(t, SOLO_NOMBRES), t)  # con palabras propias, se queda


class CleanSegmentsTests(unittest.TestCase):
    def test_con_el_vocabulario_quita_ecos_y_deja_lo_real(self):
        segs = [(float(i), i + 0.9, t) for i, t in enumerate(REALES + ECOS + [
            "Subtítulos realizados por la comunidad de Amara.org", "Ana Pérez: bueno, empezamos ya"])]
        out = [t for _, _, t in engines.clean_segments(segs, PROMPT, "es", vocab=VOCAB)]
        self.assertEqual(out, REALES + ["bueno, empezamos ya"])

    def test_sin_vocabulario_como_antes(self):
        segs = [(0.0, 1.0, "Ana Pérez, Luis Gómez."), (1.0, 2.0, "Ana Pérez: hola")]
        out = [t for _, _, t in engines.clean_segments(segs, PROMPT, "es")]
        self.assertEqual(out, ["Ana Pérez, Luis Gómez.", "Ana Pérez: hola"])

    def test_solo_lo_que_va_en_el_prompt(self):
        """Un nombre que no cupo en el prompt (recortado) no lo ha visto Whisper: no se usa para filtrar."""
        corto = engines.build_prompt("", VOCAB, count=lambda t: len(t.split()), limit=6)[0]
        lista, nombres = engines.terminos_del_prompt(corto, VOCAB)
        self.assertNotIn("Fundación Alba", lista)
        self.assertFalse(eco_prompt.es_eco("Fundación Alba, Fundación Alba", lista))


if __name__ == "__main__":
    unittest.main()
