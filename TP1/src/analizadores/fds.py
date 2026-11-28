"""Vista 3 — File descriptors: lista de FDs, destino y tipo inferido."""

from collections import Counter

from procfs import ERRORES_PROC, PROC, listar_fds

MUESTRA_NORMAL = 30
MUESTRA_VERBOSE = 500  # con SIGUSR2 se guardan (y se ven) muchos más


def analizar(pids, estado, verbose, proc=PROC):
    limite = MUESTRA_VERBOSE if verbose else MUESTRA_NORMAL
    resultado = {}
    for pid in pids:
        try:
            fds = listar_fds(pid, proc)
        except PermissionError:
            resultado[pid] = {"sin_permiso": True}  # existe, pero no lo podemos leer
            continue
        except ERRORES_PROC:
            continue  # murió entre el listado y la lectura
        resultado[pid] = {
            "total": len(fds),
            "por_tipo": dict(Counter(tipo for _, _, tipo in fds)),
            "lista": [(n, destino, tipo) for n, destino, tipo in fds[:limite]],
        }
    return resultado
