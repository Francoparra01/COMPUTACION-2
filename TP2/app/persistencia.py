"""Volcado del estado a JSON al apagar y detección de volcados previos."""

import json
import os
import time
from collections import Counter
from pathlib import Path


def volcar(directorio: Path, tareas: list[dict], extra: dict) -> Path:
    directorio.mkdir(parents=True, exist_ok=True)
    marca = time.strftime("%Y%m%d_%H%M%S")
    destino = directorio / f"estado_{marca}.json"
    datos = {"volcado_en": time.time(), **extra, "tareas": tareas}

    # Escritura atómica: escribo en un temporal y lo renombro. Si el proceso
    # muere a la mitad, no queda un JSON cortado con el nombre definitivo.
    temporal = destino.with_suffix(".json.tmp")
    with open(temporal, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=2, default=str)
    os.replace(temporal, destino)
    return destino


def ultimo_volcado(directorio: Path) -> tuple[Path, dict] | None:
    """Devuelve el volcado más reciente y un resumen, o None si no hay."""
    archivos = sorted(directorio.glob("estado_*.json"))
    if not archivos:
        return None
    ultimo = archivos[-1]
    try:
        with open(ultimo, encoding="utf-8") as f:
            datos = json.load(f)
        estados = Counter(t["estado"] for t in datos.get("tareas", []))
        return ultimo, {"total": sum(estados.values()), "por_estado": dict(estados)}
    except (OSError, ValueError, KeyError, TypeError) as e:
        return ultimo, {"error": f"no se pudo leer: {e}"}
