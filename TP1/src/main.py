"""Punto de entrada: arma la memoria compartida, lanza los procesos y supervisa.

Procesos (todos hijos de este, creados con fork):
  - Manager (servidor del snapshot compartido)
  - recolector
  - 7 analizadores (resumen, memoria, fds, threads, senales, scheduling, sistema)
  - agregador
  - display (TUI)

Este proceso principal es el manejador de señales y el supervisor: si un
analizador muere (por ejemplo con kill -9), lo detecta y lo vuelve a lanzar.
"""

import json
import logging
import multiprocessing as mp
import os
import select
import sys
import time
from collections import deque
from multiprocessing.managers import SyncManager

import agregador
import config as cfg
import display
import recolector
import senales
from compartido import Bandera
from analizadores import base, fds, memoria, resumen, scheduling, sistema, threads
from analizadores import senales as analizador_senales
from config import VISTAS

ANALIZADORES = {
    "resumen": resumen.analizar, "memoria": memoria.analizar, "fds": fds.analizar,
    "threads": threads.analizar, "senales": analizador_senales.analizar,
    "scheduling": scheduling.analizar, "sistema": sistema.analizar,
}
INDICE_RECOLECTOR = len(VISTAS)
INDICE_AGREGADOR = len(VISTAS) + 1

DIR_BASE = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
DIR_DUMPS = os.environ.get("MONITOR_DUMPS", os.path.join(DIR_BASE, "dumps"))
DIR_LOGS = os.environ.get("MONITOR_LOGS", os.path.join(DIR_BASE, "logs"))
ARCHIVO_PID = "/tmp/monitor.pid"

ctx = mp.get_context("fork")
log = logging.getLogger("monitor")


def dueno_de_la_carpeta(ruta):
    """El contenedor corre como root: le doy el archivo al dueño de la carpeta
    montada para que en el host no queden archivos que solo root puede borrar."""
    try:
        st = os.stat(os.path.dirname(ruta))
        os.chown(ruta, st.st_uid, st.st_gid)
    except OSError:
        pass


