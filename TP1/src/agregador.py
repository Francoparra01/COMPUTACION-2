"""Agregador: consolida el snapshot y deriva datos de varias dimensiones.

El snapshot global es un Manager.dict: vive en el proceso servidor del
Manager y todos los demás le hablan por proxies. Este proceso lo recorre
cada medio segundo y calcula lo que cruza datos de varios analizadores:

  - top 3 por CPU y por memoria (de "resumen"),
  - alertas / anomalías (zombies, picos de CPU, consumo de memoria),
  - salud de los analizadores (antigüedad de cada clave vs. su intervalo).

Escribe todo en la clave "agregado", de la que es el único escritor.
"""

import time

from config import VISTAS
from senales import preparar_hijo

UMBRAL_CPU = 90.0          # % de un núcleo
UMBRAL_MEMORIA = 0.10      # fracción de la RAM total


def calcular(snapshot_local, intervalos, latidos, ahora):
    resumen = (snapshot_local.get("resumen") or {}).get("datos", {})
    sistema = (snapshot_local.get("sistema") or {}).get("datos", {})
    procesos = list(resumen.values())

    def corto(p):
        return {"pid": p["pid"], "comm": p["comm"], "cpu": p["cpu"], "rss_kb": p["rss_kb"]}

    top_cpu = [corto(p) for p in sorted(procesos, key=lambda p: p["cpu"], reverse=True)[:3]]
    top_mem = [corto(p) for p in sorted(procesos, key=lambda p: p["rss_kb"], reverse=True)[:3]]

    alertas = []
    for z in sistema.get("zombies", []):
        alertas.append(f"Zombie: PID {z['pid']} ({z['comm']}), padre {z['ppid']} no hizo wait()")
    mem_total = sistema.get("memoria", {}).get("MemTotal", 0)
    for p in procesos:
        if p["cpu"] >= UMBRAL_CPU:
            alertas.append(f"CPU alta: PID {p['pid']} ({p['comm']}) {p['cpu']:.0f}%")
        if mem_total and p["rss_kb"] >= mem_total * UMBRAL_MEMORIA:
            alertas.append(f"Memoria alta: PID {p['pid']} ({p['comm']}) "
                           f"{100 * p['rss_kb'] / mem_total:.0f}% de la RAM")

    # Un analizador está "atrasado" si no latió en 3 intervalos (+ margen)
    salud = {}
    for i, vista in enumerate(VISTAS):
        edad = ahora - latidos[i] if latidos[i] else None
        atrasado = edad is None or edad > 3 * intervalos[vista].value + 2
        salud[vista] = {"edad": None if edad is None else round(edad, 1), "atrasado": atrasado}
        if atrasado and latidos[i]:
            alertas.append(f"Analizador {vista} sin datos hace {edad:.0f} s")

    return {"top_cpu": top_cpu, "top_mem": top_mem, "alertas": alertas, "salud": salud}


def correr(snapshot, intervalos, latidos, indice, detener):
    preparar_hijo()
    while not detener.is_set():
        try:
            local = {k: snapshot.get(k) for k in ("resumen", "sistema")}
            snapshot["agregado"] = {"datos": calcular(local, intervalos, latidos, time.time()),
                                    "ts": time.time()}
        except (ConnectionError, EOFError, BrokenPipeError):
            return
        latidos[indice] = time.time()
        detener.wait(0.5)
