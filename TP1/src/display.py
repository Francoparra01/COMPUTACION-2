"""Display: TUI con curses.

Arriba siempre está la lista de procesos (filtrable, ordenable, navegable) y
abajo un panel de detalle que cambia según la vista activa (1-7).

Corre en su propio proceso. Lee el snapshot (Manager.dict) varias veces por
segundo y escribe los intervalos en los multiprocessing.Value que leen los
analizadores. Recibe avisos del proceso principal (señales recibidas,
config recargada) por una multiprocessing.Queue.
"""

import curses
import locale
import os
import queue
import textwrap
import time
from collections import deque

from config import INTERVALOS_MINIMOS, VISTAS, acotar
from procfs import ESTADOS
from senales import preparar_hijo

NOMBRES = {"resumen": "Resumen", "memoria": "Memoria", "fds": "FDs", "threads": "Threads",
           "senales": "Señales", "scheduling": "Scheduling", "sistema": "Sistema"}
TECLAS_VISTA = {"1": "resumen", "r": "resumen", "2": "memoria", "m": "memoria",
                "3": "fds", "f": "fds", "4": "threads", "t": "threads",
                "5": "senales", "s": "senales", "6": "scheduling", "p": "scheduling",
                "7": "sistema", "g": "sistema"}
ORDENES = ["cpu", "rss", "pid"]
LARGO_HISTORIAL = 60
BLOQUES = "▁▂▃▄▅▆▇█"

AYUDA = [
    "VISTAS",
    "  1 / r  Resumen        5 / s  Señales",
    "  2 / m  Memoria        6 / p  Scheduling",
    "  3 / f  FDs            7 / g  Sistema global",
    "  4 / t  Threads",
    "",
    "LISTA DE PROCESOS",
    "  ↑ ↓ PgUp PgDn Inicio Fin   Moverse",
    "  Enter   Fijar (pin) el proceso: sigue seleccionado aunque cambie el orden",
    "  /       Filtrar por comando          u   Filtrar por usuario",
    "  c       Ordenar por CPU% / RSS / PID",
    "  a       Vista de árbol (jerarquía padre-hijo)",
    "  Esc     Borrar filtros",
    "",
    "OTROS",
    "  + / -   Intervalo del analizador de la vista activa",
    "  [ / ]   Desplazar el panel de detalle",
    "  h / ?   Esta ayuda           q   Salir",
    "",
    "SEÑALES AL MONITOR (kill -SEÑAL <pid del monitor>)",
    "  SIGINT/SIGTERM salir  SIGHUP recargar config.json",
    "  SIGUSR1 dump a JSON   SIGUSR2 modo verbose",
    "",
    "Cualquier tecla para cerrar",
]


# ── Lógica pura (testeable sin terminal) ────────────────────────────────────

def filtrar(procesos, filtro_comando="", filtro_usuario=""):
    fc = filtro_comando.lower()
    fu = filtro_usuario.lower()
    salida = []
    for p in procesos:
        if fc and fc not in p["comando"].lower():
            continue
        if fu and not (fu == str(p["uid"]) or fu in p["usuario"].lower()):
            continue
        salida.append(p)
    return salida


def ordenar(procesos, orden):
    if orden == "pid":
        return sorted(procesos, key=lambda p: p["pid"])
    clave = "cpu" if orden == "cpu" else "rss_kb"
    return sorted(procesos, key=lambda p: (-p[clave], p["pid"]))


def armar_arbol(procesos, orden):
    """[(proceso, prefijo)] en orden DFS, como pstree."""
    por_pid = {p["pid"]: p for p in procesos}
    hijos = {}
    raices = []
    for p in procesos:
        if p["ppid"] in por_pid and p["ppid"] != p["pid"]:
            hijos.setdefault(p["ppid"], []).append(p)
        else:
            raices.append(p)

    salida = []

    def visitar(p, prefijo, es_ultimo, raiz):
        rama = "" if raiz else ("└─ " if es_ultimo else "├─ ")
        salida.append((p, prefijo + rama))
        nuevo = prefijo if raiz else prefijo + ("   " if es_ultimo else "│  ")
        lista = ordenar(hijos.get(p["pid"], []), orden)
        for i, h in enumerate(lista):
            visitar(h, nuevo, i == len(lista) - 1, False)

    for r in ordenar(raices, orden):
        visitar(r, "", True, True)
    return salida


