"""Apagado ordenado, volcado JSON, cola con prioridad, rate limit, métricas, WebSocket."""

import json
import logging

from fastapi.testclient import TestClient

from app.cola import ColaPrioridad, armar_ronda
from app.main import crear_app
from app.modelos import Prioridad
from tests.conftest import config_test, crear, esperar_estado


async def test_apagado_espera_y_vuelca(armar, tmp_path):
    e = await armar(limite_apagado=2.0)
    corta = await crear(e.cliente, "esperar", {"segundos": 0.3})
    await esperar_estado(e.cliente, corta, "ejecutando")
    await e.apagar()

    volcados = list(tmp_path.glob("estado_*.json"))
    assert len(volcados) == 1
    datos = json.loads(volcados[0].read_text())
    tarea = next(t for t in datos["tareas"] if t["id"] == corta)
    assert tarea["estado"] == "completada"  # la esperó en vez de cortarla
    assert all(w.done() for w in e.gestor.workers)


async def test_apagado_con_limite_cancela_las_lentas(armar, tmp_path):
    e = await armar(limite_apagado=0.3, workers=1)
    lenta = await crear(e.cliente, "esperar", {"segundos": 60})
    await esperar_estado(e.cliente, lenta, "ejecutando")
    en_cola = await crear(e.cliente, "esperar", {"segundos": 1})
    await e.apagar()

    datos = json.loads(next(tmp_path.glob("estado_*.json")).read_text())
    estados = {t["id"]: t for t in datos["tareas"]}
    assert estados[lenta]["estado"] == "cancelada"
    assert "apagado" in estados[lenta]["error"]
    assert estados[en_cola]["estado"] == "pendiente"  # no se arrancó durante el apagado


async def test_no_acepta_tareas_al_apagar(cliente, entorno):
    entorno.gestor.dejar_de_aceptar()  # lo que hace el manejador de SIGTERM
    r = await cliente.post("/tareas", json={"tipo": "esperar", "parametros": {"segundos": 1}})
    assert r.status_code == 503


async def test_reporta_volcado_previo(armar, tmp_path, caplog):
    e = await armar()
    await e.apagar()
    with caplog.at_level(logging.INFO, logger="plataforma"):
        await armar()
    assert any("Volcado previo encontrado" in m for m in caplog.messages)


async def test_round_robin_ponderado_sin_inanicion():
    assert armar_ronda((4, 2, 1)).count(Prioridad.ALTA) == 4
    cola = ColaPrioridad(pesos=(4, 2, 1))
    for i in range(20):
        cola.put_nowait((Prioridad.ALTA, f"a{i}"))
    cola.put_nowait((Prioridad.BAJA, "b0"))
    primeros = [cola.get_nowait()[1] for _ in range(7)]
    # Aunque hay 20 altas esperando, la baja sale dentro de la primera ronda
    assert "b0" in primeros


async def test_rate_limit_429(armar):
    e = await armar(rate_capacidad=3, rate_recarga=0.01)
    codigos = [
        (await e.cliente.post("/tareas", json={"tipo": "esperar", "parametros": {"segundos": 0}})).status_code
        for _ in range(5)
    ]
    assert codigos == [202, 202, 202, 429, 429]


async def test_metricas_prometheus(cliente):
    a = await crear(cliente, "esperar", {"segundos": 0})
    await esperar_estado(cliente, a, "completada")
    texto = (await cliente.get("/metrics")).text
    assert 'tareas_total{estado="completada"} 1' in texto
    assert "workers_total 2" in texto


def test_websocket_eventos(tmp_path):
    app = crear_app(config_test(tmp_path))
    with TestClient(app) as http, http.websocket_connect("/eventos") as ws:
        assert ws.receive_json()["evento"] == "conectado"
        id_tarea = http.post("/tareas", json={"tipo": "esperar", "parametros": {"segundos": 0}}).json()["id"]
        eventos = [ws.receive_json() for _ in range(3)]
    assert [ev["evento"] for ev in eventos] == ["creada", "ejecutando", "completada"]
    assert all(ev["id"] == id_tarea for ev in eventos)