class Monitor:
    def __init__(self, con_display=True):
        self.config, error = cfg.cargar()
        self.con_display = con_display
        os.makedirs(DIR_LOGS, exist_ok=True)
        archivo_log = os.path.join(DIR_LOGS, "monitor.log")
        logging.basicConfig(filename=archivo_log, level=logging.INFO,
                            format="%(asctime)s %(levelname)-7s %(message)s")
        dueno_de_la_carpeta(archivo_log)
        if error:
            log.warning("config.json no se pudo leer (%s): uso los valores por defecto", error)

        # Bloqueo las señales ANTES de crear cualquier hijo (ver senales.bloquear)
        senales.bloquear()

        # El Manager es un proceso aparte. Arranca con preparar_hijo para que
        # un Ctrl+C no lo mate antes de que terminemos de apagar ordenadamente.
        self.manager = SyncManager(ctx=ctx)
        self.manager.start(initializer=senales.preparar_hijo)
        self.snapshot = self.manager.dict()

        # Memoria compartida "cruda" (sin proceso servidor), sin lock propio:
        # ver compartido.py para el porqué (sobrevivir a un kill -9).
        self.intervalos = {v: ctx.Value("d", self.config["intervalos"][v], lock=False) for v in VISTAS}
        self.verbose = ctx.Value("b", 0, lock=False)
        self.latidos = ctx.Array("d", len(VISTAS) + 2, lock=False)
        self.lock_control = ctx.Lock()  # solo lo usan el principal y el display
        self.detener = Bandera(ctx)
        self.comandos = ctx.Queue()  # principal -> display

        self.procesos = {}
        self.reinicios = {}

    # ── procesos hijos ───────────────────────────────────────────────────────

    def argumentos(self, nombre):
        if nombre in ANALIZADORES:
            return base.correr, (nombre, VISTAS.index(nombre), ANALIZADORES[nombre], self.snapshot,
                                 self.intervalos[nombre], self.latidos, self.verbose, self.detener)
        if nombre == "recolector":
            return recolector.correr, (self.snapshot, self.config["intervalo_recolector"],
                                       self.latidos, INDICE_RECOLECTOR, self.detener)
        if nombre == "agregador":
            return agregador.correr, (self.snapshot, self.intervalos, self.latidos,
                                      INDICE_AGREGADOR, self.detener)
        if nombre == "display":
            return display.correr, (self.snapshot, self.intervalos, self.verbose, self.latidos,
                                    self.lock_control, self.detener, self.comandos, os.getpid(),
                                    self.config)
        raise ValueError(nombre)

    def lanzar(self, nombre):
        funcion, args = self.argumentos(nombre)
        p = ctx.Process(target=funcion, args=args, name=nombre)
        p.start()
        self.procesos[nombre] = p
        return p

    def avisar_display(self, texto, alerta=False, **extra):
        if self.con_display:
            self.comandos.put({"texto": texto, "alerta": alerta, **extra})

    # ── señales ──────────────────────────────────────────────────────────────

    def atender(self, senal):
        nombre = senal.name
        log.info("Señal recibida: %s", nombre)
        if nombre in ("SIGINT", "SIGTERM"):
            self.detener.set()
        elif nombre == "SIGHUP":
            self.recargar_config()
        elif nombre == "SIGUSR1":
            ruta = self.volcar()
            self.avisar_display(f"SIGUSR1 recibida → snapshot volcado en {os.path.basename(ruta)}")
        elif nombre == "SIGUSR2":
            with self.lock_control:
                self.verbose.value = 0 if self.verbose.value else 1
            estado = "ON" if self.verbose.value else "OFF"
            log.info("Modo verbose %s", estado)
            self.avisar_display(f"SIGUSR2 recibida → modo verbose {estado}")
        elif nombre == "SIGWINCH":
            # curses ya repinta solo (KEY_RESIZE en el display); solo lo informo
            self.avisar_display("SIGWINCH recibida → terminal redimensionada, repintando")

    def recargar_config(self):
        self.config, error = cfg.cargar()
        if error:
            log.warning("SIGHUP: no se pudo leer config.json (%s)", error)
            self.avisar_display(f"SIGHUP: config.json inválido ({error})", alerta=True)
            return
        for vista, valor in self.config["intervalos"].items():
            with self.lock_control:
                self.intervalos[vista].value = valor
        log.info("SIGHUP: config recargada %s", self.config)
        self.avisar_display("SIGHUP recibida → config.json recargado (intervalos y filtros)",
                            tipo="config", filtro_comando=self.config["filtro_comando"],
                            filtro_usuario=self.config["filtro_usuario"], orden=self.config["orden"])

    def volcar(self):
        os.makedirs(DIR_DUMPS, exist_ok=True)
        ruta = os.path.join(DIR_DUMPS, time.strftime("dump_%Y%m%d_%H%M%S.json"))
        datos = {
            "generado": time.strftime("%Y-%m-%d %H:%M:%S"),
            "pid_monitor": os.getpid(),
            "verbose": bool(self.verbose.value),
            "intervalos": {v: x.value for v, x in self.intervalos.items()},
            # dict(...) trae una copia de TODO el snapshot en una sola llamada
            "snapshot": dict(self.snapshot),
        }
        temporal = ruta + ".tmp"
        with open(temporal, "w", encoding="utf-8") as f:
            json.dump(datos, f, ensure_ascii=False, indent=1, default=str)
        os.replace(temporal, ruta)  # atómico: nunca queda un dump a medias
        dueno_de_la_carpeta(ruta)
        log.info("Snapshot volcado en %s", ruta)
        return ruta

    # ── supervisión ──────────────────────────────────────────────────────────

    def supervisar(self):
        if not self.manager._process.is_alive():
            log.error("El Manager murió: no hay snapshot compartido, apago todo")
            self.detener.set()
            return
        for nombre, p in list(self.procesos.items()):
            if p.is_alive() or self.detener.is_set():
                continue
            if nombre == "display":
                log.info("El display terminó (exit code %s)", p.exitcode)
                self.detener.set()
                return
            # Un analizador (o el recolector/agregador) murió: lo relanzo.
            # Límite de 5 reinicios por minuto para no entrar en un bucle.
            historial = self.reinicios.setdefault(nombre, deque(maxlen=5))
            if len(historial) == 5 and time.time() - historial[0] < 60:
                log.error("%s murió 5 veces en un minuto: no lo relanzo más", nombre)
                self.avisar_display(f"{nombre} murió 5 veces en un minuto: queda detenido", alerta=True)
                self.procesos.pop(nombre)
                continue
            historial.append(time.time())
            nuevo = self.lanzar(nombre)
            log.warning("%s (PID %s) murió con código %s; relanzado como PID %s",
                        nombre, p.pid, p.exitcode, nuevo.pid)
            self.avisar_display(f"{nombre} (PID {p.pid}) murió (código {p.exitcode}): "
                                f"relanzado como PID {nuevo.pid}", alerta=True)

    def modo_daemon(self, ultimo):
        """Sin terminal: cada 10 s loggea un resumen del sistema (bonus)."""
        if time.time() - ultimo < 10:
            return ultimo
        agregado = (self.snapshot.get("agregado") or {}).get("datos", {})
        s = (self.snapshot.get("sistema") or {}).get("datos", {})
        if s:
            log.info("procesos=%s threads=%s load=%s top_cpu=%s alertas=%s", s["procesos"], s["threads"],
                     s["load"]["1min"], [(p["pid"], p["comm"], p["cpu"]) for p in agregado.get("top_cpu", [])],
                     agregado.get("alertas", []))
        return time.time()

    # ── ciclo de vida ────────────────────────────────────────────────────────

    def correr(self):
        nombres = ["recolector", *VISTAS, "agregador"] + (["display"] if self.con_display else [])
        for nombre in nombres:
            self.lanzar(nombre)
        fd_senales = senales.instalar_self_pipe()  # desbloquea las señales
        with open(ARCHIVO_PID, "w") as f:
            f.write(str(os.getpid()))
        log.info("Monitor iniciado (PID %s). Hijos: %s", os.getpid(),
                 {n: p.pid for n, p in self.procesos.items()})
        if not self.con_display:
            print(f"Monitor en modo daemon (PID {os.getpid()}). Log: {DIR_LOGS}/monitor.log", flush=True)

        ultimo_log = 0.0
        while not self.detener.is_set():
            listos, _, _ = select.select([fd_senales], [], [], 0.5)
            if listos:
                for senal in senales.leer_senales(fd_senales):
                    self.atender(senal)
            self.supervisar()
            if not self.con_display:
                ultimo_log = self.modo_daemon(ultimo_log)
        self.apagar()

    def apagar(self):
        log.info("Apagando: esperando a los procesos hijos")
        self.detener.set()  # todos los hijos miran esta bandera en sus loops

        # Primero el display, para que devuelva la terminal a su estado normal
        orden = sorted(self.procesos.items(), key=lambda kv: kv[0] != "display")
        for nombre, p in orden:
            p.join(timeout=3)
            if p.is_alive():
                log.warning("%s no terminó a tiempo: terminate()", nombre)
                p.terminate()
                p.join(timeout=1)

        # Cierro la Queue de avisos. El display ya terminó, así que los avisos
        # que hayan quedado sin leer se descartan: no espero al hilo
        # alimentador (si el pipe estuviera lleno, join_thread no volvería).
        self.comandos.close()
        self.comandos.cancel_join_thread()
        self.manager.shutdown()
        try:
            os.remove(ARCHIVO_PID)
        except OSError:
            pass
        log.info("Monitor apagado limpiamente")
        logging.shutdown()  # flush del archivo de log
        print("Monitor apagado limpiamente.", flush=True)


def main():
    con_display = os.isatty(0) and os.environ.get("MODO") != "daemon" and "--daemon" not in sys.argv
    Monitor(con_display=con_display).correr()


if __name__ == "__main__":
    main()
