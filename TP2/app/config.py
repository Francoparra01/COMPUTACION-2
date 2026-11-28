"""Configuración de la plataforma, leída de variables de entorno.

Todo se puede ajustar desde docker-compose.yml sin tocar el código.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path


def _int(nombre: str, defecto: int) -> int:
    return int(os.environ.get(nombre, defecto))


def _float(nombre: str, defecto: float) -> float:
    return float(os.environ.get(nombre, defecto))


@dataclass
class Config:
    # Pool de workers (corrutinas que consumen de la cola)
    workers: int = field(default_factory=lambda: _int("WORKERS", 4))
    # Hilos y procesos para las tareas CPU-bound
    hilos_cpu: int = field(default_factory=lambda: _int("HILOS_CPU", 4))
    procesos_cpu: int = field(default_factory=lambda: _int("PROCESOS_CPU", os.cpu_count() or 2))
    # Tope de tareas encoladas: más allá de esto el POST responde 503
    max_cola: int = field(default_factory=lambda: _int("MAX_COLA", 10_000))
    # Timeout por defecto de cada tarea (segundos)
    timeout_defecto: float = field(default_factory=lambda: _float("TIMEOUT_DEFECTO", 60.0))
    # Apagado ordenado: cuánto esperar a las tareas en curso
    limite_apagado: float = field(default_factory=lambda: _float("LIMITE_APAGADO", 10.0))
    # Dónde se vuelca el estado al apagar
    dir_datos: Path = field(default_factory=lambda: Path(os.environ.get("DIR_DATOS", "data")))
    # Reintentos: espera = base * 2^(intento-1)
    backoff_base: float = field(default_factory=lambda: _float("BACKOFF_BASE", 1.0))
    # Descargas: conexiones simultáneas máximas entre TODAS las tareas
    max_conexiones: int = field(default_factory=lambda: _int("MAX_CONEXIONES", 100))
    timeout_descarga: float = field(default_factory=lambda: _float("TIMEOUT_DESCARGA", 15.0))
    # Rate limiting por cliente (token bucket). capacidad 0 = desactivado
    rate_capacidad: int = field(default_factory=lambda: _int("RATE_CAPACIDAD", 200))
    rate_recarga: float = field(default_factory=lambda: _float("RATE_RECARGA", 50.0))
    # Prioridades: cuántas tareas de cada nivel se sacan por ronda (anti-inanición)
    pesos_prioridad: tuple = (4, 2, 1)  # alta, normal, baja
