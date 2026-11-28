"""Vista 4 — Threads (LWPs): cada thread es una carpeta en /proc/<pid>/task/."""

import time

from procfs import CLK_TCK, ERRORES_PROC, PROC, cpu_porcentaje, leer_comm, leer_stat, leer_status, listar_tids


def analizar(pids, estado, verbose, proc=PROC):
    previo = estado.get("jiffies", {})
    nuevo = {}
    resultado = {}
    ahora = time.monotonic()

    for pid in pids:
        try:
            tids = listar_tids(pid, proc)
        except ERRORES_PROC:
            continue
        hilos = []
        for tid in tids:
            try:
                st = leer_stat(pid, proc, tid=tid)
                status = leer_status(pid, proc, tid=tid)
                nombre = leer_comm(pid, proc, tid=tid)
            except ERRORES_PROC:
                continue  # el thread terminó mientras lo leíamos

            clave = (tid, st["starttime"])
            jiffies = st["utime"] + st["stime"]
            cpu = 0.0
            if clave in previo:
                cpu = cpu_porcentaje(*previo[clave], jiffies, ahora, CLK_TCK)
            nuevo[clave] = (jiffies, ahora)

            hilos.append({
                "tid": tid,
                "nombre": nombre,
                "estado": st["estado"],
                "cpu": cpu,
                "cpu_actual": st["cpu_actual"],  # en qué núcleo corrió último
                "voluntarios": int(status.get("voluntary_ctxt_switches", 0)),
                "involuntarios": int(status.get("nonvoluntary_ctxt_switches", 0)),
                "principal": tid == pid,  # el thread principal tiene TID == PID
            })
        if hilos:
            resultado[pid] = hilos

    estado["jiffies"] = nuevo
    return resultado
