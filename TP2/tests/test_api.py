"""Endpoints básicos: crear, consultar, listar, validar, estadísticas."""

import time

from tests.conftest import crear, esperar_estado


async def test_post_responde_inmediatamente(cliente):
    inicio = time.perf_counter()
    r = await cliente.post("/tareas", json={"tipo": "esperar", "parametros": {"segundos": 5}})
    assert time.perf_counter() - inicio < 0.2  # no espera a que la tarea termine
    assert r.status_code == 202
    assert r.json()["estado"] == "pendiente"


async def test_ciclo_completo_esperar(cliente):
    id_tarea = await crear(cliente, "esperar", {"segundos": 0.1})
    datos = await esperar_estado(cliente, id_tarea, "completada")
    assert datos["resultado"] == {"dormido_segundos": 0.1}
    assert datos["intentos"] == 1
    assert datos["error"] is None
    assert datos["duracion"] >= 0.1


async def test_tarea_inexistente_404(cliente):
    assert (await cliente.get("/tareas/noexiste")).status_code == 404
    assert (await cliente.delete("/tareas/noexiste")).status_code == 404


async def test_validacion_422(cliente):
    casos = [
        {"tipo": "volar", "parametros": {}},
        {"tipo": "esperar", "parametros": {}},
        {"tipo": "esperar", "parametros": {"segundos": -1}},
        {"tipo": "hashear", "parametros": {"texto": "a", "iteraciones": 0}},
        {"tipo": "descargar", "parametros": {"urls": []}},
        {"tipo": "descargar", "parametros": {"urls": ["no-es-una-url"]}},
        {"tipo": "esperar", "parametros": {"segundos": 1}, "timeout": 0},
        {"tipo": "esperar", "parametros": {"segundos": 1}, "prioridad": "urgente"},
    ]
    for cuerpo in casos:
        r = await cliente.post("/tareas", json=cuerpo)
        assert r.status_code == 422, cuerpo


async def test_listar_y_filtrar(cliente):
    rapida = await crear(cliente, "esperar", {"segundos": 0})
    await esperar_estado(cliente, rapida, "completada")
    await crear(cliente, "esperar", {"segundos": 30})

    todas = (await cliente.get("/tareas")).json()
    assert todas["total"] == 2
    completadas = (await cliente.get("/tareas", params={"estado": "completada"})).json()
    assert [t["id"] for t in completadas["tareas"]] == [rapida]
    assert (await cliente.get("/tareas", params={"estado": "inventado"})).status_code == 422


async def test_estadisticas(cliente):
    a = await crear(cliente, "esperar", {"segundos": 0.05})
    await esperar_estado(cliente, a, "completada")
    await crear(cliente, "esperar", {"segundos": 30})
    await crear(cliente, "esperar", {"segundos": 30})
    await crear(cliente, "esperar", {"segundos": 30})  # esta queda en cola (2 workers)

    for _ in range(50):
        e = (await cliente.get("/estadisticas")).json()
        if e["workers"]["ocupados"] == 2:
            break
    assert e["total"] == 4
    assert e["totales_por_estado"]["completada"] == 1
    assert e["totales_por_estado"]["ejecutando"] == 2
    assert e["totales_por_estado"]["pendiente"] == 1
    assert e["workers"] == {"total": 2, "ocupados": 2, "libres": 0}
    assert e["tiempo_promedio_ejecucion_por_tipo"]["esperar"] >= 0.05
    assert e["cola"]["encoladas"] == 1


async def test_cancelar_tarea_terminada_409(cliente):
    a = await crear(cliente, "esperar", {"segundos": 0})
    await esperar_estado(cliente, a, "completada")
    assert (await cliente.delete(f"/tareas/{a}")).status_code == 409


async def test_cola_llena_503(armar):
    e = await armar(workers=1, max_cola=2)
    await crear(e.cliente, "esperar", {"segundos": 30})  # la toma el worker
    for _ in range(10):
        if e.gestor.en_curso:
            break
        await esperar_estado(e.cliente, next(iter(e.gestor.tareas)), "ejecutando")
    await crear(e.cliente, "esperar", {"segundos": 30})
    await crear(e.cliente, "esperar", {"segundos": 30})
    r = await e.cliente.post("/tareas", json={"tipo": "esperar", "parametros": {"segundos": 1}})
    assert r.status_code == 503
