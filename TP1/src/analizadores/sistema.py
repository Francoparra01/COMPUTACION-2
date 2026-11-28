"""Vista 7 — Sistema global: CPU, memoria, load, totales, zombies, uptime."""

from collections import Counter

from procfs import (ERRORES_PROC, PROC, leer_loadavg, leer_meminfo, leer_stat,
                    leer_stat_global, leer_uptime, porcentajes_cpu)


def analizar(pids, estado, verbose, proc=PROC):
    stat = leer_stat_global(proc)
    # El % de CPU global también es un delta: necesito la lectura anterior
    anterior = estado.get("cpu")
    cpu = porcentajes_cpu(anterior, stat["cpu"]) if anterior else None
    estado["cpu"] = stat["cpu"]

    por_estado = Counter()
    threads_totales = 0
    zombies = []
    for pid in pids:
        try:
            st = leer_stat(pid, proc)
        except ERRORES_PROC:
            continue
        por_estado[st["estado"]] += 1
        threads_totales += st["num_threads"]
        if st["estado"] == "Z":
            zombies.append({"pid": pid, "ppid": st["ppid"], "comm": st["comm"]})

    mem = leer_meminfo(proc)
    return {
        "cpu": cpu,
        "cpus": stat["cpus"],
        "load": leer_loadavg(proc),
        "memoria": {k: mem.get(k, 0) for k in (
            "MemTotal", "MemFree", "MemAvailable", "Buffers", "Cached",
            "SwapTotal", "SwapFree", "Shmem")},
        "procesos": sum(por_estado.values()),
        "por_estado": dict(por_estado),
        "threads": threads_totales,
        "zombies": zombies,
        "btime": stat.get("btime"),
        "uptime": leer_uptime(proc),
        "ctxt": stat.get("ctxt"),
        "forks": stat.get("forks"),
    }
