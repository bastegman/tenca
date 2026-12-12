# -*- coding: utf-8 -*-
"""App, la parte de «Subir audio › Desde el móvil» (movil.py): un código QR que el móvil abre por la wifi.

Salió tal cual de server.py: App hereda de esta clase y server.py la reexporta. El estado (el código abierto, el
último cerrado y la última red buena) es uno para toda la app: va en la clase de la app (type(self)), como cuando
estaba en App."""
import threading
import time

import movil
from common import ApiError
from rutas import AUDIO_EXT, STATIC_DIR, in_app_dir, rel_of, safe


class Movil:
    _movil_lock = threading.Lock()
    _movil_rec = None
    _movil_ultima = None  # el último código cerrado, para que la tarjeta siga enseñando lo que recibió
    _movil_red = (0.0, None)  # la última red buena y cuándo: «Mostrar el código» no vuelve a lanzar PowerShell

    def _movil_datos(self, b):
        """Lo elegido en el PC para lo que mande el móvil (lo que da /api/grabar/plan con subir, como en /api/subir):
        la carpeta se comprueba ya, para no enseñar un código que luego no puede guardar nada."""
        folder = safe(b.get("folder", ""), "dir")
        if in_app_dir(folder):
            raise ApiError("No se puede guardar ahí")
        return {k: str(b.get(k) or "") for k in ("folder", "vocab", "language", "contexto", "preset")} | {
            "folder": rel_of(folder)}

    def _movil_parar(self):
        cls = type(self)
        with self._movil_lock:
            rec, cls._movil_rec = cls._movil_rec, None
            if rec:
                cls._movil_ultima = rec  # lo recibido se sigue viendo en la tarjeta (y lo que llegaba, al terminar)
        if rec:
            rec.parar()

    def movil_red(self, q):
        """GET /api/movil/red: si se puede recibir del móvil en la red de ahora ({ok, ip, red} o {ok: False, motivo,
        texto}). Mira los perfiles de red de Windows (PowerShell, ~1 s)."""
        red = movil.red_para_movil()
        type(self)._movil_red = (time.time(), red) if red["ok"] else (0.0, None)  # una mala tira la buena de antes
        return red if red["ok"] else dict(red, texto=movil.motivo_texto(red))

    def movil_abrir(self, b):
        """POST /api/movil/abrir {folder, vocab, language, contexto, preset}: un código nuevo (el anterior deja de
        valer). Solo en una red privada de Windows (decisión 3 de movil.py)."""
        cls = type(self)
        datos = self._movil_datos(b)
        cuando, red = cls._movil_red
        if not red or time.time() - cuando > 120:  # la de hace un momento (al abrir la tarjeta) vale; una mala, no
            red = movil.red_para_movil()
        if not red["ok"]:
            return dict(red, texto=movil.motivo_texto(red))
        try:
            rec = movil.Recepcion(red["ip"], datos, self.subir, STATIC_DIR, AUDIO_EXT)
        except OSError as e:
            raise ApiError(f"No se puede recibir en la wifi ({e.strerror or e.__class__.__name__}). Vuelve a probar en "
                           "un momento.")
        with self._movil_lock:  # el cambio, de una vez: dos «Mostrar el código» a la vez no dejan uno suelto
            viejo, cls._movil_rec, cls._movil_ultima = cls._movil_rec, rec, None
            rec.empezar()
        if viejo:
            viejo.parar()
        return dict(rec.publico(), ok=True, red=red.get("red") or "", qr=movil.qr_svg(rec.url))

    def movil_datos(self, b):
        """POST /api/movil/datos {…}: «Cambiar» con el código ya en pantalla: lo que llegue desde ahora va con esto."""
        datos = self._movil_datos(b)
        rec = type(self)._movil_rec
        if not rec or not rec.vigente():
            raise ApiError("El código ya no vale: pide uno nuevo.", 410)
        rec.datos = datos
        return rec.publico()

    def movil_estado(self, q):
        """GET /api/movil/estado: el código abierto y lo que va llegando, para el PC."""
        cls = type(self)
        rec = cls._movil_rec or cls._movil_ultima
        return rec.publico() if rec else {"activa": False, "recibidos": []}

    def movil_cerrar(self, b):
        """POST /api/movil/cerrar {url?}: «Dejar de recibir», «Listo» o cerrar la ventana. Lo que estaba llegando se
        guarda. Con `url`, solo si es ese código (uno que se abría al cerrar la tarjeta no cierra el de otra)."""
        rec = type(self)._movil_rec
        estado = rec.publico() if rec else {"activa": False, "recibidos": []}
        if b.get("url") and (not rec or rec.url != b.get("url")):
            return dict(estado, cerrado=False)
        self._movil_parar()
        return dict(estado, activa=False)
