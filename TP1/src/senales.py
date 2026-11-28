"""Manejo de señales del monitor.

Patrón self-pipe con signal.set_wakeup_fd: el handler de Python no hace
NADA. Cuando llega una señal, el handler de C que instala Python escribe el
número de la señal (1 byte) en el extremo de escritura de un pipe, y eso es
async-signal-safe porque write() lo es. El loop principal hace select() sobre
el extremo de lectura y procesa la señal "en frío", fuera del handler, donde
sí se puede abrir archivos, tomar locks, loggear, etc.
"""

import os
import signal
import threading
import time

# Señales que atiende el proceso principal
MANEJADAS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP,
             signal.SIGUSR1, signal.SIGUSR2, signal.SIGWINCH)

# Señales que los hijos ignoran: las atiende SOLO el principal
IGNORADAS_EN_HIJOS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP,
                      signal.SIGUSR1, signal.SIGUSR2)


def bloquear():
    """Bloquea las señales mientras se crean los hijos.

    fork() copia la máscara de señales, así que los hijos nacen con ellas
    bloqueadas. Si llegara un Ctrl+C justo mientras se crean, queda
    pendiente en vez de matar a un hijo a medio arrancar.
    """
    signal.pthread_sigmask(signal.SIG_BLOCK, MANEJADAS)


def preparar_hijo(al_quedar_huerfano=None):
    """Primera línea de cada proceso hijo.

    Ctrl+C manda SIGINT a TODO el grupo de procesos de la terminal, no solo
    al principal. Si los hijos no lo ignoraran, morirían cada uno por su lado
    (con traceback) en vez de cerrar ordenadamente cuando el principal lo
    decide. SIGWINCH queda por defecto: el display la necesita para curses.
    """
    signal.set_wakeup_fd(-1)  # no heredar el self-pipe del padre
    for s in IGNORADAS_EN_HIJOS:
        signal.signal(s, signal.SIG_IGN)
    signal.signal(signal.SIGWINCH, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, MANEJADAS)
    vigilar_padre(al_quedar_huerfano)


def vigilar_padre(al_quedar_huerfano=None):
    """Si el principal muere sin avisar (kill -9), el kernel le asigna otro
    padre a los hijos (init o un subreaper). Como los hijos ignoran SIGTERM,
    quedarían huérfanos para siempre. Un thread chequea cada segundo si
    getppid() cambió y, si cambió, termina el proceso (o llama al callback,
    que el display usa para salir ordenadamente y restaurar la terminal)."""
    padre = os.getppid()

    def vigilar():
        while True:
            time.sleep(1)
            if os.getppid() != padre:
                if al_quedar_huerfano is None:
                    os._exit(0)
                al_quedar_huerfano()
                return

    threading.Thread(target=vigilar, name="vigilar-padre", daemon=True).start()


def _handler_vacio(signum, frame):
    # Intencionalmente vacío: el aviso real viaja por el wakeup fd
    pass


def instalar_self_pipe():
    """Instala los handlers y devuelve el fd de lectura del self-pipe."""
    lectura, escritura = os.pipe()
    os.set_blocking(lectura, False)
    os.set_blocking(escritura, False)  # set_wakeup_fd exige no bloqueante
    signal.set_wakeup_fd(escritura, warn_on_full_buffer=False)
    for s in MANEJADAS:
        signal.signal(s, _handler_vacio)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, MANEJADAS)
    return lectura


def leer_senales(fd):
    """Vacía el self-pipe y devuelve las señales recibidas, en orden."""
    recibidas = []
    while True:
        try:
            datos = os.read(fd, 512)
        except BlockingIOError:
            break
        if not datos:
            break
        recibidas.extend(signal.Signals(b) for b in datos)
    return recibidas
