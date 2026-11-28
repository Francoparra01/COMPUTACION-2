import asyncio
import time

import httpx
import pytest

from app.config import Config
from app.main import crear_app

DEMORA_MOCK = 0.2  # cada "descarga" falsa tarda esto


async def _servidor_falso(request: httpx.Request) -> httpx.Response:
    """Simula un servidor remoto lento, sin salir a internet."""
    if request.url.path == "/lento":
        await asyncio.sleep(30)
    if request.url.path == "/error":
        raise httpx.ConnectError("conexión rechazada", request=request)
    await asyncio.sleep(DEMORA_MOCK)
    return httpx.Response(200, content=b"x" * 1234)


def config_test(tmp_path, **cambios) -> Config:
    c = Config()
    c.workers = 2
    c.hilos_cpu = 2
    c.procesos_cpu = 2
    c.dir_datos = tmp_path
    c.backoff_base = 0.05
    c.limite_apagado = 1.0
    c.rate_capacidad = 0  # sin rate limiting, salvo en su propio test
    for clave, valor in cambios.items():
        setattr(c, clave, valor)
    return c


class Entorno:
    """App con su lifespan corriendo (workers incluidos) + cliente HTTP."""

    def __init__(self, tmp_path, **cambios):
        self.app = crear_app(config_test(tmp_path, **cambios),
                             transporte_http=httpx.MockTransport(_servidor_falso))
        self._lifespan = self.app.router.lifespan_context(self.app)
        self.cliente = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                         base_url="http://test")
        self.apagado = False

    @property
    def gestor(self):
        return self.app.state.gestor

    async def iniciar(self):
        await self._lifespan.__aenter__()
        return self

    async def apagar(self):
        """Ejecuta el final del lifespan, o sea, el apagado ordenado."""
        if not self.apagado:
            self.apagado = True
            await self.cliente.aclose()
            await self._lifespan.__aexit__(None, None, None)


@pytest.fixture
async def armar(tmp_path):
    entornos = []

    async def _armar(**cambios) -> Entorno:
        e = await Entorno(tmp_path, **cambios).iniciar()
        entornos.append(e)
        return e

    yield _armar
    for e in entornos:
        await e.apagar()


@pytest.fixture
async def entorno(armar) -> Entorno:
    return await armar()


@pytest.fixture
def cliente(entorno) -> httpx.AsyncClient:
    return entorno.cliente


async def esperar_estado(cliente, id_tarea, estados, limite=10.0) -> dict:
    """Consulta la tarea hasta que llega a alguno de `estados`."""
    if isinstance(estados, str):
        estados = {estados}
    fin = time.monotonic() + limite
    datos = None
    while time.monotonic() < fin:
        datos = (await cliente.get(f"/tareas/{id_tarea}")).json()
        if datos["estado"] in estados:
            return datos
        await asyncio.sleep(0.02)
    raise AssertionError(f"La tarea no llegó a {estados}: {datos}")


async def crear(cliente, tipo, parametros, **extra) -> str:
    r = await cliente.post("/tareas", json={"tipo": tipo, "parametros": parametros, **extra})
    assert r.status_code == 202, r.text
    return r.json()["id"]
