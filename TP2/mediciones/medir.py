"""Mediciones obligatorias del TP2, contra la API corriendo en Docker.

Uso (con la API levantada en localhost:8000):

    python mediciones/medir.py io        # 1. concurrencia I/O
    python mediciones/medir.py bloqueo   # 2. event loop bloqueado
    python mediciones/medir.py pool      # 3. techo del pool (tareas esperar)
    python mediciones/medir.py cpu       # 3b. techo CPU: hilos vs procesos
    python mediciones/medir.py carga     # extra: 10.000 tareas de golpe

Cada medición imprime una tabla y guarda los números crudos en
mediciones/resultados/<nombre>.json.
"""

import asyncio
import json
import os
import statistics
import sys
import time
from pathlib import Path

import httpx

API = os.environ.get("API", "http://localhost:8000")
RESULTADOS = Path(__file__).parent / "resultados"

# 20 sitios reales distintos (servidores y distancias variadas)
URLS = [
    "https://www.python.org/",
    "https://docs.python.org/3/",
    "https://pypi.org/",
    "https://github.com/",
    "https://es.wikipedia.org/wiki/Asyncio",
    "https://example.com/",
    "https://httpbin.org/get",
    "https://fastapi.tiangolo.com/",
    "https://www.python-httpx.org/",
    "https://www.um.edu.ar/",
    "https://www.debian.org/",
    "https://www.kernel.org/",
    "https://www.mozilla.org/",
    "https://www.apache.org/",
    "https://www.w3.org/",
    "https://www.rust-lang.org/",
    "https://go.dev/",
    "https://nodejs.org/en",
    "https://www.docker.com/",
    "https://www.postgresql.org/",
]


def guardar(nombre: str, datos) -> None:
    RESULTADOS.mkdir(exist_ok=True)
    (RESULTADOS / f"{nombre}.json").write_text(json.dumps(datos, indent=2, ensure_ascii=False))


async def crear(c: httpx.AsyncClient, tipo: str, parametros: dict, **extra) -> str:
    r = await c.post(f"{API}/tareas", json={"tipo": tipo, "parametros": parametros, **extra})
    r.raise_for_status()
    return r.json()["id"]


async def esperar_fin(c: httpx.AsyncClient, id_tarea: str, intervalo=0.05) -> dict:
    while True:
        datos = (await c.get(f"{API}/tareas/{id_tarea}")).json()
        if datos["estado"] in ("completada", "fallida", "cancelada"):
            return datos
        await asyncio.sleep(intervalo)


# ── 1. Concurrencia I/O ──────────────────────────────────────────────────────

async def medir_io(repeticiones=5):
    print(f"Medición 1: {len(URLS)} descargas, {repeticiones} repeticiones por modo\n")
    filas = {"secuencial": [], "concurrente": []}
    async with httpx.AsyncClient(timeout=120) as c:
        # Una pasada de calentamiento (DNS, TLS) para no castigar al primero
        await esperar_fin(c, await crear(c, "descargar", {"urls": URLS}))
        for i in range(repeticiones):
            for modo in ("secuencial", "concurrente"):  # alternados
                datos = await esperar_fin(c, await crear(c, "descargar", {"urls": URLS, "modo": modo}))
                r = datos["resultado"]
                filas[modo].append({
                    "total": r["total_segundos"],
                    "suma_individuales": round(sum(d["segundos"] for d in r["descargas"]), 3),
                    "mas_lenta": max(d["segundos"] for d in r["descargas"]),
                    "fallidas": r["fallidas"],
                })
                print(f"  rep {i + 1} {modo:<11} {r['total_segundos']:6.2f} s  "
                      f"(más lenta {filas[modo][-1]['mas_lenta']:.2f} s, fallidas {r['fallidas']})")

    sec = statistics.median(f["total"] for f in filas["secuencial"])
    con = statistics.median(f["total"] for f in filas["concurrente"])
    lenta = statistics.median(f["mas_lenta"] for f in filas["concurrente"])
    print(f"\n| Modo | Mediana |\n|---|---|\n| Secuencial | {sec:.2f} s |\n"
          f"| Concurrente | {con:.2f} s |\n| Speedup | {sec / con:.1f}x |")
    print(f"Descarga más lenta dentro del modo concurrente (mediana): {lenta:.2f} s")
    guardar("1_io", {"filas": filas, "mediana_secuencial": sec, "mediana_concurrente": con,
                     "speedup": round(sec / con, 2)})


