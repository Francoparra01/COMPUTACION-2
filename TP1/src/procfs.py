"""Helpers para leer y parsear /proc a mano (sin psutil).

Todas las funciones reciben `proc` como parámetro (por defecto "/proc") para
poder testearlas con un árbol de archivos de muestra en tests/muestras/.

Las funciones de lectura pueden lanzar FileNotFoundError, ProcessLookupError
o PermissionError: un proceso puede morir entre que lo listamos y lo leemos
(condición de carrera TOCTOU), así que el que llama tiene que atraparlas.
"""

import os
import signal
import stat as stat_mod

PROC = "/proc"
ERRORES_PROC = (FileNotFoundError, ProcessLookupError, PermissionError)

try:
    CLK_TCK = os.sysconf("SC_CLK_TCK")
except (ValueError, OSError):
    CLK_TCK = 100

ESTADOS = {
    "R": "Running (ejecutando o en cola)",
    "S": "Sleeping (espera interrumpible)",
    "D": "Disk sleep (espera no interrumpible)",
    "T": "Stopped (detenido por señal)",
    "t": "Tracing stop (detenido por debugger)",
    "Z": "Zombie (terminó, el padre no hizo wait)",
    "X": "Dead",
    "I": "Idle (hilo de kernel ocioso)",
}

POLITICAS = {0: "OTHER", 1: "FIFO", 2: "RR", 3: "BATCH", 5: "IDLE", 6: "DEADLINE"}


# ── Listados ─────────────────────────────────────────────────────────────────

def listar_pids(proc=PROC):
    """Los procesos son las carpetas numéricas de /proc."""
    return sorted(int(n) for n in os.listdir(proc) if n.isdigit())


def listar_tids(pid, proc=PROC):
    """Cada thread (LWP) es una carpeta en /proc/<pid>/task/."""
    return sorted(int(n) for n in os.listdir(f"{proc}/{pid}/task") if n.isdigit())


