"""Vista 2 — Memoria: campos Vm*, page faults y segmentos agrupados de maps."""

from procfs import ERRORES_PROC, PROC, agrupar_segmentos, kb, leer, leer_stat, leer_status, parsear_maps

CAMPOS_VM = ("VmSize", "VmRSS", "VmData", "VmStk", "VmExe", "VmLib", "VmHWM", "VmSwap")


def analizar(pids, estado, verbose, proc=PROC):
    resultado = {}
    for pid in pids:
        try:
            status = leer_status(pid, proc)
            st = leer_stat(pid, proc)
        except ERRORES_PROC:
            continue
        try:
            regiones = parsear_maps(leer(f"{proc}/{pid}/maps"))
            sin_permiso = False
        except PermissionError:
            regiones, sin_permiso = [], True  # status sí se puede leer; maps no
        except ERRORES_PROC:
            continue

        datos = {campo: kb(status.get(campo)) for campo in CAMPOS_VM}
        datos.update({
            "minflt": st["minflt"], "majflt": st["majflt"],
            "cminflt": st["cminflt"], "cmajflt": st["cmajflt"],
            "segmentos": agrupar_segmentos(regiones),
            "total_regiones": len(regiones),
            "maps_sin_permiso": sin_permiso,
        })
        if verbose:
            # Modo verbose: las 15 regiones más grandes, con permisos y ruta
            grandes = sorted(regiones, key=lambda r: r["kb"], reverse=True)[:15]
            datos["regiones_grandes"] = [
                {"kb": r["kb"], "permisos": r["permisos"], "ruta": r["ruta"] or "[anónima]"}
                for r in grandes
            ]
        resultado[pid] = datos
    return resultado