# ── 2. Event loop bloqueado ──────────────────────────────────────────────────

async def latencias_get(c: httpx.AsyncClient, hasta_que_termine: str | None, n: int = 0) -> list[float]:
    """GET /tareas uno atrás de otro; devuelve latencias en ms."""
    latencias = []
    while True:
        inicio = time.perf_counter()
        await c.get(f"{API}/tareas", params={"limite": 1})
        latencias.append((time.perf_counter() - inicio) * 1000)
        if hasta_que_termine is None and len(latencias) >= n:
            return latencias
        if hasta_que_termine is not None:
            estado = (await c.get(f"{API}/tareas/{hasta_que_termine}")).json()["estado"]
            if estado != "ejecutando" and estado != "pendiente":
                return latencias
        await asyncio.sleep(0.05)


def resumir(lat: list[float]) -> dict:
    lat_ord = sorted(lat)
    return {
        "muestras": len(lat),
        "min_ms": round(lat_ord[0], 1),
        "mediana_ms": round(statistics.median(lat_ord), 1),
        "p95_ms": round(lat_ord[int(0.95 * (len(lat_ord) - 1))], 1),
        "max_ms": round(lat_ord[-1], 1),
    }


async def medir_bloqueo():
    async with httpx.AsyncClient(timeout=120) as c:
        # Calibro las iteraciones para que el hash dure ~3 s
        prueba = await esperar_fin(c, await crear(c, "hashear", {"texto": "x", "iteraciones": 1_000_000}))
        iteraciones = int(3.0 / prueba["resultado"]["segundos"] * 1_000_000)
        print(f"Medición 2: hash SHA-256 de {iteraciones:,} iteraciones (~3 s)\n")

        base = resumir(await latencias_get(c, None, n=40))
        print(f"  sin carga        : {base}")

        resultados = {"iteraciones": iteraciones, "sin_carga": base}
        for modo in ("bloqueante", "hilo", "proceso"):
            id_tarea = await crear(c, "hashear", {"texto": "x", "iteraciones": iteraciones, "modo": modo})
            # Primera consulta justo después de encolar (todavía no bloqueó)
            await asyncio.sleep(0.1)
            lat = await latencias_get(c, id_tarea)
            fin = await esperar_fin(c, id_tarea)
            resultados[modo] = {**resumir(lat), "hash_segundos": fin["resultado"]["segundos"]}
            print(f"  {modo:<17}: {resultados[modo]}")
    guardar("2_bloqueo", resultados)


# ── 3. Techo del pool ────────────────────────────────────────────────────────

async def lote(c, n, tipo, parametros) -> float:
    inicio = time.perf_counter()
    ids = await asyncio.gather(*(crear(c, tipo, parametros) for _ in range(n)))
    await asyncio.gather(*(esperar_fin(c, i, 0.1) for i in ids))
    return time.perf_counter() - inicio


