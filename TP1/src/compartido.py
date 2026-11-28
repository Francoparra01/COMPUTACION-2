"""Primitivas compartidas que sobreviven a un `kill -9` de cualquier hijo.

Problema que encontré: multiprocessing.Event, Value y Array (con lock) usan
locks/semáforos compartidos. Si un proceso muere con SIGKILL justo mientras
tiene tomado uno de esos locks (o esperando en Event.wait), nadie lo libera:
- un Event.set() posterior se queda esperando para siempre a que ese
  proceso muerto confirme que se despertó;
- un Value con lock queda tomado y el próximo que lo lea se bloquea.

Solución: para lo que se lee muy seguido uso memoria compartida SIN lock
(RawValue / RawArray):
- Un byte o un double alineado se lee y escribe de forma atómica en x86-64 y
  ARM64, así que nunca se ve un valor "a medias".
- Cada slot del Array de latidos tiene un único escritor.
- Las escrituras que hacen leer-modificar-escribir (el display con + / - y el
  principal con SIGHUP) se protegen con un Lock aparte que los analizadores
  nunca tocan. Así, matar un analizador no puede dejar ese lock tomado.
"""

import time


class Bandera:
    """Reemplazo de multiprocessing.Event hecho con un byte compartido."""

    def __init__(self, ctx):
        self._valor = ctx.RawValue("b", 0)

    def set(self):
        self._valor.value = 1

    def is_set(self):
        return bool(self._valor.value)

    def wait(self, segundos):
        """Duerme hasta `segundos`, despertando cada 0.1 s para mirar el flag."""
        fin = time.monotonic() + segundos
        while not self._valor.value:
            restante = fin - time.monotonic()
            if restante <= 0:
                return False
            time.sleep(min(restante, 0.1))
        return True
