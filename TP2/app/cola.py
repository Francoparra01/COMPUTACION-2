"""Cola de tareas con prioridades y sin inanición.

Es una subclase de asyncio.Queue: hereda put/get/task_done/join y el
manejo de maxsize, y solo reemplaza CÓMO se guardan y se sacan los
elementos (los métodos _init/_put/_get/_qsize, que es el mismo mecanismo
que usa asyncio.PriorityQueue internamente).

¿Por qué no usar asyncio.PriorityQueue directamente? Porque con prioridad
estricta, si siempre llegan tareas "alta", las "baja" no salen nunca
(inanición). Acá uso round robin ponderado: por cada ronda salen hasta
4 altas, 2 normales y 1 baja. Una tarea baja puede esperar más, pero
siempre termina saliendo.
"""

import asyncio
from collections import deque

from app.modelos import Prioridad

ORDEN = (Prioridad.ALTA, Prioridad.NORMAL, Prioridad.BAJA)


def armar_ronda(pesos: tuple[int, ...]) -> list[Prioridad]:
    """Round robin ponderado "suave" (el algoritmo que usa nginx).

    Con pesos (4, 2, 1) devuelve A N A B A N A: las altas salen más seguido,
    pero intercaladas con las otras en vez de todas juntas al principio.
    """
    actual = [0] * len(pesos)
    total = sum(pesos)
    ronda = []
    for _ in range(total):
        for i, peso in enumerate(pesos):
            actual[i] += peso
        elegido = max(range(len(pesos)), key=lambda i: actual[i])
        actual[elegido] -= total
        ronda.append(ORDEN[elegido])
    return ronda


class _Subcolas:
    """Una deque por prioridad. asyncio.Queue consulta len(self._queue)
    directamente (qsize, empty, full), así que este contenedor tiene que
    responder len() con el total de elementos."""

    def __init__(self):
        self.por_prioridad = {p: deque() for p in ORDEN}

    def __len__(self):
        return sum(len(c) for c in self.por_prioridad.values())


class ColaPrioridad(asyncio.Queue):
    """Elementos: tuplas (Prioridad, id_tarea)."""

    def __init__(self, maxsize: int = 0, pesos: tuple[int, ...] = (4, 2, 1)):
        # Hay que definir la ronda ANTES de super().__init__, que llama a _init
        self._ronda = armar_ronda(pesos)
        super().__init__(maxsize)

    def _init(self, maxsize):
        self._queue = _Subcolas()
        self._subcolas = self._queue.por_prioridad
        self._turno = 0

    def _put(self, item):
        prioridad, _ = item
        self._subcolas[prioridad].append(item)

    def _get(self):
        # asyncio.Queue garantiza que solo se llama con la cola no vacía.
        # Avanzo por la ronda saltando las prioridades que no tienen nada.
        for _ in range(len(self._ronda)):
            prioridad = self._ronda[self._turno]
            self._turno = (self._turno + 1) % len(self._ronda)
            if self._subcolas[prioridad]:
                return self._subcolas[prioridad].popleft()
        raise RuntimeError("cola vacía")  # no debería pasar

    def tamanio_por_prioridad(self) -> dict[str, int]:
        return {p.value: len(c) for p, c in self._subcolas.items()}
