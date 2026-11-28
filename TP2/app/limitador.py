"""Rate limiting por cliente con token bucket.

Cada cliente (IP) tiene un balde con `capacidad` fichas. Cada POST gasta
una ficha, y el balde se recarga a `recarga` fichas por segundo. Permite
ráfagas cortas (hasta la capacidad) pero limita el ritmo sostenido.

No necesita lock: todo corre en el mismo hilo del event loop y `permitir`
no tiene ningún await, así que no puede interrumpirse a la mitad.
"""

import time


class LimitadorPorCliente:
    def __init__(self, capacidad: int, recarga: float):
        self.capacidad = capacidad
        self.recarga = recarga
        self._baldes: dict[str, tuple[float, float]] = {}  # cliente -> (fichas, último)

    @property
    def activo(self) -> bool:
        return self.capacidad > 0

    def permitir(self, cliente: str) -> tuple[bool, float]:
        """Devuelve (permitido, segundos hasta la próxima ficha)."""
        if not self.activo:
            return True, 0.0
        ahora = time.monotonic()
        fichas, ultimo = self._baldes.get(cliente, (float(self.capacidad), ahora))
        fichas = min(self.capacidad, fichas + (ahora - ultimo) * self.recarga)
        if fichas >= 1:
            self._baldes[cliente] = (fichas - 1, ahora)
            return True, 0.0
        self._baldes[cliente] = (fichas, ahora)
        return False, (1 - fichas) / self.recarga if self.recarga > 0 else 60.0
