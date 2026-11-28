"""API HTTP de la plataforma (FastAPI) y punto de entrada del servidor."""

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Optional

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import PlainTextResponse

from app import persistencia
from app.config import Config
from app.gestor import ColaLlena, Gestor, NoAceptaTareas
from app.limitador import LimitadorPorCliente
from app.metricas import formato_prometheus
from app.modelos import CrearTarea, Estado, Tipo

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
logger = logging.getLogger("plataforma")


def crear_app(config: Optional[Config] = None, **opciones_gestor) -> FastAPI:
    config = config or Config()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # ── Arranque ─────────────────────────────────────────────────────────
        previo = persistencia.ultimo_volcado(config.dir_datos)
        if previo:
            ruta, resumen = previo
            logger.info("Volcado previo encontrado: %s %s", ruta, resumen)
        else:
            logger.info("No hay volcados previos en %s", config.dir_datos.resolve())

        gestor = Gestor(config, **opciones_gestor)
        await gestor.iniciar()
        app.state.gestor = gestor
        app.state.limitador = LimitadorPorCliente(config.rate_capacidad, config.rate_recarga)

        yield

        # ── Apagado ordenado ─────────────────────────────────────────────────
        logger.info("Apagado ordenado: no se aceptan tareas nuevas")
        await gestor.apagar()
        logger.info("Apagado completo")

    app = FastAPI(
        title="Plataforma de Tareas Distribuidas",
        description="TP2 Computación II — cola asíncrona con pool de workers",
        version="1.0.0",
        lifespan=lifespan,
    )

    def gestor_de(request: Request) -> Gestor:
        return request.app.state.gestor

    def tarea_o_404(id_tarea: str, gestor: Gestor = Depends(gestor_de)):
        tarea = gestor.obtener(id_tarea)
        if tarea is None:
            raise HTTPException(404, detail=f"No existe la tarea {id_tarea}")
        return tarea

    @app.post("/tareas", status_code=202)
    async def crear_tarea(pedido: CrearTarea, request: Request,
                          gestor: Gestor = Depends(gestor_de)):
        # No hay ningún await acá: el POST encola y responde al instante.
        cliente = request.client.host if request.client else "desconocido"
        permitido, reintentar_en = request.app.state.limitador.permitir(cliente)
        if not permitido:
            raise HTTPException(429, detail="Demasiadas tareas, probá más tarde",
                                headers={"Retry-After": str(max(1, round(reintentar_en)))})
        try:
            tarea = gestor.crear(pedido, cliente)
        except NoAceptaTareas:
            raise HTTPException(503, detail="El servidor se está apagando") from None
        except ColaLlena:
            raise HTTPException(503, detail="Cola llena", headers={"Retry-After": "5"}) from None
        return {"id": tarea.id, "estado": tarea.estado.value}

    @app.get("/tareas")
    async def listar_tareas(estado: Optional[Estado] = None, tipo: Optional[Tipo] = None,
                            limite: int = 1000, gestor: Gestor = Depends(gestor_de)):
        tareas = gestor.listar(estado, tipo)
        return {"total": len(tareas), "tareas": [t.a_dict() for t in tareas[-limite:]]}

    @app.get("/tareas/{id_tarea}")
    async def obtener_tarea(tarea=Depends(tarea_o_404)):
        return tarea.a_dict()

    @app.delete("/tareas/{id_tarea}")
    async def cancelar_tarea(tarea=Depends(tarea_o_404), gestor: Gestor = Depends(gestor_de)):
        if tarea.estado in (Estado.COMPLETADA, Estado.FALLIDA, Estado.CANCELADA):
            raise HTTPException(409, detail=f"La tarea ya terminó (estado: {tarea.estado.value})")
        await gestor.cancelar(tarea)
        return tarea.a_dict()

    @app.get("/estadisticas")
    async def estadisticas(gestor: Gestor = Depends(gestor_de)):
        return gestor.estadisticas()

    @app.get("/metrics", response_class=PlainTextResponse)
    async def metricas(gestor: Gestor = Depends(gestor_de)):
        return formato_prometheus(gestor)

    @app.get("/salud")
    async def salud(gestor: Gestor = Depends(gestor_de)):
        return {"ok": True, "aceptando_tareas": gestor.aceptando}

    @app.websocket("/eventos")
    async def eventos(websocket: WebSocket):
        gestor: Gestor = websocket.app.state.gestor
        await websocket.accept()
        cola = gestor.bus.suscribir()
        await websocket.send_json({"evento": "conectado", "workers": len(gestor.workers)})

        async def detectar_cierre():
            # Si el cliente cierra, receive lanza WebSocketDisconnect
            while True:
                await websocket.receive_text()

        lector = asyncio.create_task(detectar_cierre())
        try:
            while True:
                siguiente = asyncio.create_task(cola.get())
                hecho, _ = await asyncio.wait({siguiente, lector}, return_when=asyncio.FIRST_COMPLETED)
                if lector in hecho:
                    siguiente.cancel()
                    break
                await websocket.send_json(siguiente.result())
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            lector.cancel()
            gestor.bus.desuscribir(cola)

    return app


class Servidor(uvicorn.Server):
    """uvicorn ya captura SIGTERM y SIGINT y, al recibirlas, cierra el socket
    y ejecuta el final del lifespan. Le agrego una cosa: apenas llega la señal
    el gestor deja de aceptar tareas (el POST responde 503), sin esperar a que
    uvicorn termine las conexiones abiertas.

    Este método se llama desde el manejador de señales, por eso solo cambia
    un flag: nada de logging ni await acá adentro.
    """

    def handle_exit(self, sig: int, frame) -> None:
        gestor = getattr(self.config.app.state, "gestor", None)
        if gestor is not None:
            gestor.dejar_de_aceptar()
        super().handle_exit(sig, frame)


app = crear_app()


def main() -> None:
    config = uvicorn.Config(app, host="0.0.0.0", port=8000, log_level="info")
    servidor = Servidor(config)
    try:
        servidor.run()
    except KeyboardInterrupt:
        # Tras el apagado ordenado, uvicorn vuelve a lanzar el SIGINT que
        # capturó. Para ese momento el estado ya está volcado: salgo en silencio.
        pass


# La guarda es obligatoria: con ProcessPoolExecutor en macOS/Windows (spawn)
# cada proceso hijo re-importa este módulo, y sin ella arrancaría otro servidor.
if __name__ == "__main__":
    main()
