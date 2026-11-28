"""Vista 6 — Scheduling: nice, prioridad, política, afinidad, context switches."""

from procfs import CLK_TCK, ERRORES_PROC, POLITICAS, PROC, leer_stat, leer_status


def analizar(pids, estado, verbose, proc=PROC):
    resultado = {}
    for pid in pids:
        try:
            st = leer_stat(pid, proc)
            status = leer_status(pid, proc)
        except ERRORES_PROC:
            continue
        resultado[pid] = {
            "nice": st["nice"],
            "prioridad": st["prioridad"],
            "politica": POLITICAS.get(st["policy"], str(st["policy"])),
            "rt_priority": st["rt_priority"],
            "afinidad": status.get("Cpus_allowed_list", "?"),
            "voluntarios": int(status.get("voluntary_ctxt_switches", 0)),
            "involuntarios": int(status.get("nonvoluntary_ctxt_switches", 0)),
            "utime_s": round(st["utime"] / CLK_TCK, 2),
            "stime_s": round(st["stime"] / CLK_TCK, 2),
            "sid": st["sid"],
            "pgid": st["pgrp"],
            "cpu_actual": st["cpu_actual"],
        }
    return resultado