def cambiar_intervalo(vista, valor, signo):
    """+ / -: pasos de 0.5 s por debajo de 5 s y de 1 s por arriba."""
    paso = 0.5 if (valor < 5 or (signo < 0 and valor <= 5)) else 1.0
    return acotar(vista, valor + signo * paso)


def tamanio(kb):
    for unidad, factor in (("GiB", 1024 ** 2), ("MiB", 1024)):
        if kb >= factor:
            return f"{kb / factor:.1f} {unidad}"
    return f"{kb} KiB"


def duracion(segundos):
    segundos = int(segundos)
    d, resto = divmod(segundos, 86400)
    h, resto = divmod(resto, 3600)
    m, s = divmod(resto, 60)
    if d:
        return f"{d}d {h}h {m}m"
    if h:
        return f"{h}h {m}m"
    return f"{m}m {s}s"


def sparkline(valores, ancho, maximo=None):
    valores = list(valores)[-ancho:]
    if not valores:
        return ""
    tope = maximo or max(valores) or 1
    return "".join(BLOQUES[min(len(BLOQUES) - 1, int(v / tope * (len(BLOQUES) - 1)))] for v in valores)


def barra(porcentaje, ancho):
    llenos = int(round(porcentaje / 100 * ancho))
    return "█" * llenos + "░" * (ancho - llenos)


# ── Estado de la interfaz ────────────────────────────────────────────────────

