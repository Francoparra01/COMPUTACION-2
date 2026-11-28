"""Vista 5 — Señales: máscaras de /proc/<pid>/status decodificadas a nombres."""

from procfs import ERRORES_PROC, PROC, decodificar_mascara, leer_status

MASCARAS = {
    "SigPnd": "pendientes (thread)",
    "ShdPnd": "pendientes (grupo)",
    "SigBlk": "bloqueadas",
    "SigIgn": "ignoradas",
    "SigCgt": "con handler propio",
}


def analizar(pids, estado, verbose, proc=PROC):
    resultado = {}
    for pid in pids:
        try:
            status = leer_status(pid, proc)
        except ERRORES_PROC:
            continue
        resultado[pid] = {
            campo: {"hex": status[campo], "senales": decodificar_mascara(status[campo])}
            for campo in MASCARAS if campo in status
        }
    return resultado
