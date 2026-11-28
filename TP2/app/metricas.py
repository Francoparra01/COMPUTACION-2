"""Endpoint /metrics en formato de texto de Prometheus (sin librerías)."""

from app.modelos import Estado


def formato_prometheus(gestor) -> str:
    e = gestor.estadisticas()
    lineas = [
        "# HELP tareas_total Cantidad de tareas por estado.",
        "# TYPE tareas_total gauge",
    ]
    for estado in Estado:
        lineas.append(f'tareas_total{{estado="{estado.value}"}} {e["totales_por_estado"][estado.value]}')

    lineas += [
        "# HELP workers_ocupados Workers ejecutando una tarea.",
        "# TYPE workers_ocupados gauge",
        f"workers_ocupados {e['workers']['ocupados']}",
        "# HELP workers_total Tamaño del pool de workers.",
        "# TYPE workers_total gauge",
        f"workers_total {e['workers']['total']}",
        "# HELP cola_tareas Tareas esperando en la cola, por prioridad.",
        "# TYPE cola_tareas gauge",
    ]
    for prioridad, cantidad in e["cola"]["por_prioridad"].items():
        lineas.append(f'cola_tareas{{prioridad="{prioridad}"}} {cantidad}')

    lineas += [
        "# HELP tarea_duracion_promedio_segundos Duración promedio de las tareas completadas.",
        "# TYPE tarea_duracion_promedio_segundos gauge",
    ]
    for tipo, valor in e["tiempo_promedio_ejecucion_por_tipo"].items():
        if valor is not None:
            lineas.append(f'tarea_duracion_promedio_segundos{{tipo="{tipo}"}} {valor}')

    lineas += [
        "# HELP websocket_clientes Clientes conectados a /eventos.",
        "# TYPE websocket_clientes gauge",
        f"websocket_clientes {gestor.bus.conectados}",
    ]
    return "\n".join(lineas) + "\n"
