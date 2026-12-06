"""Ventana deslizante de intentos fallidos en memoria del proceso (login por PIN, ``/start`` del bot).

Es un retardo, no un bloqueo: pasada la ventana se vuelve a poder intentar. Al estar en memoria se pierde al
reiniciar y no se comparte entre procesos (``serve`` usa uno); suficiente para frenar la fuerza bruta. Quien llama
pasa la hora (``time.monotonic()``) para poder probarlo sin esperar."""

from __future__ import annotations

import threading
from collections import deque


class VentanaIntentos:
    """Como mucho ``maximo`` fallos por clave en ``ventana_s`` segundos."""

    def __init__(self, maximo: int, ventana_s: float) -> None:
        self.maximo = maximo
        self.ventana_s = ventana_s
        self._fallos: dict[str, deque[float]] = {}
        self._candado = threading.Lock()

    def reiniciar(self) -> None:
        with self._candado:
            self._fallos.clear()

    def _podar(self, ahora: float) -> None:
        """Con el candado tomado. Poda todo: la memoria no crece con claves antiguas."""
        for k in list(self._fallos):
            marcas = self._fallos[k]
            while marcas and ahora - marcas[0] > self.ventana_s:
                marcas.popleft()
            if not marcas:
                del self._fallos[k]

    def bloqueado(self, clave: str, ahora: float) -> bool:
        with self._candado:
            self._podar(ahora)
            return len(self._fallos.get(clave, ())) >= self.maximo

    def anotar(self, clave: str, ahora: float) -> None:
        with self._candado:
            self._fallos.setdefault(clave, deque()).append(ahora)

    def reservar(self, clave: str, ahora: float) -> bool:
        """Comprueba y anota en un solo paso (sin carrera entre peticiones simultáneas). ``False`` = frenado y no
        anota nada. Si el intento sale bien, ``liberar`` devuelve la plaza."""
        with self._candado:
            self._podar(ahora)
            marcas = self._fallos.setdefault(clave, deque())
            if len(marcas) >= self.maximo:
                return False
            marcas.append(ahora)
            return True

    def liberar(self, clave: str, ahora: float) -> None:
        with self._candado:
            marcas = self._fallos.get(clave)
            if marcas and ahora in marcas:
                marcas.remove(ahora)
