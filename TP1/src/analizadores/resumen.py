"""Vista 1 — Resumen: PID, PPID, usuario, estado, CPU%, RSS, threads, comando."""

import time

from procfs import (CLK_TCK, ERRORES_PROC, PROC, cargar_usuarios, cpu_porcentaje,
                    kb, leer_cmdline, leer_stat, leer_status)


def analizar(pids, estado, verbose, proc=PROC):
    # El mapa uid -> nombre se recarga cada tanto por si se crean usuarios
    if "usuarios" not in estado or estado.get("ciclos", 0) % 30 == 0:
        estado["usuarios"] = cargar_usuarios()
    estado["ciclos"] = estado.get("ciclos", 0) + 1
    usuarios = estado["usuarios"]

    previo = estado.get("jiffies", {})
    nuevo = {}
    resultado = {}
    ahora = time.monotonic()

    for pid in pids:
        try:
            st = leer_stat(pid, proc)
            status = leer_status(pid, proc)
            argv = leer_cmdline(pid, proc)
        except ERRORES_PROC:
            continue  # murió entre el listado y la lectura

        # CPU% = delta de (utime + stime) entre dos lecturas. La clave incluye
        # starttime: si un PID se reutiliza, no mezclo jiffies de otro proceso.
        clave = (pid, st["starttime"])
        jiffies = st["utime"] + st["stime"]
        cpu = 0.0
        if clave in previo:
            j_antes, t_antes = previo[clave]
            cpu = cpu_porcentaje(j_antes, t_antes, jiffies, ahora, CLK_TCK)
        nuevo[clave] = (jiffies, ahora)

        uid = int(status["Uid"].split()[0])  # real, efectivo, guardado, fs
        gid = int(status["Gid"].split()[0])
        resultado[pid] = {
            "pid": pid,
            "ppid": int(status.get("PPid", st["ppid"])),
            "uid": uid,
            "gid": gid,
            "usuario": usuarios.get(uid, str(uid)),
            "estado": st["estado"],
            "cpu": cpu,
            "rss_kb": kb(status.get("VmRSS")),
            "threads": int(status.get("Threads", st["num_threads"])),
            # Los hilos de kernel no tienen cmdline: se muestran como [comm]
            "comando": " ".join(argv) if argv else f"[{st['comm']}]",
            "comm": st["comm"],
            "kernel": not argv,
        }

    estado["jiffies"] = nuevo  # descarta los procesos que ya murieron
    return resultado