async def medir_pool():
    async with httpx.AsyncClient(timeout=300, limits=httpx.Limits(max_connections=50)) as c:
        workers = (await c.get(f"{API}/estadisticas")).json()["workers"]["total"]
        print(f"Medición 3: tareas 'esperar 1 s' con {workers} workers\n")
        filas = []
        for n in (1, 2, 4, 8, 16, 32, 64):
            t = await lote(c, n, "esperar", {"segundos": 1})
            rondas = -(-n // workers)
            filas.append({"tareas": n, "segundos": round(t, 2), "rondas_teoricas": rondas})
            print(f"  {n:>3} tareas: {t:6.2f} s  (teórico: {rondas} rondas de 1 s)")
    guardar(f"3_pool_{workers}workers", {"workers": workers, "filas": filas})


async def medir_cpu():
    async with httpx.AsyncClient(timeout=600) as c:
        e = (await c.get(f"{API}/estadisticas")).json()
        print(f"Medición 3b: N hashes de 2.000.000 iteraciones a la vez "
              f"({e['workers']['total']} workers)\n")
        filas = []
        for modo in ("hilo", "proceso"):
            for n in (1, 2, 4, 8):
                t = await lote(c, n, "hashear", {"texto": "x", "iteraciones": 2_000_000, "modo": modo})
                filas.append({"modo": modo, "tareas": n, "segundos": round(t, 2)})
                print(f"  {modo:<8} {n} tareas: {t:6.2f} s")
    guardar("3b_cpu", filas)


# ── Extra: 10.000 tareas ─────────────────────────────────────────────────────
# Un solo proceso cliente con httpx satura su propia CPU antes que el
# servidor, así que reparto los POST entre varios procesos cliente.

def _rafaga(cantidad: int, concurrencia: int) -> tuple[list[float], dict]:
    async def correr():
        latencias, codigos = [], {}
        pendientes = iter(range(cantidad))
        async with httpx.AsyncClient(timeout=60,
                                     limits=httpx.Limits(max_connections=concurrencia)) as c:
            async def uno():
                for _ in pendientes:
                    inicio = time.perf_counter()
                    for _intento in range(3):
                        try:
                            r = await c.post(f"{API}/tareas",
                                             json={"tipo": "esperar", "parametros": {"segundos": 0}})
                            break
                        except httpx.RemoteProtocolError:
                            # Carrera de keep-alive: uvicorn cerró la conexión
                            # justo cuando el cliente la reutilizaba. Reintento.
                            codigos["reconexion"] = codigos.get("reconexion", 0) + 1
                    latencias.append((time.perf_counter() - inicio) * 1000)
                    codigos[r.status_code] = codigos.get(r.status_code, 0) + 1
            await asyncio.gather(*(uno() for _ in range(concurrencia)))
        return latencias, codigos
    return asyncio.run(correr())


async def medir_carga(total=10_000, procesos=5, concurrencia=20):
    from concurrent.futures import ProcessPoolExecutor
    print(f"Extra: {total} POST de 'esperar 0 s' desde {procesos} procesos cliente "
          f"x {concurrencia} conexiones\n")
    loop = asyncio.get_running_loop()
    inicio = time.perf_counter()
    with ProcessPoolExecutor(procesos) as pool:
        partes = await asyncio.gather(*(
            loop.run_in_executor(pool, _rafaga, total // procesos, concurrencia)
            for _ in range(procesos)))
    t_post = time.perf_counter() - inicio
    latencias = [lat for parte, _ in partes for lat in parte]
    codigos: dict = {}
    for _, cod in partes:
        for k, v in cod.items():
            codigos[k] = codigos.get(k, 0) + v

    async with httpx.AsyncClient(timeout=60) as c:
        while True:
            e = (await c.get(f"{API}/estadisticas")).json()
            if e["cola"]["encoladas"] == 0 and e["workers"]["ocupados"] == 0:
                break
            await asyncio.sleep(0.2)
        t_total = time.perf_counter() - inicio
        t0 = time.perf_counter()
        await c.get(f"{API}/tareas", params={"limite": 100_000})  # el endpoint más caro
        t_listar = time.perf_counter() - t0

    res = {"post_enviados": len(latencias), "post_segundos": round(t_post, 2),
           "post_por_segundo": round(len(latencias) / t_post),
           "latencia_post": resumir(latencias), "codigos": codigos,
           "hasta_vaciar_cola_segundos": round(t_total, 2),
           "tareas_en_memoria": e["total"],
           "get_tareas_completo_ms": round(t_listar * 1000, 1)}
    print(json.dumps(res, indent=2))
    guardar("extra_carga", res)


MEDICIONES = {"io": medir_io, "bloqueo": medir_bloqueo, "pool": medir_pool,
              "cpu": medir_cpu, "carga": medir_carga}

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in MEDICIONES:
        print(__doc__)
        sys.exit(1)
    asyncio.run(MEDICIONES[sys.argv[1]]())
