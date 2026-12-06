# -*- coding: utf-8 -*-
"""App, la parte de qué pasa con el audio de cada reunión (punto 17 del review del 14/11/2026, conservar.py): el
vigilante que, al arrancar y cada pocos minutos, manda a la papelera el audio de las reuniones con «Guardar 15 días»
(pasado el plazo) o «Borrar al terminar», cuando ya están transcritas enteras y resumidas. Nunca mientras se graba.

La política se elige con la tarjeta de grabar (rec_start la escribe en el .md) o en la página de la reunión (notes_save
con la propiedad «audio», que despierta al vigilante)."""
import os
import threading
import time
from datetime import datetime

import conservar
from biblioteca import parse_notes
from carpetas import to_recycle_bin
from common import ApiError, log, log_exc, read_text
from rutas import rel_of, safe

TEXTO_POL = {"3-dias": "3 días", "15-dias": "15 días", "60-dias": "60 días", "borrar": "al terminar"}
RESPIRO_S = 20  # tras despertarlo: que el resumen recién escrito y lo que encadena ya estén en su sitio
FALLOS_EN_USO = 3  # intentos fallidos seguidos (el audio abierto en otro programa) antes de decirlo en su página


class Conservar:
    def _audio_evento(self):
        ev = self.__dict__.get("_audio_ev")
        if ev is None:
            ev = self.__dict__.setdefault("_audio_ev", threading.Event())
        return ev

    def audio_despertar(self):
        """Que el vigilante mire ya (una política cambiada, una reunión que acaba de quedar libre)."""
        self._audio_evento().set()

    def audio_vigia(self):
        """Hilo del arranque (main): el primer repaso a los PRIMERO_S y después cada BARRIDO_S o cuando lo despierten
        (con RESPIRO_S de margen)."""
        ev = self._audio_evento()
        ev.wait(conservar.PRIMERO_S)
        while not getattr(getattr(self, "jobs", None), "closing", False):
            despierto = ev.is_set()
            ev.clear()
            if despierto:
                time.sleep(RESPIRO_S)
            # lo que se dejó para luego: los resúmenes que esperaban a los nombres (punto 12 de la ronda del 29/11) y lo
            # que se paró por falta de memoria, si ya la hay (punto 6)
            for f in (getattr(getattr(self, "jobs", None), "resumenes_vencidos", None),
                      getattr(getattr(self, "jobs", None), "reintentar_sin_memoria", None),
                      getattr(self, "rehacer_si_toca", None)):
                try:
                    if f:
                        f()
                except Exception:
                    log_exc()
            try:
                self.audio_repaso()
            except Exception:
                log_exc()
            ev.wait(conservar.BARRIDO_S)

    def _audio_grabando(self):
        """Algo se está grabando (la grabadora de la app, OBS o un directo): entonces no se borra nada."""
        r = getattr(self, "rec", None)
        if r is not None and r.alive():
            return True
        jobs = getattr(self, "jobs", None)
        if jobs is not None:
            with jobs.lock:
                if any(j.live and j.status in ("queued", "running") for j in jobs.list):
                    return True
        return any(a.get("recording") for a in list(self.library.flat))

    def _voces_por_reintentar(self, rel):
        """«Quién habla» de esa reunión falló por falta de memoria y espera a reintentarse (trabajos._sin_memoria,
        punto 6): su audio no se borra hasta entonces, porque sin él ya no se podría identificar (con «Borrar al
        terminar», el resumen ya estaba y se borraba antes del reintento; revisión de la integración del 29/11/2026)."""
        f = getattr(getattr(self, "jobs", None), "_sin_memoria", None)
        try:
            d = f() if f is not None else None
            return bool(d) and (rel in d["pend"] or rel in d.get("reintentando", ()))
        except Exception:
            return False

    def _voces_sin_identificar(self, a, pol):
        """Con «Borrar al terminar» y «Voces» activado, la reunión aún no tiene «Quién habla» (sin sidecar: no se ha
        hecho, o falló): sin el audio ya no se podría identificar. Se espera como a los nombres (conservar.NOMBRES_S
        desde que terminó la grabación), para que se pueda «Volver a identificar»; pasado ese tope, como antes. Con
        los días no hace falta: el plazo ya es mayor. Ante la duda (no se sabe cuándo terminó), se espera."""
        if pol != "borrar" or a.get("speakers"):
            return False
        try:
            if not self.jobs.voices_on():
                return False
        except Exception:
            return False
        tope = conservar.tope_nombres(a)
        return tope is None or datetime.now() < tope

    def audio_estado(self, a):
        """(toca, motivo): si ya toca mandar el audio de esa reunión a la papelera y, si no, por qué (ESPERAS)."""
        pol = conservar.politica_de(a.get("props"))
        toca, motivo = conservar.debe_borrar(a, pol)
        if not toca:
            return False, motivo
        if self._ocupada(a["path"]) or self._movs().get(a["path"]):
            return False, "ocupada"
        if self._voces_por_reintentar(a["path"]):
            return False, "voces"
        if self._voces_sin_identificar(a, pol):
            return False, "voces"
        no = self.library.audio_no.get(a["path"])
        if no in ("sin_papelera", "grande"):  # ya se vio (o Windows preguntó y se le dijo que no): no se repite
            return False, no  # hasta que se cambie su política o se vuelva a abrir la app (revisión 2, P3)
        return True, None

    def audio_repaso(self):
        """Un repaso de la biblioteca: los audios que ya tocan, a la papelera. Devuelve cuántos."""
        self.library.refresh(max_age=5)  # antes de mirar si se graba: con la biblioteca de ahora
        if self._audio_grabando():
            return 0
        n = 0
        for a in list(self.library.flat):
            if self._audio_grabando():  # ha empezado una grabación: lo demás, en el siguiente repaso
                break
            try:
                abs_audio = safe(a["path"], "reunion")
            except ApiError:
                continue
            if not a.get("sin_audio") and os.path.isfile(conservar.marca_de(abs_audio)):
                self._audio_marca_vieja(a, abs_audio)
                continue
            if self.library.audio_no.get(a["path"]) == "marca_ajena":  # ya no está el de otro programa
                self.library.audio_no.pop(a["path"], None)
                self.library.at = 0
            if not self.audio_estado(a)[0]:
                continue
            n += self._audio_borrar(a["path"])
        if n:
            self.library.at = 0
        return n

    # --- las reuniones de antes del valor de Ajustes (punto 13 de la ronda del 29/11/2026)
    def _sin_politica(self, corte=None):
        """Las reuniones con audio y sin `audio:` en su cabecera (las de antes del ajuste, o llegadas de fuera): a
        esas no se les aplica el valor de Ajustes solo; hay que pedirlo (audio_aplicar). No las que se graban, ni las
        que llevan una política escrita (también «No borrar»: las nuevas se sellan con ella), ni, con `corte` (epoch),
        las que terminaron después: solo las anteriores a la confirmación."""
        self.library.refresh(max_age=5)
        out = []
        for a in list(self.library.flat):
            if a.get("sin_audio") or a.get("recording") or (a.get("props") or {}).get(conservar.CLAVE):
                continue
            if corte is not None and float(a.get("mtime") or 0) > corte:
                continue
            out.append(a)
        return out

    def audio_anteriores(self, q):
        """GET /api/conservar/anteriores?pol=: cuántas reuniones no tienen política propia y cuánto ocupa su audio;
        con esa política, cuántas irían a la papelera en el siguiente repaso (ya, ya_bytes) y lo que cabe en la
        papelera de Windows de su unidad (papelera_bytes; None si no se sabe). Para la confirmación de la interfaz."""
        pol = conservar.politica(q.get("pol"))
        corte = int(time.time())  # la confirmación es de lo que hay ahora: audio_aplicar no toca lo posterior
        todas = self._sin_politica(corte)
        ya = [a for a in todas if conservar.debe_borrar(a, pol)[0]]
        papelera = None
        if ya:
            try:
                papelera = conservar.papelera_bytes(safe(ya[0]["path"], "reunion"))
            except ApiError:
                papelera = None
        return {"pol": pol, "n": len(todas), "bytes": sum(int(a.get("size") or 0) for a in todas),
                "ya": len(ya), "ya_bytes": sum(int(a.get("size") or 0) for a in ya), "papelera_bytes": papelera,
                "corte": corte}

    def audio_aplicar(self, b):
        """POST /api/conservar/aplicar {pol, n}: escribe esa política en las reuniones sin la suya (las de
        audio_anteriores). `n` es el número que enseñó la confirmación: si ya no es ese (se ha grabado o movido algo
        entretanto), 409 con el número de ahora, y no se toca nada. Siempre a la papelera (lo hace el vigilante)."""
        pol = conservar.politica((b or {}).get("pol"))
        try:
            n = int((b or {}).get("n"))
            corte = float((b or {}).get("corte")) if (b or {}).get("corte") is not None else time.time()
        except (TypeError, ValueError):
            raise ApiError("Falta cuántas reuniones se han confirmado.")
        todas = self._sin_politica(corte)
        if n != len(todas):
            raise ApiError(f"Ahora son {len(todas)} reuniones, no {n}: vuelve a confirmarlo.", 409)
        hechas, fallos = 0, 0
        if pol != conservar.POR_DEFECTO:  # «No borrar» es lo que ya tienen: nada que escribir
            for a in todas:
                try:
                    self.notes_save({"path": a["path"], "props": {conservar.CLAVE: pol}})
                    hechas += 1
                except Exception as e:
                    fallos += 1
                    log(f"   {a['path']}: no se ha podido apuntar «{conservar.TEXTOS.get(pol, pol)}» "
                        f"({e.__class__.__name__})")
        log(f"🔊 audio de las reuniones de antes: «{conservar.TEXTOS.get(pol, pol)}» en {hechas} de {len(todas)}")
        self.library.at = 0
        if hechas:
            self.audio_despertar()
        return {"n": hechas, "fallos": fallos, "pol": pol}

    def _audio_marca_vieja(self, a, abs_audio):
        """Marca junto a un audio que sí está: a medio borrar (se quita) o sacado de la papelera (primero la política
        pasa a «Guardar» y solo entonces se quita la marca: si el .md no se puede escribir, la marca se queda, el audio
        no se vuelve a borrar y se reintenta en el siguiente repaso)."""
        with self._move_lock():
            fase = conservar.fase_marca(abs_audio)
            if fase == "borrado":
                try:
                    self.notes_save({"path": a["path"], "props": {conservar.CLAVE: conservar.POR_DEFECTO}})
                except Exception as e:
                    log(f"   {a['path']}: el audio ha vuelto de la papelera, pero no se ha podido apuntar «Guardar» "
                        f"({e.__class__.__name__}); se reintenta")
                    return
                if conservar.quitar_marca(abs_audio):
                    log(f"🔊 {a['path']}: el audio ha vuelto de la papelera; se guarda")
            elif fase and conservar.quitar_marca(abs_audio):
                log(f"   {a['path']}: el borrado del audio no terminó; se vuelve a mirar")
            elif (not fase and conservar.politica_de(a.get("props")) != conservar.POR_DEFECTO
                  and conservar.marca_ajena(abs_audio)):
                # un «.audio.json» de otro programa: no se toca y el audio no se borra mientras esté; se dice en su
                # página (antes se quedaba sin borrar para siempre sin decir por qué)
                if self.library.audio_no.get(a["path"]) != "marca_ajena":
                    log(f"   {a['path']}: junto al audio hay un .audio.json de otro programa; el audio no se borra")
                self.library.audio_no[a["path"]] = "marca_ajena"
        self.library.at = 0

    def _audio_de_disco(self, a, abs_audio):
        """Lo que decide, leído otra vez del disco (dentro del candado): la política de su .md (se puede haber editado a
        mano sin que cambie la fecha de la carpeta) y si tiene texto y resumen."""
        base = os.path.splitext(abs_audio)[0]
        try:
            props = parse_notes(read_text(base + ".md"))[0] if os.path.isfile(base + ".md") else {}
        except OSError:
            props = {}
        return dict(a, props=props, has_summary=os.path.isfile(base + ".resumen.md"),
                    txt=os.path.isfile(base + ".txt"), srt=os.path.isfile(base + ".srt"),
                    _huecos=a["path"] in conservar.huecos())

    def _audio_borrar(self, rel):
        """El de una reunión, con el candado de mover y borrar y comprobado todo otra vez dentro (con lo del disco).
        1 si se ha mandado a la papelera."""
        no = self.library.audio_no
        with self._move_lock():
            self.library.refresh(max_age=0)
            a = self.library.find(rel)
            if not a or self._audio_grabando():
                return 0
            try:
                abs_audio = safe(rel, "file")
            except ApiError:
                return 0
            a = self._audio_de_disco(a, abs_audio)
            toca, _ = self.audio_estado(a)
            if not toca:
                return 0
            pol = conservar.politica_de(a.get("props"))
            fallos = self.__dict__.setdefault("_audio_fallos", {})
            try:
                marca = conservar.borrar_audio(abs_audio, a, pol, to_recycle_bin)
            except (ApiError, OSError) as e:
                msg = getattr(e, "msg", None) or e.__class__.__name__
                if msg == "nube":  # uno de sus audios está solo en OneDrive: se espera, y se dice
                    no[rel] = msg
                elif msg in ("sin_papelera", "grande"):  # una unidad sin papelera o un audio que no cabe: se dice
                    if no.get(rel) != msg:
                        log(f"   {rel}: el audio no se manda a la papelera ({msg})")
                    no[rel] = msg
                else:  # en uso (el reproductor, otro programa, OneDrive): se reintenta; si sigue, se dice
                    fallos[rel] = fallos.get(rel, 0) + 1
                    log(f"   {rel}: el audio no se ha podido mandar a la papelera ({msg}); se reintenta")
                    if fallos[rel] >= FALLOS_EN_USO:
                        no[rel] = "en_uso"
                self.library.at = 0
                return 0
            no.pop(rel, None)
            fallos.pop(rel, None)
            mb = (marca.get("bytes") or 0) / 1e6
            log(f"🗑 audio a la papelera ({TEXTO_POL.get(pol, pol)}, {mb:.0f} MB): {rel_of(abs_audio)}")
            self.library.at = 0
            return 1
