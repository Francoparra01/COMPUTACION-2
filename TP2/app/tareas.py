"""Implementación de los tres tipos de tarea.

Cada función es una corrutina que recibe los parámetros ya validados y
devuelve un dict serializable a JSON con el resultado.
"""

import asyncio
import hashlib
import time
from concurrent.futures import Executor

import httpx

# Cantidad de iteraciones de hash que se mandan al executor de una vez.
# Partir el trabajo en bloques permite cancelar un hash a mitad de camino:
# un hilo no se puede matar desde afuera, pero entre bloque y bloque la
# corrutina vuelve a tener el control y ahí llega el CancelledError.
BLOQUE_HASH = 50_000


# ── descargar (I/O-bound) ────────────────────────────────────────────────────

async def _descargar_una(cliente: httpx.AsyncClient, url: str) -> dict:
    inicio = time.perf_counter()
    try:
        # stream: contamos bytes sin guardar el cuerpo entero en memoria
        async with cliente.stream("GET", url) as respuesta:
            tamanio = 0
            async for trozo in respuesta.aiter_bytes():
                tamanio += len(trozo)
            return {
                "url": url,
                "estado_http": respuesta.status_code,
                "bytes": tamanio,
                "segundos": round(time.perf_counter() - inicio, 4),
            }
    except httpx.HTTPError as e:
        # Un error de red en una URL no hace fallar a las demás.
        # Ojo: CancelledError NO es HTTPError, así que la cancelación pasa.
        return {
            "url": url,
            "error": f"{type(e).__name__}: {e}" if str(e) else type(e).__name__,
            "segundos": round(time.perf_counter() - inicio, 4),
        }


async def descargar(parametros: dict, cliente: httpx.AsyncClient) -> dict:
    urls = parametros["urls"]
    inicio = time.perf_counter()

    if parametros.get("modo") == "secuencial":
        # Una por una: el tiempo total es la SUMA de los tiempos.
        resultados = [await _descargar_una(cliente, u) for u in urls]
    else:
        # Todas a la vez: el tiempo total es el de la MÁS LENTA.
        # Si la tarea se cancela, gather cancela todas las descargas hijas.
        resultados = await asyncio.gather(*(_descargar_una(cliente, u) for u in urls))

    return {
        "modo": parametros.get("modo", "concurrente"),
        "total_segundos": round(time.perf_counter() - inicio, 4),
        "exitosas": sum(1 for r in resultados if "error" not in r),
        "fallidas": sum(1 for r in resultados if "error" in r),
        "descargas": list(resultados),
    }


# ── hashear (CPU-bound) ──────────────────────────────────────────────────────

def hashear_bloque(datos: bytes, iteraciones: int, algoritmo: str) -> bytes:
    """Función sincrónica y pura: corre en un hilo o en otro proceso.

    Tiene que estar a nivel de módulo para que ProcessPoolExecutor pueda
    serializarla (pickle) y mandarla al proceso hijo.
    """
    funcion = getattr(hashlib, algoritmo)
    for _ in range(iteraciones):
        datos = funcion(datos).digest()
    return datos


async def hashear(parametros: dict, ejecutor: Executor | None) -> dict:
    """Hash iterado. `ejecutor` None significa modo bloqueante (anti-patrón)."""
    datos = parametros["texto"].encode()
    total = parametros["iteraciones"]
    algoritmo = parametros.get("algoritmo", "sha256")
    inicio = time.perf_counter()

    if ejecutor is None:
        # MAL A PROPÓSITO: este bucle no tiene ningún await, así que el event
        # loop queda congelado hasta que termina. Solo para la medición 2.
        datos = hashear_bloque(datos, total, algoritmo)
    else:
        loop = asyncio.get_running_loop()
        restantes = total
        while restantes > 0:
            n = min(BLOQUE_HASH, restantes)
            # El await cede el control: mientras el hilo/proceso calcula,
            # el event loop sigue atendiendo requests y otras tareas.
            datos = await loop.run_in_executor(ejecutor, hashear_bloque, datos, n, algoritmo)
            restantes -= n

    return {
        "hash": datos.hex(),
        "algoritmo": algoritmo,
        "iteraciones": total,
        "modo": parametros.get("modo", "hilo"),
        "segundos": round(time.perf_counter() - inicio, 4),
    }


# ── esperar (I/O simulado) ───────────────────────────────────────────────────

async def esperar(parametros: dict) -> dict:
    # asyncio.sleep cede el control; time.sleep congelaría el loop entero.
    await asyncio.sleep(parametros["segundos"])
    return {"dormido_segundos": parametros["segundos"]}