class Interfaz:
    def __init__(self, snapshot, intervalos, verbose, latidos, lock_control, detener, comandos,
                 pid_monitor, config):
        self.snapshot = snapshot
        self.intervalos = intervalos
        self.verbose = verbose
        self.latidos = latidos
        self.lock_control = lock_control
        self.detener = detener
        self.comandos = comandos
        self.pid_monitor = pid_monitor

        self.vista = "resumen"
        self.orden = config.get("orden", "cpu")
        self.filtro_comando = config.get("filtro_comando", "")
        self.filtro_usuario = config.get("filtro_usuario", "")
        self.arbol = False
        self.ayuda = False
        self.entrada = None          # ("comando"|"usuario", texto) mientras se escribe
        self.cursor = 0
        self.desplazamiento = 0
        self.desplazamiento_detalle = 0
        self.pin = None
        self.filas = []
        self.mensaje = None          # (texto, hasta_cuando, es_alerta)
        self.historial = {}          # pid -> (deque cpu, deque rss) — bonus histórico
        self.ts_resumen = None
        self.colores = {}
        self.limpiar = False

    # ── datos ────────────────────────────────────────────────────────────────

    def leer(self, clave):
        """Cada snapshot.get() es UNA llamada al Manager que devuelve una copia
        completa y consistente de esa clave."""
        try:
            return self.snapshot.get(clave) or {}
        except (ConnectionError, EOFError, BrokenPipeError):
            self.detener.set()
            return {}

    def actualizar_historial(self, resumen):
        if resumen.get("ts") == self.ts_resumen:
            return
        self.ts_resumen = resumen.get("ts")
        vivos = resumen.get("datos", {})
        for pid, p in vivos.items():
            cpu, rss = self.historial.setdefault(pid, (deque(maxlen=LARGO_HISTORIAL),
                                                       deque(maxlen=LARGO_HISTORIAL)))
            cpu.append(p["cpu"])
            rss.append(p["rss_kb"])
        for pid in list(self.historial):
            if pid not in vivos:
                del self.historial[pid]

    def procesar_comandos(self):
        while True:
            try:
                cmd = self.comandos.get_nowait()
            except queue.Empty:
                return
            except (OSError, EOFError, ValueError):
                return
            if cmd.get("tipo") == "config":
                self.filtro_comando = cmd["filtro_comando"]
                self.filtro_usuario = cmd["filtro_usuario"]
                self.orden = cmd["orden"]
            if cmd.get("texto"):
                self.avisar(cmd["texto"], alerta=cmd.get("alerta", False))

    def avisar(self, texto, alerta=False, segundos=6):
        self.mensaje = (texto, time.time() + segundos, alerta)

    # ── teclado ──────────────────────────────────────────────────────────────

    def tecla(self, k):
        if self.ayuda:
            self.ayuda = False
            return
        if self.entrada is not None:
            self.tecla_entrada(k)
            return

        if k in TECLAS_VISTA:
            self.vista = TECLAS_VISTA[k]
            self.desplazamiento_detalle = 0
        elif k in (curses.KEY_UP, "k"):
            self.mover(-1)
        elif k in (curses.KEY_DOWN, "j"):
            self.mover(1)
        elif k == curses.KEY_PPAGE:
            self.mover(-self.alto_lista)
        elif k == curses.KEY_NPAGE:
            self.mover(self.alto_lista)
        elif k == curses.KEY_HOME:
            self.mover(-len(self.filas))
        elif k == curses.KEY_END:
            self.mover(len(self.filas))
        elif k in ("\n", "\r", curses.KEY_ENTER):
            self.alternar_pin()
        elif k == "/":
            self.entrada = ("comando", self.filtro_comando)
        elif k == "u":
            self.entrada = ("usuario", self.filtro_usuario)
        elif k == "c":
            self.orden = ORDENES[(ORDENES.index(self.orden) + 1) % len(ORDENES)]
            self.avisar(f"Ordenando por {self.orden.upper()}")
        elif k == "a":
            self.arbol = not self.arbol
        elif k in ("+", "=", "-"):
            valor = self.intervalos[self.vista]
            # El principal también escribe estos Value (SIGHUP). Sin el lock,
            # leer-sumar-escribir podría pisar una actualización del otro.
            with self.lock_control:
                nuevo = cambiar_intervalo(self.vista, valor.value, -1 if k == "-" else 1)
                valor.value = nuevo
            minimo = INTERVALOS_MINIMOS[self.vista]
            extra = f" (mínimo {minimo} s)" if nuevo == minimo and k == "-" else ""
            self.avisar(f"Intervalo de {NOMBRES[self.vista]}: {nuevo:.1f} s{extra}")
        elif k == "]":
            self.desplazamiento_detalle += 5
        elif k == "[":
            self.desplazamiento_detalle = max(0, self.desplazamiento_detalle - 5)
        elif k == "\x1b":
            self.filtro_comando = self.filtro_usuario = ""
        elif k in ("h", "?"):
            self.ayuda = True
        elif k in ("q", "Q"):
            self.detener.set()

    def tecla_entrada(self, k):
        campo, texto = self.entrada
        if k in ("\n", "\r", curses.KEY_ENTER):
            if campo == "comando":
                self.filtro_comando = texto
            else:
                self.filtro_usuario = texto
            self.entrada = None
            self.cursor = self.desplazamiento = 0
        elif k == "\x1b":
            self.entrada = None
        elif k in (curses.KEY_BACKSPACE, "\x7f", "\x08"):
            self.entrada = (campo, texto[:-1])
        elif isinstance(k, str) and k.isprintable():
            self.entrada = (campo, texto + k)

    def mover(self, delta):
        if not self.filas:
            return
        self.cursor = max(0, min(len(self.filas) - 1, self.cursor + delta))
        self.desplazamiento_detalle = 0
        if self.pin is not None:  # con pin, el pin acompaña al cursor
            self.pin = self.filas[self.cursor][0]["pid"]

    def alternar_pin(self):
        if not self.filas:
            return
        pid = self.filas[self.cursor][0]["pid"]
        self.pin = None if self.pin == pid else pid
        self.avisar(f"PID {pid} fijado" if self.pin else "Pin quitado")

    # ── dibujo ───────────────────────────────────────────────────────────────

    def iniciar_colores(self):
        if not curses.has_colors():
            return
        curses.start_color()
        curses.use_default_colors()
        pares = {"titulo": (curses.COLOR_BLACK, curses.COLOR_CYAN),
                 "alerta": (curses.COLOR_RED, -1), "ok": (curses.COLOR_GREEN, -1),
                 "aviso": (curses.COLOR_YELLOW, -1), "kernel": (curses.COLOR_BLUE, -1),
                 "pestana": (curses.COLOR_BLACK, curses.COLOR_WHITE)}
        for i, (nombre, (fg, bg)) in enumerate(pares.items(), start=1):
            curses.init_pair(i, fg, bg)
            self.colores[nombre] = curses.color_pair(i)

    def color(self, nombre):
        return self.colores.get(nombre, 0)

    def poner(self, y, x, texto, attr=0):
        alto, ancho = self.pantalla.getmaxyx()
        if not (0 <= y < alto) or x >= ancho:
            return
        texto = str(texto)[: max(0, ancho - x - (1 if y == alto - 1 else 0))]
        try:
            self.pantalla.addstr(y, x, texto, attr)
        except curses.error:
            pass

    def dibujar(self, resumen, sistema, agregado, detalle):
        p = self.pantalla
        if self.limpiar:
            p.clear()  # repintado completo (ver bucle)
            self.limpiar = False
        else:
            p.erase()
        alto, ancho = p.getmaxyx()
        if alto < 16 or ancho < 70:
            self.poner(0, 0, f"Terminal muy chica ({ancho}x{alto}). Mínimo 70x16.")
            p.refresh()
            return

        procesos = list(resumen.get("datos", {}).values())
        visibles = filtrar(procesos, self.filtro_comando, self.filtro_usuario)
        self.filas = armar_arbol(visibles, self.orden) if self.arbol else \
            [(x, "") for x in ordenar(visibles, self.orden)]

        # Con pin, el cursor sigue al PID aunque cambie de fila
        if self.pin is not None:
            fila = next((i for i, (x, _) in enumerate(self.filas) if x["pid"] == self.pin), None)
            if fila is None and procesos and self.pin not in resumen.get("datos", {}):
                self.avisar(f"El proceso fijado (PID {self.pin}) terminó", alerta=True)
                self.pin = None
            elif fila is not None:
                self.cursor = fila
        self.cursor = max(0, min(self.cursor, len(self.filas) - 1))

        self.alto_lista = max(4, (alto - 6) * 45 // 100)
        self.dibujar_titulo(ancho)
        self.dibujar_global(1, sistema.get("datos", {}))
        self.dibujar_lista(2, ancho, len(procesos))
        y_pestanas = 3 + self.alto_lista
        self.dibujar_pestanas(y_pestanas, ancho, detalle)

        seleccionado = self.filas[self.cursor][0] if self.filas else None
        lineas = self.lineas_detalle(seleccionado, resumen, sistema, agregado, detalle, ancho - 2)
        alto_detalle = alto - 2 - (y_pestanas + 1)
        self.desplazamiento_detalle = min(self.desplazamiento_detalle, max(0, len(lineas) - alto_detalle))
        for i, (texto, attr) in enumerate(lineas[self.desplazamiento_detalle:][:alto_detalle]):
            self.poner(y_pestanas + 1 + i, 1, texto, attr)
        if len(lineas) > alto_detalle:
            self.poner(alto - 3, ancho - 26, f"[ ] desplazar ({self.desplazamiento_detalle}/{len(lineas)})",
                       curses.A_DIM)

        self.dibujar_estado(alto - 2, ancho, agregado.get("datos", {}))
        self.dibujar_pie(alto - 1, ancho)
        if self.ayuda:
            self.dibujar_ayuda(alto, ancho)
        p.refresh()

    def dibujar_titulo(self, ancho):
        partes = [" Monitor TP1", f"PID {self.pid_monitor}",
                  f"Vista: {NOMBRES[self.vista]} ⟳{self.intervalos[self.vista].value:.1f}s",
                  f"Orden: {self.orden.upper()}"]
        if self.filtro_comando:
            partes.append(f"Comando~'{self.filtro_comando}'")
        if self.filtro_usuario:
            partes.append(f"Usuario~'{self.filtro_usuario}'")
        if self.arbol:
            partes.append("ÁRBOL")
        if self.verbose.value:
            partes.append("VERBOSE")
        self.poner(0, 0, " │ ".join(partes).ljust(ancho), self.color("titulo") | curses.A_BOLD)

    def dibujar_global(self, y, s):
        if not s:
            self.poner(y, 1, "Esperando datos del sistema...", curses.A_DIM)
            return
        cpu = s.get("cpu") or {}
        mem = s["memoria"]
        usada = mem["MemTotal"] - mem["MemAvailable"]
        z = s["por_estado"].get("Z", 0)
        texto = (f"CPU {100 - cpu.get('idle', 100):4.1f}%  │ Load {s['load']['1min']:.2f} "
                 f"{s['load']['5min']:.2f} {s['load']['15min']:.2f} │ Mem {tamanio(usada)}/"
                 f"{tamanio(mem['MemTotal'])} │ Procs {s['procesos']} ({s['por_estado'].get('R', 0)} R"
                 f"{f', {z} Z' if z else ''}) │ Threads {s['threads']} │ Up {duracion(s['uptime'])}")
        self.poner(y, 1, texto, self.color("alerta") if z else 0)

    def dibujar_lista(self, y, ancho, total):
        verbose = self.verbose.value
        cab = f"{'PID':>7} {'PPID':>7} " if verbose else f"{'PID':>7} "
        cab += f"{'USUARIO':<10} E {'CPU%':>6} {'RSS':>10} {'THR':>4}  COMANDO"
        info = f" {len(self.filas)}/{total} procesos "
        self.poner(y, 0, cab.ljust(ancho - len(info) - 1) + info, curses.A_BOLD | curses.A_UNDERLINE)

        if self.cursor < self.desplazamiento:
            self.desplazamiento = self.cursor
        elif self.cursor >= self.desplazamiento + self.alto_lista:
            self.desplazamiento = self.cursor - self.alto_lista + 1

        for i, (proc, prefijo) in enumerate(self.filas[self.desplazamiento:][:self.alto_lista]):
            indice = self.desplazamiento + i
            marca = "▶" if proc["pid"] == self.pin else " "
            fila = f"{marca}{proc['pid']:>6} "
            if verbose:
                fila += f"{proc['ppid']:>7} "
            fila += (f"{proc['usuario'][:10]:<10} {proc['estado']} {proc['cpu']:>6.1f} "
                     f"{tamanio(proc['rss_kb']):>10} {proc['threads']:>4}  {prefijo}{proc['comando']}")
            attr = 0
            if proc["estado"] == "Z":
                attr = self.color("alerta")
            elif proc["kernel"]:
                attr = self.color("kernel")
            if indice == self.cursor:
                attr = curses.A_REVERSE | (curses.A_BOLD if self.pin else 0)
            self.poner(y + 1 + i, 0, fila.ljust(ancho), attr)

    def dibujar_pestanas(self, y, ancho, detalle):
        x = 0
        for i, vista in enumerate(VISTAS, start=1):
            texto = f" {i} {NOMBRES[vista]} "
            attr = self.color("titulo") | curses.A_BOLD if vista == self.vista else self.color("pestana")
            self.poner(y, x, texto, attr)
            x += len(texto) + 1
        ts = detalle.get("ts")
        if ts:
            edad = time.time() - ts
            atrasado = edad > 3 * self.intervalos[self.vista].value + 2
            texto = f" datos de hace {edad:.1f}s · lectura {detalle.get('duracion', 0) * 1000:.0f}ms "
            self.poner(y, ancho - len(texto) - 1, texto, self.color("aviso") if atrasado else curses.A_DIM)

    def dibujar_estado(self, y, ancho, agregado):
        if self.mensaje and time.time() < self.mensaje[1]:
            texto, _, alerta = self.mensaje
            self.poner(y, 1, f"» {texto}", self.color("alerta" if alerta else "ok") | curses.A_BOLD)
            return
        alertas = agregado.get("alertas", [])
        if alertas:
            extra = f"  (+{len(alertas) - 1} más en la vista 7)" if len(alertas) > 1 else ""
            self.poner(y, 1, f"⚠ {alertas[0]}{extra}", self.color("alerta"))

    def dibujar_pie(self, y, ancho):
        if self.entrada is not None:
            campo, texto = self.entrada
            self.poner(y, 0, f" Filtrar por {campo}: {texto}█   (Enter aplica, Esc cancela, vacío = sin filtro)".ljust(ancho),
                       self.color("titulo"))
            return
        self.poner(y, 0, (" 1-7 vistas  ↑↓ mover  Enter pin  / comando  u usuario  c orden  a árbol"
                          "  +/- intervalo  h ayuda  q salir").ljust(ancho), self.color("pestana"))

    def dibujar_ayuda(self, alto, ancho):
        w = min(ancho - 4, max(len(l) for l in AYUDA) + 4)
        h = min(alto - 2, len(AYUDA) + 2)
        y0, x0 = (alto - h) // 2, (ancho - w) // 2
        for i in range(h):
            self.poner(y0 + i, x0, " " * w, self.color("pestana"))
        self.poner(y0, x0 + 2, " Ayuda ", self.color("titulo") | curses.A_BOLD)
        for i, linea in enumerate(AYUDA[: h - 2]):
            self.poner(y0 + 1 + i, x0 + 2, linea, self.color("pestana"))

    # ── paneles de detalle ───────────────────────────────────────────────────

    def lineas_detalle(self, proc, resumen, sistema, agregado, detalle, ancho):
        if self.vista == "sistema":
            return self.detalle_sistema(sistema.get("datos", {}), agregado.get("datos", {}), ancho)
        if proc is None:
            return [("No hay procesos que coincidan con el filtro.", curses.A_DIM)]
        pid = proc["pid"]
        cab = [(f"PID {pid} · {proc['comm']} · {proc['usuario']}", curses.A_BOLD)]
        if self.vista == "resumen":
            return self.detalle_resumen(proc, resumen.get("datos", {}), ancho)
        datos = detalle.get("datos", {}).get(pid)
        if datos is None:
            return cab + [("Sin datos todavía (o sin permiso para leer este proceso).", curses.A_DIM)]
        metodo = getattr(self, f"detalle_{self.vista}")
        return cab + metodo(datos, ancho)

    def detalle_resumen(self, p, todos, ancho):
        padre = todos.get(p["ppid"], {}).get("comm", "?") if p["ppid"] else "—"
        lineas = [
            (f"PID {p['pid']}   PPID {p['ppid']} ({padre})   Usuario {p['usuario']} "
             f"(uid {p['uid']}, gid {p['gid']})", curses.A_BOLD),
            (f"Estado {p['estado']} — {ESTADOS.get(p['estado'], '?')}", 0),
            (f"CPU {p['cpu']:.1f}% (de un núcleo)   RSS {tamanio(p['rss_kb'])}   Threads {p['threads']}", 0),
            ("", 0),
        ]
        for i, trozo in enumerate(textwrap.wrap(p["comando"], ancho - 10) or [""]):
            lineas.append((("Comando: " if i == 0 else "         ") + trozo, 0))
        hist = self.historial.get(p["pid"])
        if hist and len(hist[0]) > 1:
            cpu, rss = hist
            lineas += [("", 0), (f"Histórico (últimas {len(cpu)} lecturas):", curses.A_BOLD),
                       (f"  CPU% {sparkline(cpu, ancho - 25, max(100, max(cpu)))}  máx {max(cpu):.1f}%", 0),
                       (f"  RSS  {sparkline(rss, ancho - 25)}  máx {tamanio(max(rss))}", 0)]
        return lineas

    def detalle_memoria(self, m, ancho):
        lineas = [
            (f"VmSize {tamanio(m['VmSize']):>11}   VmRSS {tamanio(m['VmRSS']):>11}   "
             f"VmHWM (pico RSS) {tamanio(m['VmHWM']):>11}   VmSwap {tamanio(m['VmSwap'])}", 0),
            (f"VmData {tamanio(m['VmData']):>11}   VmStk {tamanio(m['VmStk']):>11}   "
             f"VmExe {tamanio(m['VmExe']):>11}   VmLib {tamanio(m['VmLib'])}", 0),
            (f"Page faults: minor {m['minflt']:,}  major {m['majflt']:,}   "
             f"(hijos esperados: minor {m['cminflt']:,}  major {m['cmajflt']:,})", 0),
            ("", 0),
            (f"Segmentos de /proc/<pid>/maps ({m['total_regiones']} regiones):", curses.A_BOLD),
        ]
        if m.get("maps_sin_permiso"):
            lineas.append(("  Sin permiso para leer /proc/<pid>/maps de este proceso.", self.color("aviso")))
        total = sum(g["kb"] for g in m["segmentos"].values()) or 1
        for nombre, g in m["segmentos"].items():
            pct = 100 * g["kb"] / total
            lineas.append((f"  {nombre:<7} {tamanio(g['kb']):>11}  {barra(pct, 20)} {pct:5.1f}%  "
                           f"({g['regiones']} regiones)", 0))
        if m.get("regiones_grandes"):
            lineas += [("", 0), ("Regiones más grandes (verbose):", curses.A_BOLD)]
            for r in m["regiones_grandes"]:
                lineas.append((f"  {tamanio(r['kb']):>11}  {r['permisos']}  {r['ruta']}", 0))
        else:
            lineas.append(("  (SIGUSR2 activa el modo verbose: muestra las regiones más grandes)", curses.A_DIM))
        return lineas

    def detalle_fds(self, f, ancho):
        if f.get("sin_permiso"):
            return [("Sin permiso para leer /proc/<pid>/fd de este proceso (ver README: AppArmor).",
                     self.color("aviso"))]
        tipos = ", ".join(f"{t} {n}" for t, n in sorted(f["por_tipo"].items(), key=lambda x: -x[1]))
        lineas = [(f"Total: {f['total']} FDs abiertos   │ {tipos}", curses.A_BOLD)]
        for n, destino, tipo in f["lista"]:
            lineas.append((f"  {n:>4} → {destino}  [{tipo}]", 0))
        faltan = f["total"] - len(f["lista"])
        if faltan > 0:
            lineas.append((f"  ... y {faltan} más (SIGUSR2 = verbose para ver más)", curses.A_DIM))
        return lineas

    def detalle_threads(self, hilos, ancho):
        lineas = [(f"{len(hilos)} threads (LWPs). El principal tiene TID == PID (*)", curses.A_BOLD),
                  (f"  {'TID':>7}  {'NOMBRE':<16} E {'CPU%':>6} {'NÚCLEO':>6} {'CTX VOL':>10} {'CTX INVOL':>10}",
                   curses.A_UNDERLINE)]
        for h in sorted(hilos, key=lambda h: (-h["cpu"], h["tid"])):
            marca = "*" if h["principal"] else " "
            lineas.append((f"{marca} {h['tid']:>7}  {h['nombre'][:16]:<16} {h['estado']} {h['cpu']:>6.1f} "
                           f"{h['cpu_actual']:>6} {h['voluntarios']:>10,} {h['involuntarios']:>10,}", 0))
        return lineas

    def detalle_senales(self, s, ancho):
        from analizadores.senales import MASCARAS
        lineas = []
        for campo, descripcion in MASCARAS.items():
            if campo not in s:
                continue
            nombres = ", ".join(s[campo]["senales"]) or "ninguna"
            texto = f"{campo} {descripcion} [0x{s[campo]['hex']}]: {nombres}"
            for i, trozo in enumerate(textwrap.wrap(texto, ancho - 2)):
                lineas.append(("  " * (i > 0) + trozo, curses.A_BOLD if i == 0 and nombres != "ninguna" else 0))
        lineas += [("", 0), ("Cada máscara es un hex de 64 bits: el bit n representa la señal n+1.", curses.A_DIM)]
        return lineas

    def detalle_scheduling(self, s, ancho):
        return [
            (f"Política {s['politica']}   Prioridad {s['prioridad']}   Nice {s['nice']}   "
             f"RT priority {s['rt_priority']}", 0),
            (f"Afinidad de CPU: {s['afinidad']}   (último núcleo usado: {s['cpu_actual']})", 0),
            (f"Context switches: voluntarios {s['voluntarios']:,}   involuntarios {s['involuntarios']:,}", 0),
            (f"Tiempo de CPU: usuario {s['utime_s']:.2f} s   kernel {s['stime_s']:.2f} s", 0),
            (f"Sesión (SID) {s['sid']}   Grupo de procesos (PGID) {s['pgid']}", 0),
            ("", 0),
            ("Voluntario = el proceso se bloqueó (I/O, sleep). Involuntario = el scheduler lo", curses.A_DIM),
            ("expulsó al vencer su quantum: los CPU-bound acumulan muchos involuntarios.", curses.A_DIM),
        ]

    def detalle_sistema(self, s, agregado, ancho):
        if not s:
            return [("Esperando datos...", curses.A_DIM)]
        lineas = [(f"CPU global ({s['cpus']} CPUs):", curses.A_BOLD)]
        cpu = s.get("cpu")
        if cpu:
            for campo in ("user", "system", "iowait", "idle"):
                lineas.append((f"  {campo:<7} {barra(cpu[campo], 30)} {cpu[campo]:5.1f}%", 0))
        else:
            lineas.append(("  (calculando: hace falta una segunda lectura para el delta)", curses.A_DIM))
        m = s["memoria"]
        swap_usada = m["SwapTotal"] - m["SwapFree"]
        lineas += [
            (f"Load average: {s['load']['1min']:.2f}  {s['load']['5min']:.2f}  {s['load']['15min']:.2f}   "
             f"(ejecutables ahora {s['load']['ejecutables']}/{s['load']['entidades']})", 0),
            (f"Memoria: total {tamanio(m['MemTotal'])}  libre {tamanio(m['MemFree'])}  "
             f"disponible {tamanio(m['MemAvailable'])}  buffers {tamanio(m['Buffers'])}  "
             f"cached {tamanio(m['Cached'])}", 0),
            (f"Swap: {tamanio(swap_usada)} usada de {tamanio(m['SwapTotal'])}", 0),
            (f"Procesos: {s['procesos']} (" + ", ".join(f"{k} {v}" for k, v in sorted(s["por_estado"].items()))
             + f")   Threads totales: {s['threads']}   Zombies: {len(s['zombies'])}", 0),
            (f"Boot: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(s['btime']))}   "
             f"Uptime: {duracion(s['uptime'])}   Context switches: {s['ctxt']:,}   Forks: {s['forks']:,}", 0),
        ]
        for z in s["zombies"][:5]:
            lineas.append((f"  Zombie PID {z['pid']} ({z['comm']}), padre {z['ppid']}", self.color("alerta")))
        if agregado:
            lineas += [("", 0), ("Top 3 CPU:".ljust(40) + "Top 3 memoria:", curses.A_BOLD)]
            for a, b in zip(agregado.get("top_cpu", []), agregado.get("top_mem", [])):
                lineas.append((f"  {a['pid']:>7} {a['comm'][:15]:<15} {a['cpu']:>6.1f}%".ljust(40) +
                               f"  {b['pid']:>7} {b['comm'][:15]:<15} {tamanio(b['rss_kb']):>10}", 0))
            lineas += [("", 0), ("Analizadores (segundos desde su última lectura):", curses.A_BOLD)]
            salud = agregado.get("salud", {})
            lineas.append(("  " + "  ".join(
                f"{NOMBRES[v]} {salud.get(v, {}).get('edad', '?')}" for v in VISTAS), 0))
            for alerta in agregado.get("alertas", []):
                lineas.append((f"  ⚠ {alerta}", self.color("alerta")))
        return lineas

    # ── bucle ────────────────────────────────────────────────────────────────

    def bucle(self, pantalla):
        self.pantalla = pantalla
        curses.curs_set(0)
        pantalla.keypad(True)
        pantalla.timeout(250)
        self.iniciar_colores()
        self.alto_lista = 10

        while not self.detener.is_set():
            self.procesar_comandos()
            resumen = self.leer("resumen")
            self.actualizar_historial(resumen)
            sistema = self.leer("sistema")
            agregado = self.leer("agregado")
            detalle = resumen if self.vista == "resumen" else \
                sistema if self.vista == "sistema" else self.leer(self.vista)
            self.dibujar(resumen, sistema, agregado, detalle)
            try:
                k = pantalla.get_wch()  # espera hasta 250 ms
            except curses.error:
                continue
            # Tras cada tecla o resize repinto la pantalla entera en vez de
            # mandar solo las diferencias: si la terminal quedó desfasada
            # (redimensionado, caracteres raros) no quedan restos.
            self.limpiar = True
            if k == curses.KEY_RESIZE:
                curses.update_lines_cols()
                continue
            self.tecla(k)


def correr(snapshot, intervalos, verbose, latidos, lock_control, detener, comandos, pid_monitor, config):
    preparar_hijo(al_quedar_huerfano=detener.set)
    # multiprocessing redirige el stdin de los hijos a /dev/null: curses
    # necesita la terminal real, así que la vuelvo a abrir.
    fd = os.open("/dev/tty", os.O_RDWR)
    os.dup2(fd, 0)
    os.dup2(fd, 1)
    os.environ.setdefault("ESCDELAY", "25")  # que Esc no tarde 1 s
    locale.setlocale(locale.LC_ALL, "")
    interfaz = Interfaz(snapshot, intervalos, verbose, latidos, lock_control, detener, comandos,
                        pid_monitor, config)
    try:
        curses.wrapper(interfaz.bucle)  # wrapper restaura la terminal aunque haya excepción
    finally:
        detener.set()
