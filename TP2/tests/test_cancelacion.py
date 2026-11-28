"""Cancelación limpia, timeouts y reintentos."""

import asyncio
import time

from tests.conftest import crear, esperar_estado


async def test_cancelar_tarea_en_cola(armar):
    e = await armar(workers=1)
    ocupada = await crear(e.cliente, "esperar", {"segundos": 30})
    await esperar_estado(e.cliente, ocupada, "ejecutando")
    en_cola = await crear(e.cliente, "esperar", {"segundos": 30})

    r = await e.cliente.delete(f"/tareas/{en_cola}")
    assert r.status_code == 200
    assert r.json()["estado"] == "cancelada"
    assert r.json()["iniciada_en"] is None  # nunca llegó a ejecutarse


async def test_cancelar_tarea_en_ejecucion(cliente):
    a = await crear(cliente, "esperar", {"segundos": 30})
    await esperar_estado(cliente, a, "ejecutando")
    inicio = time.perf_counter()
    r = await cliente.delete(f"/tareas/{a}")
    assert time.perf_counter() - inicio < 0.5
    assert r.json()["estado"] == "cancelada"
    assert r.json()["error"] == "Cancelada por el usuario"


async def test_cancelar_no_mata_al_worker(armar):
    """Regresión: si el worker hiciera `await task` sin protegerse, cada
    cancelación mataría un worker. Cancelo el triple de tareas que workers
    y después verifico que el pool sigue entero y procesando."""
    e = await armar(workers=2)
    for _ in range(6):
        a = await crear(e.cliente, "esperar", {"segundos": 30})
        await esperar_estado(e.cliente, a, "ejecutando")
        await e.cliente.delete(f"/tareas/{a}")

    assert all(not w.done() for w in e.gestor.workers)
    ids = [await crear(e.cliente, "esperar", {"segundos": 0.1}) for _ in range(2)]
    for i in ids:
        await esperar_estado(e.cliente, i, "completada", limite=2)
    assert e.gestor.en_curso == {}


async def test_cancelar_descarga_a_mitad(cliente, entorno):
    a = await crear(cliente, "descargar", {"urls": ["http://falso.test/lento"] * 3})
    await esperar_estado(cliente, a, "ejecutando")
    await asyncio.sleep(0.05)
    tareas_antes = len(asyncio.all_tasks())
    r = await cliente.delete(f"/tareas/{a}")
    assert r.json()["estado"] == "cancelada"
    await asyncio.sleep(0.05)
    # gather canceló las 3 descargas hijas: no quedaron corrutinas huérfanas
    assert len(asyncio.all_tasks()) < tareas_antes
    assert not any("descargar" in repr(t.get_coro()) for t in asyncio.all_tasks())


async def test_cancelar_hash_libera_el_hilo(armar):
    """Un hilo no se puede matar, pero como el hash va en bloques, al cancelar
    no se mandan más bloques y el único hilo queda libre enseguida."""
    e = await armar(workers=2, hilos_cpu=1)
    largo = await crear(e.cliente, "hashear", {"texto": "x", "iteraciones": 50_000_000})
    await esperar_estado(e.cliente, largo, "ejecutando")
    await e.cliente.delete(f"/tareas/{largo}")

    inicio = time.perf_counter()
    corto = await crear(e.cliente, "hashear", {"texto": "x", "iteraciones": 1000})
    await esperar_estado(e.cliente, corto, "completada", limite=2)
    assert time.perf_counter() - inicio < 1.0  # no esperó los 50 M


async def test_timeout_marca_fallida_con_motivo(cliente):
    a = await crear(cliente, "esperar", {"segundos": 30}, timeout=0.2)
    datos = await esperar_estado(cliente, a, "fallida")
    assert "Timeout" in datos["error"]
    assert 0.2 <= datos["duracion"] < 1.0


async def test_reintentos_con_backoff(cliente):
    # backoff_base = 0.05 en los tests → esperas de 0.05 y 0.1
    a = await crear(cliente, "esperar", {"segundos": 30}, timeout=0.1, max_reintentos=2)
    datos = await esperar_estado(cliente, a, "fallida", limite=5)
    assert datos["intentos"] == 3
    assert "Timeout" in datos["error"]
    # 3 intentos de 0.1 + esperas de 0.05 + 0.1
    assert datos["finalizada_en"] - datos["creada_en"] >= 0.45


async def test_worker_queda_libre_durante_el_backoff(armar):
    e = await armar(workers=1, backoff_base=1.0)
    falla = await crear(e.cliente, "esperar", {"segundos": 30}, timeout=0.05, max_reintentos=1)
    await asyncio.sleep(0.2)  # falló y está esperando 1 s para reintentar
    assert (await e.cliente.get(f"/tareas/{falla}")).json()["estado"] == "pendiente"
    otra = await crear(e.cliente, "esperar", {"segundos": 0})
    await esperar_estado(e.cliente, otra, "completada", limite=0.5)


async def test_cancelar_durante_el_backoff(armar):
    e = await armar(backoff_base=5.0)
    a = await crear(e.cliente, "esperar", {"segundos": 30}, timeout=0.05, max_reintentos=3)
    for _ in range(100):
        if e.gestor.reintentos:
            break
        await asyncio.sleep(0.02)
    r = await e.cliente.delete(f"/tareas/{a}")
    assert r.json()["estado"] == "cancelada"
    assert e.gestor.reintentos == {}
