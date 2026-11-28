"""Modelos de datos: la tarea interna y los esquemas de la API."""

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, HttpUrl, model_validator


class Estado(str, Enum):
    PENDIENTE = "pendiente"
    EJECUTANDO = "ejecutando"
    COMPLETADA = "completada"
    FALLIDA = "fallida"
    CANCELADA = "cancelada"


ESTADOS_FINALES = {Estado.COMPLETADA, Estado.FALLIDA, Estado.CANCELADA}


class Tipo(str, Enum):
    DESCARGAR = "descargar"
    HASHEAR = "hashear"
    ESPERAR = "esperar"


class Prioridad(str, Enum):
    ALTA = "alta"
    NORMAL = "normal"
    BAJA = "baja"


# ── Parámetros de cada tipo de tarea (validados por pydantic) ────────────────

class ParamsDescargar(BaseModel):
    urls: list[HttpUrl] = Field(min_length=1, max_length=200)
    # "secuencial" existe solo para la medición 1 (comparar contra concurrente)
    modo: Literal["concurrente", "secuencial"] = "concurrente"


class ParamsHashear(BaseModel):
    texto: str = Field(max_length=10_000)
    iteraciones: int = Field(ge=1, le=100_000_000)
    algoritmo: Literal["sha256", "sha512", "md5"] = "sha256"
    # "hilo": ThreadPoolExecutor (no bloquea el loop, pero comparte el GIL)
    # "proceso": ProcessPoolExecutor (paralelismo real)
    # "bloqueante": corre en el event loop. Es un ANTI-PATRÓN a propósito,
    #               existe solo para la medición 2.
    modo: Literal["hilo", "proceso", "bloqueante"] = "hilo"


class ParamsEsperar(BaseModel):
    segundos: float = Field(ge=0, le=3600)


PARAMS_POR_TIPO = {
    Tipo.DESCARGAR: ParamsDescargar,
    Tipo.HASHEAR: ParamsHashear,
    Tipo.ESPERAR: ParamsEsperar,
}


class CrearTarea(BaseModel):
    tipo: Tipo
    parametros: dict[str, Any] = Field(default_factory=dict)
    timeout: Optional[float] = Field(default=None, gt=0, le=86_400)
    prioridad: Prioridad = Prioridad.NORMAL
    max_reintentos: int = Field(default=0, ge=0, le=10)

    @model_validator(mode="after")
    def validar_parametros(self):
        # Valida los parámetros según el tipo; si fallan, FastAPI responde 422
        modelo = PARAMS_POR_TIPO[self.tipo].model_validate(self.parametros)
        self.parametros = modelo.model_dump(mode="json")
        return self


# ── Tarea interna ────────────────────────────────────────────────────────────

@dataclass
class Tarea:
    tipo: Tipo
    parametros: dict
    timeout: float
    prioridad: Prioridad = Prioridad.NORMAL
    max_reintentos: int = 0
    cliente: Optional[str] = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    estado: Estado = Estado.PENDIENTE
    intentos: int = 0
    creada_en: float = field(default_factory=time.time)
    iniciada_en: Optional[float] = None
    finalizada_en: Optional[float] = None
    proximo_reintento_en: Optional[float] = None
    resultado: Any = None
    error: Optional[str] = None

    @property
    def duracion(self) -> Optional[float]:
        if self.iniciada_en is None:
            return None
        fin = self.finalizada_en or time.time()
        return round(fin - self.iniciada_en, 4)

    def a_dict(self) -> dict:
        return {
            "id": self.id,
            "tipo": self.tipo.value,
            "estado": self.estado.value,
            "prioridad": self.prioridad.value,
            "parametros": self.parametros,
            "timeout": self.timeout,
            "max_reintentos": self.max_reintentos,
            "intentos": self.intentos,
            "creada_en": self.creada_en,
            "iniciada_en": self.iniciada_en,
            "finalizada_en": self.finalizada_en,
            "proximo_reintento_en": self.proximo_reintento_en,
            "duracion": self.duracion,
            "resultado": self.resultado,
            "error": self.error,
        }
