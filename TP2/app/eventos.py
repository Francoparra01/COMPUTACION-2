"""Bus de eventos para el WebSocket /eventos.

Cada cliente conectado tiene su propia asyncio.Queue. Publicar un evento es
un put_nowait en cada cola: nunca hace await, así que un cliente lento no
puede frenar a los workers que publican. Si la cola de un cliente se llena
(no está leyendo), se descartan sus eventos más viejos.
"""

import asyncio
import time


class BusEventos:
    def __init__(self, tamanio_buffer: int = 1000):
        self._suscriptores: set[asyncio.Queue] = set()
        self._tamanio = tamanio_buffer

    def suscribir(self) -> asyncio.Queue:
        cola = asyncio.Queue(maxsize=self._tamanio)
        self._suscriptores.add(cola)
        return cola

    def desuscribir(self, cola: asyncio.Queue) -> None:
        self._suscriptores.discard(cola)

    @property
    def conectados(self) -> int:
        return len(self._suscriptores)

    def publicar(self, evento: dict) -> None:
        evento = {"ts": time.time(), **evento}
        # list(...) para no iterar el set mientras alguien se suscribe
        for cola in list(self._suscriptores):
            if cola.full():
                cola.get_nowait()  # descarto el más viejo
            cola.put_nowait(evento)