def leer(ruta):
    with open(ruta, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


# ── /proc/<pid>/stat ─────────────────────────────────────────────────────────

def parsear_stat(texto):
    """Parsea una línea de /proc/<pid>/stat (o task/<tid>/stat).

    El campo 2 (comm) va entre paréntesis y PUEDE tener espacios y paréntesis
    adentro, por ejemplo "(Web Content)" o "(a) b)". Por eso no sirve un
    split() directo: busco el ÚLTIMO ')' y parto desde ahí. Los números de
    campo son los de proc(5), empezando en 1.
    """
    ini = texto.index("(")
    fin = texto.rindex(")")
    resto = texto[fin + 2:].split()

    def campo(n):  # campo n de proc(5); el 3 (state) es resto[0]
        return resto[n - 3]

    return {
        "pid": int(texto[:ini]),
        "comm": texto[ini + 1:fin],
        "estado": campo(3),
        "ppid": int(campo(4)),
        "pgrp": int(campo(5)),
        "sid": int(campo(6)),
        "tty_nr": int(campo(7)),
        "minflt": int(campo(10)),
        "cminflt": int(campo(11)),
        "majflt": int(campo(12)),
        "cmajflt": int(campo(13)),
        "utime": int(campo(14)),
        "stime": int(campo(15)),
        "prioridad": int(campo(18)),
        "nice": int(campo(19)),
        "num_threads": int(campo(20)),
        "starttime": int(campo(22)),
        "vsize": int(campo(23)),
        "rss_paginas": int(campo(24)),
        "cpu_actual": int(campo(39)),
        "rt_priority": int(campo(40)),
        "policy": int(campo(41)),
    }


def leer_stat(pid, proc=PROC, tid=None):
    ruta = f"{proc}/{pid}/task/{tid}/stat" if tid else f"{proc}/{pid}/stat"
    return parsear_stat(leer(ruta))


# ── /proc/<pid>/status ───────────────────────────────────────────────────────

def parsear_status(texto):
    datos = {}
    for linea in texto.splitlines():
        clave, sep, valor = linea.partition(":")
        if sep:
            datos[clave] = valor.strip()
    return datos


def leer_status(pid, proc=PROC, tid=None):
    ruta = f"{proc}/{pid}/task/{tid}/status" if tid else f"{proc}/{pid}/status"
    return parsear_status(leer(ruta))


def kb(valor):
    """'1234 kB' -> 1234. Los hilos de kernel no tienen campos Vm*: 0."""
    if not valor:
        return 0
    return int(valor.split()[0])


# ── cmdline / comm ───────────────────────────────────────────────────────────

def leer_cmdline(pid, proc=PROC):
    """Los argumentos vienen separados por '\\0'. Vacío en hilos de kernel."""
    with open(f"{proc}/{pid}/cmdline", "rb") as f:
        crudo = f.read()
    return [a.decode("utf-8", "replace") for a in crudo.split(b"\0") if a]


def leer_comm(pid, proc=PROC, tid=None):
    ruta = f"{proc}/{pid}/task/{tid}/comm" if tid else f"{proc}/{pid}/comm"
    return leer(ruta).strip()


# ── Señales ──────────────────────────────────────────────────────────────────

def nombre_senal(numero):
    try:
        return signal.Signals(numero).name
    except ValueError:
        if signal.SIGRTMIN < numero < signal.SIGRTMAX:
            return f"SIGRTMIN+{numero - signal.SIGRTMIN}"
        return f"SIG{numero}"  # 32 y 33: reservadas por glibc para NPTL


def decodificar_mascara(hexa):
    """Máscara hexadecimal de 64 bits -> nombres de señales.

    El bit n (contando desde 0) representa la señal n+1: el bit 0 es SIGHUP (1),
    el bit 1 es SIGINT (2), el bit 14 es SIGTERM (15), etc.
    Ej: "0000000000004002" = bits 1 y 14 = SIGINT y SIGTERM.
    """
    valor = int(hexa, 16)
    return [nombre_senal(bit + 1) for bit in range(64) if valor >> bit & 1]


# ── Memoria: /proc/<pid>/maps ────────────────────────────────────────────────

def parsear_maps(texto):
    regiones = []
    for linea in texto.splitlines():
        partes = linea.split(maxsplit=5)
        if len(partes) < 5:
            continue
        inicio, fin = (int(x, 16) for x in partes[0].split("-"))
        regiones.append({
            "inicio": inicio,
            "fin": fin,
            "kb": (fin - inicio) // 1024,
            "permisos": partes[1],
            "ruta": partes[5].strip() if len(partes) == 6 else "",
        })
    return regiones


def categoria_segmento(permisos, ruta):
    """Agrupa una región de maps en text/data/heap/stack/shared/otros.

    El orden importa: [heap] y [stack] se identifican por nombre; después
    se mira el flag de compartido ('s' en la 4ta posición) y por último los
    permisos: ejecutable = código (text), escribible privado = datos.
    """
    if ruta == "[heap]":
        return "heap"
    if ruta.startswith("[stack"):
        return "stack"
    if permisos[3] == "s":
        return "shared"
    if permisos[2] == "x":
        return "text"
    if permisos[1] == "w":
        return "data"
    return "otros"  # solo lectura: .rodata, [vvar], etc.


def agrupar_segmentos(regiones):
    grupos = {c: {"kb": 0, "regiones": 0} for c in ("text", "data", "heap", "stack", "shared", "otros")}
    for r in regiones:
        g = grupos[categoria_segmento(r["permisos"], r["ruta"])]
        g["kb"] += r["kb"]
        g["regiones"] += 1
    return grupos


# ── File descriptors ─────────────────────────────────────────────────────────

def tipo_fd(destino, ruta_fd=None):
    """Infiere el tipo de FD a partir del destino del symlink."""
    if destino.startswith("socket:"):
        return "socket"
    if destino.startswith("pipe:"):
        return "pipe"
    if destino.startswith("anon_inode:"):
        return "anon_inode"
    if destino.startswith("/dev/shm/"):
        return "memoria_compartida"  # ej: el heap de multiprocessing (Value/Array)
    if destino.startswith("/dev/pts/") or destino.startswith("/dev/tty") or destino == "/dev/console":
        return "tty"
    if destino.startswith("/dev/"):
        return "dispositivo"
    if destino.startswith("/memfd:"):
        return "memfd"
    if destino.endswith(" (deleted)"):
        return "borrado"
    if destino.startswith("/"):
        if ruta_fd is not None:
            try:  # stat sigue el symlink del fd: es el archivo real
                if stat_mod.S_ISDIR(os.stat(ruta_fd).st_mode):
                    return "directorio"
            except OSError:
                pass
        return "archivo"
    return "otro"


def listar_fds(pid, proc=PROC):
    """[(numero, destino, tipo)] ordenados por número de FD."""
    base = f"{proc}/{pid}/fd"
    salida = []
    for nombre in sorted(os.listdir(base), key=int):
        ruta = f"{base}/{nombre}"
        try:
            destino = os.readlink(ruta)
        except PermissionError:
            raise  # sin permiso para ver destinos: que el analizador lo informe
        except OSError:
            continue  # se cerró entre el listdir y el readlink
        salida.append((int(nombre), destino, tipo_fd(destino, ruta)))
    return salida


# ── Sistema global ───────────────────────────────────────────────────────────

CAMPOS_CPU = ("user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal")


def leer_stat_global(proc=PROC):
    """Línea 'cpu' (jiffies acumulados desde el boot), cantidad de CPUs y btime."""
    datos = {"cpus": 0}
    for linea in leer(f"{proc}/stat").splitlines():
        partes = linea.split()
        if not partes:
            continue
        if partes[0] == "cpu":
            datos["cpu"] = dict(zip(CAMPOS_CPU, (int(x) for x in partes[1:9])))
        elif partes[0].startswith("cpu"):
            datos["cpus"] += 1
        elif partes[0] == "btime":
            datos["btime"] = int(partes[1])
        elif partes[0] == "ctxt":
            datos["ctxt"] = int(partes[1])
        elif partes[0] == "processes":
            datos["forks"] = int(partes[1])
    return datos


def porcentajes_cpu(anterior, actual):
    """Delta entre dos lecturas de la línea 'cpu' -> porcentajes."""
    deltas = {k: actual[k] - anterior[k] for k in CAMPOS_CPU}
    total = sum(deltas.values())
    if total <= 0:
        return {k: 0.0 for k in CAMPOS_CPU}
    return {k: round(100 * v / total, 1) for k, v in deltas.items()}


def leer_meminfo(proc=PROC):
    return {k: kb(v) for k, v in parsear_status(leer(f"{proc}/meminfo")).items()}


def leer_loadavg(proc=PROC):
    partes = leer(f"{proc}/loadavg").split()
    ejecutables, totales = partes[3].split("/")
    return {
        "1min": float(partes[0]), "5min": float(partes[1]), "15min": float(partes[2]),
        "ejecutables": int(ejecutables), "entidades": int(totales),
    }


def leer_uptime(proc=PROC):
    return float(leer(f"{proc}/uptime").split()[0])


# ── Usuarios ─────────────────────────────────────────────────────────────────

def cargar_usuarios(rutas=("/host/etc/passwd", "/etc/passwd")):
    """uid -> nombre. Con pid: host vemos procesos del HOST, así que primero
    se usa el /etc/passwd del host (montado en /host/etc/passwd): el del
    contenedor no tiene a los usuarios reales de la máquina."""
    for ruta in rutas:
        try:
            usuarios = {}
            for linea in leer(ruta).splitlines():
                partes = linea.split(":")
                if len(partes) > 2 and partes[2].isdigit():
                    usuarios[int(partes[2])] = partes[0]
            return usuarios
        except OSError:
            continue
    return {}


# ── CPU% por delta de jiffies ────────────────────────────────────────────────

def cpu_porcentaje(jiffies_antes, t_antes, jiffies_ahora, t_ahora, clk_tck=CLK_TCK):
    """% de UN núcleo (como top): 100% = un núcleo entero; puede pasar 100."""
    dt = t_ahora - t_antes
    if dt <= 0:
        return 0.0
    return round((jiffies_ahora - jiffies_antes) / clk_tck / dt * 100, 1)
