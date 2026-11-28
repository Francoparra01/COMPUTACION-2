"""Recolector: lista los procesos de /proc y reparte el trabajo.

Publica la lista de PIDs en la clave "procesos" del snapshot. Cada
analizador la toma al empezar su ciclo: el recolector decide QUÉ procesos
hay que analizar y cada analizador decide CUÁNDO, a su propio ritmo.
"""

import time

from procfs import listar_pids
from senales import preparar_hijo


def correr(snapshot, intervalo, latidos, indice, detener):
    preparar_hijo()
    while not detener.is_set():
        inicio = time.monotonic()
        pids = listar_pids()
        try:
            snapshot["procesos"] = {"datos": {"pids": pids, "total": len(pids)}, "ts": time.time()}
        except (ConnectionError, EOFError, BrokenPipeError):
            return
        latidos[indice] = time.time()
        detener.wait(max(0.0, intervalo - (time.monotonic() - inicio)))
