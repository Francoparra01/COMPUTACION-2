"""Bucle común a los 7 analizadores.

Cada analizador es un proceso independiente que:
  1. lee la lista de PIDs que publicó el recolector en el snapshot,
  2. extrae SU dimensión de cada proceso (función `analizar`),
  3. escribe el resultado en SU clave del snapshot (Manager.dict),
  4. avisa que está vivo (latido en un multiprocessing.Array),
  5. espera su intervalo, que lee de un multiprocessing.Value que el
     display puede cambiar en cualquier momento con + / -.

Cada clave del snapshot tiene UN solo escritor, así que no hay dos procesos
pisándose el mismo dato.
"""

import time

from senales import preparar_hijo


def correr(nombre, indice, analizar, snapshot, intervalo, latidos, verbose, detener):
    preparar_hijo()
    estado = {}  # estado privado entre ciclos (ej: jiffies previos para CPU%)

    while not detener.is_set():
        inicio = time.monotonic()
        procesos = snapshot.get("procesos") or {}
        pids = procesos.get("datos", {}).get("pids", [])

        try:
            datos = analizar(pids, estado, bool(verbose.value))
            # Reemplazo la clave entera de una vez: el display nunca ve un
            # resultado a medio armar (o ve el viejo completo, o el nuevo).
            snapshot[nombre] = {
                "datos": datos,
                "ts": time.time(),
                "duracion": round(time.monotonic() - inicio, 3),
            }
        except (ConnectionError, EOFError, BrokenPipeError):
            return  # el Manager se cerró: el monitor se está apagando
        except Exception as e:  # un bug en un parser no debe matar el proceso
            try:
                snapshot[f"error_{nombre}"] = f"{type(e).__name__}: {e}"
            except Exception:
                return

        latidos[indice] = time.time()

        # Espera interrumpible: se despierta si hay que apagar, y recalcula
        # el tiempo restante por si el intervalo cambió mientras dormía.
        while not detener.is_set():
            restante = intervalo.value - (time.monotonic() - inicio)
            if restante <= 0:
                break
            detener.wait(min(restante, 0.2))
