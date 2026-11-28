"""Gestor de tareas: guarda el estado, la cola y el pool de workers.

Flujo de una tarea:

    POST → crear() → cola.put_nowait() → worker: cola.get()
         → asyncio.Task(_ejecutar) → _despachar() → descargar/hashear/esperar
         → completada | fallida (→ reintento con backoff) | cancelada

Nada de esto usa locks: todo corre en el hilo del event loop y el estado
solo se modifica en tramos de código sin await en el medio, así que ninguna
otra corrutina puede ver un estado a medio actualizar.
"""

import asyncio
import logging
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from typing import Optional

import httpx

from app import persistencia, tareas
from app.cola import ColaPrioridad
from app.config import Config
from app.eventos import BusEventos
from app.modelos import ESTADOS_FINALES, CrearTarea, Estado, Tarea, Tipo

logger = logging.getLogger("plataforma.gestor")


class NoAceptaTareas(Exception):
    """El servidor se está apagando."""


class ColaLlena(Exception):
    """Se alcanzó MAX_COLA tareas encoladas."""


class Gestor:
    def __init__(self, config: Config, bus: Optional[BusEventos] = None,
                 transporte_http: Optional[httpx.AsyncBaseTransport] = None):
        self.config = config
        self.bus = bus or BusEventos()
        self.tareas: dict[str, Tarea] = {}
        self.cola = ColaPrioridad(maxsize=config.max_cola, pesos=config.pesos_prioridad)
        # id -> asyncio.Task de la tarea que se está ejecutando
        self.en_curso: dict[str, asyncio.Task] = {}
        # id -> asyncio.Task que espera el backoff antes de reencolar
        self.reintentos: dict[str, asyncio.Task] = {}
        self._motivo_cancelacion: dict[str, str] = {}
        self.workers: list[asyncio.Task] = []
        self.aceptando = False
        self._transporte_http = transporte_http  # inyectable para tests
        self.cliente_http: Optional[httpx.AsyncClient] = None
        self.hilos: Optional[ThreadPoolExecutor] = None
        self.procesos: Optional[ProcessPoolExecutor] = None

    # ── ciclo de vida ────────────────────────────────────────────────────────

    async def iniciar(self) -> None:
        # Un solo cliente HTTP compartido: reutiliza conexiones (keep-alive) y
        # su límite de conexiones es un tope global para TODAS las descargas.
        self.cliente_http = httpx.AsyncClient(
            timeout=self.config.timeout_descarga,
            limits=httpx.Limits(max_connections=self.config.max_conexiones),
            follow_redirects=True,
            transport=self._transporte_http,
        )
        self.hilos = ThreadPoolExecutor(self.config.hilos_cpu, thread_name_prefix="cpu")
        # Los procesos se crean recién cuando llega la primera tarea "proceso"
        self.procesos = ProcessPoolExecutor(self.config.procesos_cpu)
        self.workers = [
            asyncio.create_task(self._worker(i), name=f"worker-{i}")
            for i in range(self.config.workers)
        ]
        self.aceptando = True
        logger.info("%d workers iniciados (hilos CPU: %d, procesos CPU: %d)",
                    self.config.workers, self.config.hilos_cpu, self.config.procesos_cpu)

    def dejar_de_aceptar(self) -> None:
        # Se llama desde el manejador de señales: solo cambia un flag.
        self.aceptando = False

    async def apagar(self) -> Path:
        """Apagado ordenado. Devuelve la ruta del volcado."""
        self.aceptando = False

        # 1. Los reintentos programados no se disparan: quedan "pendiente"
        for espera in list(self.reintentos.values()):
            espera.cancel()

        # 2. Espero (con límite) a las que están en curso
        corriendo = set(self.en_curso.values())
        if corriendo:
            logger.info("Esperando hasta %.0f s a %d tareas en curso...",
                        self.config.limite_apagado, len(corriendo))
            _, sin_terminar = await asyncio.wait(corriendo, timeout=self.config.limite_apagado)
            if sin_terminar:
                logger.warning("Cancelando %d tareas que no terminaron a tiempo", len(sin_terminar))
                for t in sin_terminar:
                    self._motivo_cancelacion[t.get_name().removeprefix("tarea-")] = \
                        "Cancelada por apagado del servidor"
                    t.cancel()
                await asyncio.wait(sin_terminar, timeout=5)

        # 3. Cancelo los workers (están bloqueados en cola.get()) y los espero
        for w in self.workers:
            w.cancel()
        await asyncio.gather(*self.workers, return_exceptions=True)

        # 4. Vuelco el estado
        ruta = persistencia.volcar(
            self.config.dir_datos,
            [t.a_dict() for t in self.tareas.values()],
            {"estadisticas": self.estadisticas()},
        )
        logger.info("Estado volcado en %s", ruta)

        # 5. Libero recursos: conexiones HTTP, hilos y procesos
        await self.cliente_http.aclose()
        self.hilos.shutdown(wait=False, cancel_futures=True)
        self.procesos.shutdown(wait=False, cancel_futures=True)
        return ruta

    # ── operaciones de la API ────────────────────────────────────────────────

    def crear(self, pedido: CrearTarea, cliente: Optional[str] = None) -> Tarea:
        if not self.aceptando:
            raise NoAceptaTareas()
        tarea = Tarea(
            tipo=pedido.tipo,
            parametros=pedido.parametros,
            timeout=pedido.timeout or self.config.timeout_defecto,
            prioridad=pedido.prioridad,
            max_reintentos=pedido.max_reintentos,
            cliente=cliente,
        )
        try:
            # put_nowait: el POST nunca espera. Si la cola está llena, 503.
            self.cola.put_nowait((tarea.prioridad, tarea.id))
        except asyncio.QueueFull:
            raise ColaLlena() from None
        self.tareas[tarea.id] = tarea
        self._emitir(tarea, "creada")
        return tarea

    def obtener(self, id_tarea: str) -> Optional[Tarea]:
        return self.tareas.get(id_tarea)

    def listar(self, estado: Optional[Estado] = None, tipo: Optional[Tipo] = None) -> list[Tarea]:
        return [
            t for t in self.tareas.values()
            if (estado is None or t.estado == estado) and (tipo is None or t.tipo == tipo)
        ]

    async def cancelar(self, tarea: Tarea, motivo: str = "Cancelada por el usuario") -> Tarea:
        if tarea.estado in ESTADOS_FINALES:
            return tarea
        self._motivo_cancelacion[tarea.id] = motivo

        ejecucion = self.en_curso.get(tarea.id)
        if ejecucion is not None:
            # En ejecución: inyecto CancelledError en su próximo await y
            # espero a que limpie (cierra conexiones, deja de mandar bloques
            # de hash). El await no bloquea el loop: solo esta request espera.
            ejecucion.cancel()
            await asyncio.wait({ejecucion}, timeout=10)
        elif tarea.id in self.reintentos:
            # Esperando el backoff de un reintento: cancelo el temporizador
            self.reintentos.pop(tarea.id).cancel()

        # Si estaba en la cola, queda ahí pero el worker la descarta al
        # sacarla (borrado perezoso: asyncio.Queue no permite sacar del medio).
        # Si se canceló antes de llegar a correr, también se marca acá.
        self._finalizar(tarea, Estado.CANCELADA, error=motivo)
        return tarea

    def estadisticas(self) -> dict:
        totales = Counter({e.value: 0 for e in Estado})
        duraciones: dict[str, list[float]] = defaultdict(list)
        esperas: list[float] = []
        for t in self.tareas.values():
            totales[t.estado.value] += 1
            if t.estado == Estado.COMPLETADA and t.duracion is not None:
                duraciones[t.tipo.value].append(t.duracion)
            if t.iniciada_en is not None:
                esperas.append(t.iniciada_en - t.creada_en)

        def promedio(valores):
            return round(sum(valores) / len(valores), 4) if valores else None

        todas = [d for lista in duraciones.values() for d in lista]
        ocupados = len(self.en_curso)
        return {
            "total": len(self.tareas),
            "totales_por_estado": dict(totales),
            "tiempo_promedio_ejecucion": promedio(todas),
            "tiempo_promedio_ejecucion_por_tipo": {
                tipo.value: promedio(duraciones[tipo.value]) for tipo in Tipo
            },
            "tiempo_promedio_en_cola": promedio(esperas),
            "workers": {
                "total": len(self.workers),
                "ocupados": ocupados,
                "libres": len(self.workers) - ocupados,
            },
            "cola": {
                "encoladas": self.cola.qsize(),
                "por_prioridad": self.cola.tamanio_por_prioridad(),
                "maximo": self.config.max_cola,
            },
            "reintentos_programados": len(self.reintentos),
            "aceptando_tareas": self.aceptando,
        }

    # ── internos ─────────────────────────────────────────────────────────────

    async def _worker(self, numero: int) -> None:
        while True:
            _, id_tarea = await self.cola.get()
            try:
                tarea = self.tareas.get(id_tarea)
                # Cancelada mientras esperaba en la cola, o servidor apagándose
                if tarea is None or tarea.estado != Estado.PENDIENTE or not self.aceptando:
                    continue

                ejecucion = asyncio.create_task(self._ejecutar(tarea), name=f"tarea-{id_tarea}")
                self.en_curso[id_tarea] = ejecucion
                try:
                    # asyncio.wait NO relanza la excepción ni la cancelación de
                    # la tarea hija. Si hiciera `await ejecucion` y la tarea se
                    # cancela por DELETE, el CancelledError subiría hasta acá y
                    # mataría al worker: con N cancelaciones el pool quedaría
                    # vacío. Así, el worker solo muere si lo cancelan A ÉL.
                    await asyncio.wait({ejecucion})
                except asyncio.CancelledError:
                    # Cancelaron al worker (apagado): no dejo la tarea huérfana
                    ejecucion.cancel()
                    await asyncio.wait({ejecucion}, timeout=5)
                    raise
                finally:
                    self.en_curso.pop(id_tarea, None)

                if ejecucion.cancelled() and tarea.estado not in ESTADOS_FINALES:
                    # Cancelada antes de llegar a ejecutar su primera línea
                    self._finalizar(tarea, Estado.CANCELADA,
                                    error=self._motivo_cancelacion.get(id_tarea, "Cancelada"))
            except asyncio.CancelledError:
                raise
            except Exception:
                # Red de seguridad: un bug no debe tirar abajo al worker
                logger.exception("Error inesperado en worker-%d", numero)
            finally:
                self.cola.task_done()

    async def _ejecutar(self, tarea: Tarea) -> None:
        tarea.estado = Estado.EJECUTANDO
        tarea.intentos += 1
        tarea.iniciada_en = time.time()
        tarea.finalizada_en = None
        tarea.proximo_reintento_en = None
        self._emitir(tarea, "ejecutando")
        try:
            # asyncio.timeout cancela la corrutina al vencer y convierte ese
            # CancelledError en TimeoutError al salir del bloque.
            async with asyncio.timeout(tarea.timeout):
                resultado = await self._despachar(tarea)
        except asyncio.CancelledError:
            self._finalizar(tarea, Estado.CANCELADA,
                            error=self._motivo_cancelacion.get(tarea.id, "Cancelada"))
            raise  # hay que relanzarla para que la Task quede "cancelled"
        except TimeoutError:
            self._fallar(tarea, f"Timeout: superó el límite de {tarea.timeout} s")
        except Exception as e:
            logger.warning("Tarea %s falló: %r", tarea.id, e)
            self._fallar(tarea, f"{type(e).__name__}: {e}")
        else:
            tarea.resultado = resultado
            self._finalizar(tarea, Estado.COMPLETADA)

    async def _despachar(self, tarea: Tarea) -> dict:
        p = tarea.parametros
        if tarea.tipo == Tipo.DESCARGAR:
            return await tareas.descargar(p, self.cliente_http)
        if tarea.tipo == Tipo.HASHEAR:
            ejecutor = {"hilo": self.hilos, "proceso": self.procesos, "bloqueante": None}[p["modo"]]
            return await tareas.hashear(p, ejecutor)
        if tarea.tipo == Tipo.ESPERAR:
            return await tareas.esperar(p)
        raise ValueError(f"Tipo desconocido: {tarea.tipo}")

    def _fallar(self, tarea: Tarea, motivo: str) -> None:
        if tarea.intentos <= tarea.max_reintentos and self.aceptando:
            # Backoff exponencial: base * 1, 2, 4, 8...
            espera = self.config.backoff_base * 2 ** (tarea.intentos - 1)
            tarea.estado = Estado.PENDIENTE
            tarea.error = motivo
            tarea.finalizada_en = time.time()
            tarea.proximo_reintento_en = time.time() + espera
            self.reintentos[tarea.id] = asyncio.create_task(
                self._reencolar(tarea, espera), name=f"reintento-{tarea.id}")
            self._emitir(tarea, "reintento_programado", espera=espera)
        else:
            self._finalizar(tarea, Estado.FALLIDA, error=motivo)

    async def _reencolar(self, tarea: Tarea, espera: float) -> None:
        # Espera en su propia Task: el worker queda libre durante el backoff
        try:
            await asyncio.sleep(espera)
            if tarea.estado == Estado.PENDIENTE and self.aceptando:
                self.cola.put_nowait((tarea.prioridad, tarea.id))
        except asyncio.QueueFull:
            self._finalizar(tarea, Estado.FALLIDA, error="Cola llena al reintentar")
        finally:
            self.reintentos.pop(tarea.id, None)

    def _finalizar(self, tarea: Tarea, estado: Estado, error: Optional[str] = None) -> None:
        if tarea.estado in ESTADOS_FINALES:
            return  # idempotente
        tarea.estado = estado
        tarea.error = error if estado != Estado.COMPLETADA else None
        tarea.finalizada_en = time.time()
        tarea.proximo_reintento_en = None
        self._motivo_cancelacion.pop(tarea.id, None)
        self._emitir(tarea, estado.value)

    def _emitir(self, tarea: Tarea, evento: str, **extra) -> None:
        self.bus.publicar({
            "evento": evento,
            "id": tarea.id,
            "tipo": tarea.tipo.value,
            "estado": tarea.estado.value,
            "intentos": tarea.intentos,
            "error": tarea.error,
            **extra,
        })
