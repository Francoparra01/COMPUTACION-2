"""Concurrencia real: descargas en paralelo, hash sin bloquear el loop, pool."""

import asyncio
import hashlib
import time

from tests.conftest import DEMORA_MOCK, crear, esperar_estado


async def test_descargas_concurrentes_tardan_lo_que_la_mas_lenta(cliente):
    urls = [f"http://falso.test/{i}" for i in range(10)]
    a = await crear(cliente, "descargar", {"urls": urls})
    datos = await esperar_estado(cliente, a, "completada")
    r = datos["resultado"]
    assert r["exitosas"] == 10
    assert r["total_segundos"] < DEMORA_MOCK * 3  # ~0.2 s, no 10 × 0.2 = 2 s
    d = r["descargas"][0]
    assert d["estado_http"] == 200 and d["bytes"] == 1234 and d["segundos"] >= DEMORA_MOCK


async def test_descargas_secuenciales_suman(cliente):
    urls = [f"http://falso.test/{i}" for i in range(5)]
    a = await crear(cliente, "descargar", {"urls": urls, "modo": "secuencial"})
    r = (await esperar_estado(cliente, a, "completada"))["resultado"]
    assert r["total_segundos"] >= DEMORA_MOCK * 5


async def test_error_en_una_url_no_rompe_las_demas(cliente):
    a = await crear(cliente, "descargar", {"urls": ["http://falso.test/ok", "http://falso.test/error"]})
    r = (await esperar_estado(cliente, a, "completada"))["resultado"]
    assert r["exitosas"] == 1 and r["fallidas"] == 1
    assert "ConnectError" in r["descargas"][1]["error"]


async def test_hash_correcto(cliente):
    esperado = b"hola"
    for _ in range(1000):
        esperado = hashlib.sha256(esperado).digest()
    for modo in ("hilo", "proceso", "bloqueante"):
        a = await crear(cliente, "hashear", {"texto": "hola", "iteraciones": 1000, "modo": modo})
        r = (await esperar_estado(cliente, a, "completada"))["resultado"]
        assert r["hash"] == esperado.hex(), modo


async def _latencia_maxima_durante(cliente, id_tarea) -> float:
    """Mide GET /tareas en loop mientras la tarea corre."""
    peor = 0.0
    while (await cliente.get(f"/tareas/{id_tarea}")).json()["estado"] != "completada":
        inicio = time.perf_counter()
        await cliente.get("/tareas")
        peor = max(peor, time.perf_counter() - inicio)
        await asyncio.sleep(0.01)
    return peor


async def test_hash_en_hilo_no_bloquea_el_event_loop(cliente):
    a = await crear(cliente, "hashear", {"texto": "x", "iteraciones": 1_500_000, "modo": "hilo"})
    await esperar_estado(cliente, a, "ejecutando")
    assert await _latencia_maxima_durante(cliente, a) < 0.2


async def test_hash_bloqueante_si_congela_el_event_loop(cliente):
    # El contraejemplo. El test corre en el MISMO event loop que la app, así
    # que si el hash lo congela, hasta este sleep de 10 ms tarda de más.
    a = await crear(cliente, "hashear", {"texto": "x", "iteraciones": 400_000, "modo": "bloqueante"})
    inicio = time.perf_counter()
    await asyncio.sleep(0.01)
    assert time.perf_counter() - inicio > 0.1
    await esperar_estado(cliente, a, "completada")


async def test_el_pool_limita_la_concurrencia(armar):
    e = await armar(workers=2)
    inicio = time.perf_counter()
    ids = [await crear(e.cliente, "esperar", {"segundos": 0.3}) for _ in range(4)]
    for i in ids:
        await esperar_estado(e.cliente, i, "completada")
    total = time.perf_counter() - inicio
    assert 0.55 < total < 1.0  # 2 rondas de 0.3 s con 2 workers


async def test_prioridad_alta_sale_antes(armar):
    e = await armar(workers=1)
    bloqueo = await crear(e.cliente, "esperar", {"segundos": 0.2})
    await esperar_estado(e.cliente, bloqueo, "ejecutando")
    bajas = [await crear(e.cliente, "esperar", {"segundos": 0}, prioridad="baja") for _ in range(3)]
    alta = await crear(e.cliente, "esperar", {"segundos": 0}, prioridad="alta")
    datos_alta = await esperar_estado(e.cliente, alta, "completada")
    datos_bajas = [await esperar_estado(e.cliente, b, "completada") for b in bajas]
    # La alta llegó última pero arrancó antes que todas las bajas
    assert all(datos_alta["iniciada_en"] < d["iniciada_en"] for d in datos_bajas)
