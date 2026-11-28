"""Configuración: intervalos por vista, mínimos y filtros por defecto."""

import json
import os

RUTA_CONFIG = os.environ.get("MONITOR_CONFIG", os.path.join(os.path.dirname(__file__), "..", "config.json"))

# Orden de las vistas = orden de los analizadores = índice en el Array de latidos
VISTAS = ["resumen", "memoria", "fds", "threads", "senales", "scheduling", "sistema"]

INTERVALOS_DEFAULT = {
    "resumen": 2.0, "memoria": 3.0, "fds": 5.0, "threads": 2.0,
    "senales": 10.0, "scheduling": 10.0, "sistema": 2.0,
}

# Mínimos de la consigna: bajar de acá carga demasiado al sistema
INTERVALOS_MINIMOS = {
    "resumen": 0.5, "memoria": 1.0, "fds": 2.0, "threads": 0.5,
    "senales": 5.0, "scheduling": 5.0, "sistema": 1.0,
}
INTERVALO_MAXIMO = 60.0

DEFAULTS = {
    "intervalos": INTERVALOS_DEFAULT,
    "filtro_comando": "",
    "filtro_usuario": "",
    "orden": "cpu",
    "intervalo_recolector": 1.0,
}


def acotar(vista, valor):
    return max(INTERVALOS_MINIMOS[vista], min(INTERVALO_MAXIMO, float(valor)))


def cargar(ruta=RUTA_CONFIG):
    """Lee config.json y completa lo que falte con los defaults.

    Si el archivo no existe o está mal, devuelve los defaults y el error
    (no se cae el monitor por un JSON mal escrito al hacer SIGHUP).
    """
    config = json.loads(json.dumps(DEFAULTS))  # copia profunda
    try:
        with open(ruta, encoding="utf-8") as f:
            leido = json.load(f)
    except (OSError, ValueError) as e:
        return config, f"{type(e).__name__}: {e}"

    intervalos = leido.get("intervalos", leido.get("intervalos_default", {}))
    for vista, valor in intervalos.items():
        if vista in INTERVALOS_DEFAULT:
            try:
                config["intervalos"][vista] = acotar(vista, valor)
            except (TypeError, ValueError):
                pass
    for clave in ("filtro_comando", "filtro_usuario"):
        if isinstance(leido.get(clave), str):
            config[clave] = leido[clave]
    if leido.get("orden") in ("cpu", "rss", "pid"):
        config["orden"] = leido["orden"]
    return config, None
