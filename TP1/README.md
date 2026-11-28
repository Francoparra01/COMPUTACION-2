# TP1 — Monitor de Procesos y Threads

**Alumno:** Franco Parra
**Materia:** Computación II — Cohorte 2026
**Institución:** Universidad de Mendoza

---

## 1. Descripción general

Este proyecto implementa un monitor del sistema en tiempo real para Linux,
inspirado en `htop`, pero centrado en mostrar la **anatomía interna** de cada
proceso y de sus threads. Toda la información se obtiene leyendo a mano el
pseudo-filesystem `/proc`: no se usa `psutil`, ni `subprocess` con `ps`/`top`,
ni ninguna librería que abstraiga el acceso al kernel.

El sistema es **multiproceso**:

- Un **recolector** lista los procesos de `/proc`.
- **Siete analizadores**, cada uno en su propio proceso y con su propio
  intervalo, extraen una dimensión de cada proceso: resumen, memoria, FDs,
  threads, señales, scheduling y sistema.
- Un **agregador** deriva el top 3 y las alertas.
- Una **TUI** en `curses` muestra:
  - arriba, la lista de procesos, que se puede filtrar, ordenar y navegar;
  - abajo, un panel de detalle que cambia según la vista activa.

El proceso principal atiende las señales (con el patrón self-pipe) y
**supervisa** a todos los hijos: si un analizador muere, lo vuelve a lanzar.

### Uso rápido

```bash
docker compose run --build --rm monitor
```

| Tecla | Acción |
|---|---|
| `1`–`7` o `r m f t s p g` | Cambiar de vista: Resumen, Memoria, FDs, Threads, Señales, Scheduling, Sistema |
| `↑` `↓` `PgUp` `PgDn` `Inicio` `Fin` | Navegar por la lista de procesos |
| `Enter` | Fijar (pin) el proceso seleccionado: sigue seleccionado aunque cambie el orden. Se marca con `▶` |
| `/` | Filtrar por comando (subcadena, sin distinguir mayúsculas) |
| `u` | Filtrar por usuario (nombre o UID) |
| `c` | Ordenar por CPU% → RSS → PID |
| `+` / `-` | Ajustar el intervalo del analizador de la vista activa (respeta los mínimos) |
| `a` | Vista de árbol padre-hijo, tipo `pstree` *(bonus)* |
| `[` / `]` | Desplazar el panel de detalle cuando no entra |
| `Esc` | Borrar los filtros |
| `h` / `?` | Ayuda |
| `q` / `Ctrl+C` | Salir limpiamente |

---

## 2. Diagrama de arquitectura

```
                ┌───────────────────────────────────────────────────────────┐
                │      SNAPSHOT GLOBAL — Manager.dict (proceso servidor)    │
                │  "procesos"  : {pids: [...]}                  ts          │
                │  "resumen"   : {pid: {...}}   ts  duracion                │
                │  "memoria"   : {pid: {...}}   ts  duracion                │
                │  "fds" "threads" "senales" "scheduling" "sistema"  ...    │
                │  "agregado"  : {top_cpu, top_mem, alertas, salud}         │
                └──▲────────────▲───────────────────────▲───────────────▲───┘
         escribe   │   leen pids│  escribe c/u su clave  │ lee/escribe   │ lee
                   │            │                        │ "agregado"    │
           ┌───────┴────┐  ┌────┴───────────────────┐  ┌─┴─────────┐  ┌──┴──────────┐
           │ Recolector │  │ 7 analizadores         │  │ Agregador │  │ Display     │
           │ lista /proc│  │ (1 proceso cada uno,   │  │ top 3,    │  │ TUI curses  │
           │ cada 1 s   │  │ su propio intervalo)   │  │ alertas   │  │             │
           └───────┬────┘  └──▲──────────┬──────────┘  └───────────┘  └──┬───▲──────┘
                   │          │ intervalo│ latido                         │   │
                   │   Value('d') x7 ────┼────────────── + / - ───────────┘   │
                   │   (sin lock)        ▼                                    │
                   │              Array('d') latidos ─── salud ──► Agregador  │
                   │                                                          │
           ┌───────┴──────────────────────────────────────────────────────────┴───┐
           │ PROCESO PRINCIPAL (main.py)                       Queue de avisos ───┘
           │  · manejador de señales: SIGINT/TERM/HUP/USR1/USR2/WINCH            │
           │    handler vacío → set_wakeup_fd → self-pipe → select() en el loop  │
           │  · supervisor: si un hijo muere, lo relanza (máx. 5 por minuto)     │
           │  · dump_<timestamp>.json (SIGUSR1), recarga config.json (SIGHUP)    │
           └─────────────────────────────────────────────────────────────────────┘
```

**Procesos en ejecución:** principal + Manager + recolector + 7 analizadores +
agregador + display = **12 procesos**. Todos los hijos se crean con `fork`.

### Flujo de un dato

1. Cada 1 s, el recolector hace `os.listdir("/proc")` y publica la lista de
   PIDs en `snapshot["procesos"]`.
2. El analizador de memoria, por ejemplo, se despierta cada 3 s. Toma esa
   lista, lee `status`, `stat` y `maps` de cada PID, y reemplaza **de una vez**
   `snapshot["memoria"]` con el resultado completo, junto con `ts` y
   `duracion`. Después escribe `time.time()` en su lugar del Array de latidos.
3. El display, 4 veces por segundo, lee `snapshot["resumen"]` (para la lista)
   y la clave de la vista activa, y dibuja.

---

## 3. Decisiones de diseño

### ¿Por qué cada mecanismo de IPC?

| Dato | Mecanismo | Por qué |
|---|---|---|
| Snapshot (resultados de los analizadores) | `Manager.dict` | Estructuras anidadas de tamaño variable (dicts de cientos de PIDs). Varios procesos leen y escriben, y **tolera que un cliente muera con `kill -9`**: el servidor solo cierra esa conexión |
| Intervalo de cada vista | `Value('d')` x7 | Un número fijo que el analizador lee cada 0,2 s. Es memoria compartida directa (`mmap`), sin pasar por otro proceso |
| Modo verbose | `Value('b')` | Un flag de un byte que leen todos los analizadores |
| Latidos (salud) | `Array('d', 9)` | Un double por proceso. Cada lugar tiene **un solo escritor**: su dueño |
| Principal → display (avisos de señales, config recargada) | `Queue` | Mensajes con orden FIFO y un único consumidor. No es estado, son eventos |
| Señales → loop del principal | `os.pipe` + `signal.set_wakeup_fd` | Patrón self-pipe (ver más abajo) |

**¿Por qué no `Queue` o `Pipe` de los analizadores a un agregador?** Fue lo
primero que pensé, porque así el agregador sería el único escritor del
snapshot. Pero la documentación de `multiprocessing` advierte que si un
proceso se mata con `terminate()` o `kill` mientras usa una `Queue`, la cola
puede quedar corrupta. Un `Pipe` cortado a mitad de un mensaje desincroniza al
lector. Como la consigna pregunta justamente qué pasa si se mata un
analizador, preferí que cada analizador escriba **su propia clave** en el
`Manager.dict`:

- sigue habiendo un único escritor por dato;
- un analizador muerto no rompe nada;
- el supervisor lo relanza y su clave se vuelve a llenar en el próximo ciclo.

### ¿Por qué `Manager` para algunas cosas y `Value`/`Array` para otras?

`Value` y `Array` son memoria compartida real: un `mmap` anónimo en
`/dev/shm`, que se ve en la vista FDs del propio monitor. Son rapidísimos,
pero **solo guardan tipos de C de tamaño fijo** (un `double`, un array de
`double`). No sirven para "un dict de 400 procesos, cada uno con 12 campos y
una lista de threads".

`Manager.dict` guarda cualquier objeto serializable con pickle, pero cada
acceso es **IPC al proceso servidor**: se serializa, viaja por un socket y se
deserializa. Leer `snapshot["threads"]` copia el dict entero.

Por eso la regla que seguí:

- **Datos chicos, fijos y que se leen muy seguido:** `Value`/`Array`
  (intervalos, verbose, latidos).
- **Datos grandes y de estructura variable:** `Manager`. Se escriben una vez
  por intervalo y se leen como mucho 4 veces por segundo.

### ¿Cómo manejé las race conditions?

| Race condition | Dónde | Cómo la prevengo |
|---|---|---|
| **Dos procesos escribiendo el mismo dato** | snapshot | Cada clave tiene **un solo escritor**: cada analizador la suya, el recolector `"procesos"` y el agregador `"agregado"` |
| **Leer un resultado a medio armar** | snapshot | El analizador arma el dict completo en su memoria y lo asigna con **una sola** operación `snapshot[clave] = {...}`. El lector ve el dato viejo entero o el nuevo entero, nunca una mezcla |
| **Leer-modificar-escribir concurrente** | intervalos | El display hace `valor += 0,5` con `+` y el principal escribe los mismos `Value` al recibir SIGHUP. Sin exclusión mutua, uno pisa al otro. Los dos usan un `Lock` (`lock_control`) |
| **El proceso muere entre listarlo y leerlo** (TOCTOU) | todos los analizadores | Cada lectura atrapa `FileNotFoundError`, `ProcessLookupError` y `PermissionError`, y ese PID se saltea |
| **Reutilización de PID** | CPU% | El delta de jiffies se guarda con la clave `(pid, starttime)`. Si un PID se recicla, no se mezclan los jiffies de dos procesos distintos |
| **Señal durante la creación de hijos** | arranque | `pthread_sigmask(SIG_BLOCK)` antes de los `fork()`. Los hijos nacen con las señales bloqueadas, las ignoran y recién ahí las desbloquean |
| **Ctrl+C llega a todo el grupo de procesos** | todos | La terminal manda SIGINT a **todo** el grupo, no solo al principal. Los hijos (incluido el servidor del Manager, con `initializer`) ignoran SIGINT, SIGTERM, SIGHUP, SIGUSR1 y SIGUSR2. Solo el principal decide cuándo apagar |
| **`kill -9` a un hijo que tenía un lock tomado** | Event / Value | Lo encontré al testear (ver la próxima sección) |

#### El bug del `kill -9`

En la primera versión usaba `multiprocessing.Event` para avisar el apagado y
`Value` con su lock por defecto. El test de integración mataba al analizador
de memoria con SIGKILL y después mandaba SIGTERM al monitor, que **se quedaba
colgado para siempre**. La causa:

- El analizador estaba dormido en `Event.wait()`.
- Con `kill -9` murió sin avisar al semáforo de "ya me desperté".
- El siguiente `Event.set()` esperaba la confirmación de un proceso muerto.

Lo mismo puede pasar con el lock de un `Value` si el proceso muere justo
leyéndolo.

La solución (`compartido.py`):

- Los datos que se leen seguido son `RawValue`/`RawArray` **sin lock**. Leer o
  escribir un byte o un double alineado es atómico en x86-64 y ARM64.
- El apagado usa una `Bandera`: un byte compartido que los hijos consultan
  cada 0,1 s.
- El `Lock` de los intervalos lo usan **solo** el principal y el display,
  nunca los analizadores. Así, matar un analizador no puede dejarlo tomado.

### Manejo de señales: async-signal-safe con self-pipe

```
señal → handler de C de Python → write(1 byte) al pipe → select() del loop principal
                                  (async-signal-safe)     → atender(señal) "en frío"
```

El handler de Python **no hace nada** (`_handler_vacio`). Con
`signal.set_wakeup_fd(w)`, el handler a nivel C escribe el número de la señal
en un pipe no bloqueante. `write()` está en la lista de funciones
async-signal-safe. El loop principal hace `select([pipe], [], [], 0.5)` y,
cuando llega un byte, procesa la señal fuera de cualquier handler: ahí sí
puede abrir `config.json`, escribir el dump, tomar locks y loggear.

| Señal | Acción |
|---|---|
| `SIGINT` / `SIGTERM` | Apagado limpio. Levanta la bandera `detener` y cada hijo sale de su loop: el display restaura la terminal y los analizadores terminan su ciclo. Después hace `join` con timeout (y `terminate` solo si alguno no terminó), cierra la Queue, apaga el Manager, borra el pidfile y hace flush del log `logs/monitor.log` |
| `SIGHUP` | Recarga `config.json`: intervalos (acotados a los mínimos), filtros por defecto y orden. Si el JSON está mal, avisa y no se cae |
| `SIGUSR1` | Vuelca el snapshot completo a `dumps/dump_<timestamp>.json`. La escritura es atómica: primero un `.tmp` y después `os.replace` |
| `SIGUSR2` | Activa o desactiva el modo verbose: más FDs (hasta 500 por proceso), las 15 regiones de memoria más grandes y la columna PPID en la lista |
| `SIGWINCH` | Repintar. curses la recibe como `KEY_RESIZE` y se adapta al nuevo tamaño |

Cada señal recibida se muestra en la barra de estado de la TUI *(bonus)*, por
ejemplo: `» SIGUSR2 recibida → modo verbose ON`.

### ¿Qué pasa si matan a un analizador? ¿Y al principal?

- **`kill -9` a un analizador:**
  - El supervisor detecta en menos de 0,5 s que `is_alive()` es falso.
  - Lo relanza y lo registra en el log:
    `memoria (PID 24917) murió con código -9; relanzado como PID 24942`.
  - Muestra el aviso en la TUI.
  - Mientras tanto, el display sigue mostrando el último dato de esa clave, y
    el agregador marca al analizador como "atrasado" si pasan 3 intervalos
    sin latido.
  - Si un mismo proceso muere 5 veces en un minuto, no se relanza más, para no
    entrar en un bucle.
- **`kill -9` al Manager:** sin snapshot no hay monitor, así que el
  supervisor lo detecta y apaga todo ordenadamente.
- **`kill -9` al principal:** los hijos ignoran SIGTERM, así que quedarían
  huérfanos para siempre (me pasó al testear). Cada hijo tiene un thread que
  mira cada 1 s si `os.getppid()` cambió. Si cambió, termina. El display, en
  vez de cortar de golpe, sale por el camino normal para que curses restaure
  la terminal.

### ¿Por qué esos intervalos por defecto?

| Vista | Default | Mínimo | Razón |
|---|---|---|---|
| Resumen | 2 s | 0,5 s | El CPU% cambia rápido y es lo primero que se mira. Con `CLK_TCK = 100`, un intervalo de 0,5 s ya da una resolución de 2% |
| Memoria | 3 s | 1 s | RSS y page faults cambian más lento. Además, leer `maps` es lo más caro (cientos de líneas por proceso) |
| FDs | 5 s | 2 s | Un `readlink` por FD: un navegador tiene miles. Los FDs abiertos cambian poco |
| Threads | 2 s | 0,5 s | El CPU% por thread se calcula igual que por proceso |
| Señales | 10 s | 5 s | Las máscaras casi nunca cambian: un proceso instala sus handlers al arrancar |
| Scheduling | 10 s | 5 s | Nice, política y afinidad casi nunca cambian |
| Sistema | 2 s | 1 s | El CPU global y el load average son el "pulso" de la máquina |

Medí cuánto tarda cada analizador en leer `/proc` (lo muestra la TUI como
"lectura Xms"):

| Analizador | Intervalo | 385 procesos (1350 threads) | 2376 procesos (~2000 `sleep` extra) |
|---|---|---|---|
| resumen | 2 s | 36 ms | 239 ms |
| memoria | 3 s | 218 ms | 574 ms |
| fds | 5 s | 36 ms | 101 ms |
| threads | 2 s | 142 ms | 390 ms |
| señales | 10 s | 43 ms | 167 ms |
| scheduling | 10 s | 28 ms | 174 ms |
| sistema | 2 s | 12 ms | 72 ms |

Crece más o menos lineal con la cantidad de procesos y queda siempre **muy por
debajo de su intervalo**. El más caro es memoria, porque lee el `maps` completo
de cada proceso: un navegador tiene miles de regiones.

### Decisiones sobre la TUI

- **curses y no rich.** curses es de la stdlib y da control total del
  teclado: `get_wch` con timeout, flechas, `Esc`, redimensionado
  (`KEY_RESIZE`) y caracteres en UTF-8 al escribir los filtros. rich es
  excelente para dibujar, pero para entrada de teclado interactiva habría que
  sumar `prompt_toolkit` o un thread.
- **El display es un proceso aparte.** `multiprocessing` redirige el stdin de
  los hijos a `/dev/null`, así que el display reabre `/dev/tty` y lo pone como
  fd 0 y 1 antes de iniciar curses.
- **Layout:** barra de título, línea global (CPU, load, memoria, procesos,
  zombies, uptime), lista de procesos (~45% del alto), pestañas de las 7 vistas
  con la antigüedad del dato ("datos de hace 1,2 s · lectura 54 ms"), panel de
  detalle, barra de estado (avisos y alertas) y pie con las teclas.
- **Pin.** Sin pin, la selección es una *fila*: si el orden cambia, cambia el
  proceso seleccionado. Con pin, la selección es un *PID*: el cursor lo sigue
  aunque cambie de fila. Si el proceso fijado muere, se avisa y se quita el pin.
- **Repintado completo tras cada tecla** (`clear()` en lugar de `erase()`).
  Así no quedan restos si la terminal se desfasa, por ejemplo al
  redimensionar.

---

## 4. Conceptos del curso aplicados

**Clase 3 — Procesos: anatomía y `/proc`.**
- Todo el monitor se basa en leer `/proc/<pid>/{stat,status,cmdline,maps,fd,task}`.
- La vista Memoria contrasta **VmSize** (memoria virtual reservada) con
  **VmRSS** (memoria física residente). Un proceso puede tener 800 MiB de
  VmSize y 23 MiB de RSS, y esa diferencia es la memoria virtual.
- Los segmentos de `maps` se agrupan por permisos (`procfs.categoria_segmento`):
  - `r-x` = **text** (código);
  - `rw-p` = **data** (incluye `.bss` y los `mmap` anónimos);
  - `[heap]` y `[stack]` por nombre;
  - `s` = **shared**.
- El campo 2 de `stat` (comm) puede tener espacios y paréntesis, por ejemplo
  `(Web Content)`. Por eso `parsear_stat` busca el **último** `)` en vez de
  hacer `split()`. El TP original tenía ese bug.

**Clase 4 — fork, exec, wait, zombies.**
- Un **zombie** es un proceso terminado cuyo padre todavía no llamó a
  `wait()`: queda con estado `Z` en el campo 3 de `stat` y con `cmdline`
  vacío.
- La vista Sistema los cuenta y el agregador genera la alerta
  `Zombie: PID 11, padre 9 no hizo wait()`.
- El monitor no deja zombies propios: el supervisor llama a `is_alive()` (que
  hace `waitpid` por dentro) y al apagar hace `join()` de cada hijo.
- Todos los hijos se crean con `fork` y **heredan** los handlers, la máscara
  de señales y hasta el `wakeup_fd` del padre. Por eso `preparar_hijo()` lo
  primero que hace es resetear todo eso.

**Clase 5 — Pipes y file descriptors.**
- El self-pipe de las señales es un `os.pipe()`.
- En la vista FDs del propio monitor se ven **26 pipes**: los sockets con el
  Manager, los sentinels de cada `Process` y la Queue.
- El tipo de cada FD se infiere del destino del symlink en `/proc/<pid>/fd/N`
  (`procfs.tipo_fd`): `socket:[inodo]`, `pipe:[inodo]`, `anon_inode:[eventfd]`,
  `/dev/pts/N` (tty), `/dev/shm/...` (memoria compartida), etc.

**Clase 6 — Señales.**
- **Máscaras:** `SigBlk`, `SigIgn`, `SigCgt`, `SigPnd` y `ShdPnd` son hex de
  64 bits donde el bit *n* es la señal *n+1*. `decodificar_mascara` recorre
  los 64 bits y convierte con `signal.Signals(n)`. Las de tiempo real se
  muestran como `SIGRTMIN+k`, y la 32 y la 33 (reservadas por glibc) como
  `SIG32` y `SIG33`.
- El monitor se ve a sí mismo en la vista Señales: los hijos tienen SIGINT,
  SIGTERM, SIGHUP, SIGUSR1 y SIGUSR2 en `SigIgn`.
- **Async-signal-safe:** self-pipe con `set_wakeup_fd`.
- **Bloqueo durante el `fork`:** `pthread_sigmask`, que es el uso de la
  máscara del propio proceso.

**Clase 7 — mmap y memoria compartida.**
- `Value` y `Array` viven en un `mmap` de un archivo de `/dev/shm`. En la vista
  FDs del monitor aparece `/dev/shm/pym-1-... (deleted)  [memoria_compartida]`.
- Está "borrado" a propósito: se hace `unlink` apenas se mapea, así el archivo
  desaparece cuando muere el último proceso que lo usa.
- En la vista Memoria, esas regiones aparecen como **shared** (`rw-s`).

**Clase 8 — Multiprocessing: `Process`, `Queue`.**
- Cada analizador es un `Process` con su propio intervalo.
- La `Queue` principal → display lleva los avisos.
- Al apagar, `cancel_join_thread()`: como el display ya terminó, no espero al
  hilo alimentador de la Queue. Si el pipe estuviera lleno, `join_thread()` no
  volvería nunca.

**Clase 9 — `Manager`, `Value`, `Array`.**
- El snapshot es un `Manager.dict` y su servidor arranca con
  `initializer=preparar_hijo` para que un Ctrl+C no lo mate antes de tiempo.
- Los intervalos son `Value` y los latidos un `Array` (ver la sección 3).

**Clase 10 — Threading y LWPs.**
- Cada thread es una carpeta en `/proc/<pid>/task/<tid>/`, con su propio
  `stat`, `status` y `comm`. El thread principal tiene **TID == PID** y se
  marca con `*`.
- El CPU% por thread usa el mismo delta de jiffies que el de proceso.
- El nombre del thread sale de `comm`: en Python, `threading.Thread(name=...)`
  no lo cambia a nivel kernel, así que todos se ven como `python`. En Chrome
  se ven `ThreadPoolForeg`, `Chrome_ChildIOT`, etc.
- Los analizadores tienen 2 threads: el principal y el vigía del padre.

**Clase 11 — Sincronización.**
- El `Lock` de los intervalos, la regla de un escritor por clave y la elección
  de primitivas que sobreviven a un `kill -9` (sección 3).

**Scheduling.**
- **Context switch voluntario:** el proceso se bloquea por I/O o por `sleep`.
- **Context switch involuntario:** el scheduler lo expulsa al vencer su
  quantum.
- Un proceso CPU-bound como `while True: pass` casi no tiene voluntarios y
  acumula involuntarios (en la captura: 1 contra 958).
- La política sale del campo 41 de `stat`: 0 = OTHER, 1 = FIFO, 2 = RR,
  3 = BATCH, 5 = IDLE.

---

## 5. Limitaciones conocidas

- **`docker compose up` no le pasa el teclado al contenedor.** Lo probé: Compose
  v2 adjunta la salida con prefijo (`monitor-1 | ...`) pero no el stdin, así
  que la TUI se dibuja pero no responde. Por eso el comando recomendado es
  `docker compose run`, o `up -d` + `docker attach` (sección 6).
- **El contenedor corre sin el perfil AppArmor de Docker.** Con `pid: host` el
  monitor ve todos los procesos de la máquina, pero el perfil por defecto
  (`docker-default`, presente en Ubuntu/Mint) **prohíbe leer `fd/` y `maps`
  de procesos de fuera del contenedor**, aunque tenga `SYS_PTRACE`. Con ese
  perfil, la mayoría de los procesos daban "Sin permiso" en las vistas FDs y
  Memoria. Por eso el compose usa `security_opt: [apparmor:unconfined]`. El
  costo es que el contenedor tiene menos aislamiento: es una herramienta de
  inspección que corre como root y con `SYS_PTRACE`, así que no hay que
  usarla en una máquina compartida. Si se quita esa línea el monitor sigue
  funcionando, y para los procesos que no puede leer muestra "Sin permiso para
  leer…" en vez de un 0 engañoso.
- **La primera lectura de CPU% es 0.** Hace falta un delta. Lo mismo pasa tras
  relanzar un analizador, porque su historial de jiffies se pierde.
- **Costo de leer el snapshot.** Cada `snapshot.get(clave)` copia esa clave
  entera por IPC. Con miles de procesos, el display copia cientos de KB 4
  veces por segundo. Funciona (medido con 2376 procesos), pero no escala a
  decenas de miles.
- **Todos los procesos del monitor se ven como `python src/main.py`.** No hay
  `setproctitle` en la stdlib. Se distinguen por PID: el log
  `logs/monitor.log` lista qué PID es cada componente.
- **Usuarios.** Los nombres salen del `/etc/passwd` del host (montado). No se
  ven usuarios de LDAP/NIS.
- **El modo verbose** solo cambia FDs, Memoria y la lista. Las otras vistas ya
  muestran todo.
- **Terminal mínima de 70x16.** Con menos, se muestra un aviso.

---

## 6. Cómo correr y testear

### Levantar el monitor

Opción recomendada, interactiva y en un solo comando:

```bash
docker compose run --build --rm monitor
```

Con `docker compose up`, la TUI no recibe el teclado (ver limitaciones). En
ese caso, levantarlo en segundo plano y adjuntarse:

```bash
docker compose up --build -d
docker attach tp1-monitor        # Ctrl+P Ctrl+Q para soltarlo sin cerrarlo
```

El compose usa:

- `pid: host`, para ver los procesos de la máquina y no solo los del
  contenedor;
- `SYS_PTRACE` y `apparmor:unconfined`, para leer `fd/` y `maps` de procesos
  de otros usuarios y de fuera del contenedor (ver limitaciones);
- `/etc/passwd` del host, para los nombres de usuario, y `/etc/localtime`, para
  que los logs y dumps tengan la hora local;
- volúmenes para `config.json`, `dumps/` y `logs/`.

### Probar las señales (desde otra terminal)

El PID del monitor aparece en la barra de título y en `/tmp/monitor.pid`:

```bash
C=$(docker ps -q --filter name=tp1-monitor | head -1)
docker exec $C sh -c 'kill -USR1 $(cat /tmp/monitor.pid)'   # dump → dumps/dump_<timestamp>.json
docker exec $C sh -c 'kill -USR2 $(cat /tmp/monitor.pid)'   # verbose ON/OFF
docker exec $C sh -c 'kill -HUP  $(cat /tmp/monitor.pid)'   # editar config.json antes
docker exec $C sh -c 'kill -TERM $(cat /tmp/monitor.pid)'   # apagado limpio
```

Para ver la supervisión, matar un analizador (su PID está en `logs/monitor.log`):

```bash
docker exec $C kill -9 <pid del analizador>
```

### Modo daemon (bonus)

Sin terminal, o con `MODO=daemon`, corre sin TUI y loggea un resumen cada
10 s en `logs/monitor.log`:

```bash
docker compose run --rm -e MODO=daemon monitor
```

### Tests

```bash
docker compose run --rm monitor python -m pytest -q tests
```

Son **47 tests**:

- **Parseo de `/proc`** con archivos de muestra en `tests/muestras/proc/`.
  Incluyen casos difíciles: un comm con espacios y paréntesis, un zombie, un
  proceso FIFO de tiempo real, FDs de todos los tipos y máscaras con señales
  de tiempo real.
- **Los 7 analizadores** contra esas muestras.
- **La lógica de la TUI:** filtros, orden, árbol, límites de intervalo y
  formatos.
- **`config.json`.**
- **El agregador.**
- **El self-pipe.**
- **Integración**, con el monitor real en modo daemon:
  - SIGUSR1, SIGUSR2 y SIGHUP;
  - `kill -9` a un analizador y verificación de que se relanza;
  - SIGTERM con salida 0 sin usar `terminate()`;
  - Ctrl+C a todo el grupo de procesos;
  - `kill -9` al principal sin que queden huérfanos.

---

## 7. Capturas

Tomadas en un contenedor **sin** `pid: host`, con procesos de demostración: un
`while True: pass`, un proceso con 3 threads, un zombie y un `sleep`. Así la
captura no muestra procesos personales. El monitor aparece como PID 1 porque
es el proceso principal del contenedor.

**Vista 1 — Resumen** (con histórico de CPU y RSS, y la alerta de zombie):

```
 Monitor TP1 │ PID 1 │ Vista: Resumen ⟳2.0s │ Orden: CPU
 CPU 13.5%  │ Load 0.91 0.88 0.93 │ Mem 4.9 GiB/15.5 GiB │ Procs 17 (3 R, 1 Z) │ Threads 42 │ Up 2h 53m
    PID USUARIO    E   CPU%        RSS  THR  COMANDO                                              17/17 procesos
      7 root       R  100.0    8.3 MiB    1  python -c while True: pass
      8 root       S    5.0   11.5 MiB    4  python -c import threading,time
     15 root       S    0.5   18.2 MiB   13  python src/main.py
      1 root       S    0.0   23.6 MiB    1  python src/main.py
      9 root       S    0.0    8.6 MiB    1  python -c import os,time
     10 root       S    0.0    1.9 MiB    1  sleep 99999
     11 root       Z    0.0      0 KiB    1  [python]
 1 Resumen   2 Memoria   3 FDs   4 Threads   5 Señales   6 Scheduling   7 Sistema   datos de hace 0.8s · lectura 3ms
 PID 7   PPID 1 (python)   Usuario root (uid 0, gid 0)
 Estado R — Running (ejecutando o en cola)
 CPU 100.0% (de un núcleo)   RSS 8.3 MiB   Threads 1

 Comando: python -c while True: pass

 Histórico (últimas 4 lecturas):
   CPU% ▁▇▇█  máx 100.0%
   RSS  ████  máx 8.3 MiB
 ⚠ Zombie: PID 11 (python), padre 9 no hizo wait()  (+1 más en la vista 7)
```

**Vista de árbol** (tecla `a`): el zombie cuelga de su padre, que nunca hizo `wait()`:

```
    PID USUARIO    E   CPU%        RSS  THR  COMANDO
      1 root       S    0.0   23.6 MiB    1  python src/main.py
      7 root       R  100.0    8.3 MiB    1  ├─ python -c while True: pass
      8 root       S    4.5   11.2 MiB    4  ├─ python -c import threading,time
      9 root       S    0.0    8.5 MiB    1  ├─ python -c import os,time
     11 root       Z    0.0      0 KiB    1  │  └─ [python]
     10 root       S    0.0    1.9 MiB    1  ├─ sleep 99999
     15 root       S    0.0   18.5 MiB   13  ├─ python src/main.py
```

**Vista 2 — Memoria:**

```
 PID 7 · python · root
 VmSize    12.3 MiB   VmRSS     8.3 MiB   VmHWM (pico RSS)     8.3 MiB   VmSwap 0 KiB
 VmData     4.9 MiB   VmStk     132 KiB   VmExe       4 KiB   VmLib 3.9 MiB
 Page faults: minor 1,046  major 0   (hijos esperados: minor 0  major 0)

 Segmentos de /proc/<pid>/maps (39 regiones):
   text        3.9 MiB  ██████░░░░░░░░░░░░░░  31.6%  (7 regiones)
   data        4.0 MiB  ██████░░░░░░░░░░░░░░  32.0%  (11 regiones)
   heap        940 KiB  █░░░░░░░░░░░░░░░░░░░   7.4%  (1 regiones)
   stack       132 KiB  ░░░░░░░░░░░░░░░░░░░░   1.0%  (1 regiones)
   shared       28 KiB  ░░░░░░░░░░░░░░░░░░░░   0.2%  (1 regiones)
   otros       3.4 MiB  ██████░░░░░░░░░░░░░░  27.7%  (18 regiones)
```

**Vista 3 — FDs** del propio monitor (se ven el log, la memoria compartida de `Value`/`Array` y los pipes):

```
 PID 1 · python · root
 Total: 32 FDs abiertos   │ pipe 26, tty 3, memoria_compartida 2, archivo 1
      0 → /dev/pts/0  [tty]
      1 → /dev/pts/0  [tty]
      2 → /dev/pts/0  [tty]
      3 → /app/logs/monitor.log  [archivo]
      4 → /dev/shm/pym-1-8nuhd6ba (deleted)  [memoria_compartida]
      5 → /dev/shm/pym-1-8nuhd6ba (deleted)  [memoria_compartida]
      6 → pipe:[274809]  [pipe]
      ...
```

**Vista 5 — Señales y vista 6 — Scheduling** del proceso CPU-bound:

```
 SigPnd pendientes (thread) [0x0000000000000000]: ninguna
 ShdPnd pendientes (grupo) [0x0000000000000000]: ninguna
 SigBlk bloqueadas [0x0000000000000000]: ninguna
 SigIgn ignoradas [0x0000000001001006]: SIGINT, SIGQUIT, SIGPIPE, SIGXFSZ
 SigCgt con handler propio [0x0000000000000000]: ninguna

 Política OTHER   Prioridad 20   Nice 0   RT priority 0
 Afinidad de CPU: 0-11   (último núcleo usado: 11)
 Context switches: voluntarios 1   involuntarios 958
 Tiempo de CPU: usuario 30.21 s   kernel 0.00 s
 Sesión (SID) 1   Grupo de procesos (PGID) 1
```

**Vista 7 — Sistema global:**

```
 CPU global (12 CPUs):
   user    ███░░░░░░░░░░░░░░░░░░░░░░░░░░░   9.6%
   system  ░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░   0.3%
   iowait  ░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░   0.0%
   idle    ███████████████████████████░░░  90.0%
 Load average: 1.08  0.93  0.95   (ejecutables ahora 3/1328)
 Memoria: total 15.5 GiB  libre 6.5 GiB  disponible 10.7 GiB  buffers 240.8 MiB  cached 4.6 GiB
 Swap: 0 KiB usada de 2.0 GiB
 Procesos: 17 (R 3, S 13, Z 1)   Threads totales: 42   Zombies: 1
 Boot: 2026-11-28 20:05:39   Uptime: 2h 54m   Context switches: 37,615,541   Forks: 28,362
   Zombie PID 11 (python), padre 9

 Top 3 CPU:                              Top 3 memoria:
         7 python            99.5%               1 python            23.6 MiB
         8 python             4.0%              52 python            18.8 MiB
        32 python             1.0%              15 python            18.4 MiB

 Analizadores (segundos desde su última lectura):
   Resumen 1.6  Memoria 2.6  FDs 1.6  Threads 1.6  Señales 1.6  Scheduling 1.6  Sistema 1.6
```

---

## 8. Preguntas de la corrección

**"Mostrame dónde podría ocurrir una race condition y cómo la prevenís."**
- La más clara está en `display.py`, en el manejo de `+` y `-`: es un
  leer-modificar-escribir sobre un `Value` que el principal también escribe
  al recibir SIGHUP. Lo prevengo con `with self.lock_control:`.
- Otra es el TOCTOU de `/proc`: el proceso puede morir entre el `listdir` y el
  `open`. Lo resuelvo atrapando las excepciones.
- La tabla de la sección 3 tiene el resto.

**"¿Por qué el snapshot es un `Manager.dict` y no un `dict` normal?"**
Porque después del `fork` cada proceso tiene **su propia copia** de la
memoria (copy-on-write). Si el analizador escribiera en un `dict` normal,
cambiaría solo su copia y el display nunca vería nada. El `Manager.dict` vive
en un único proceso servidor y los demás le hablan por proxies.

**"Si abro 100 terminales, ¿el monitor escala?"**
Sí, y lo medí: de 385 a 2376 procesos, el analizador más caro (memoria) pasó
de 218 ms a 574 ms, con un intervalo de 3 s. Cien terminales son unos 200
procesos más, muy lejos de eso. Lo que no escala indefinidamente es copiar el
snapshot entero por IPC (ver limitaciones).

**"¿Cómo decodificás `SigBlk` para mostrar `SIGINT`?"**
`int(hexa, 16)`, y para cada bit encendido *n* (0 a 63), la señal es *n+1*:
`signal.Signals(n + 1).name`. Por ejemplo, `0x4002` tiene encendidos los bits
1 y 14, que son SIGINT (2) y SIGTERM (15). Está en `procfs.decodificar_mascara`
y tiene tests con varios casos.

**"¿Qué es un context switch involuntario y por qué los CPU-bound tienen muchos?"**
Es cuando el scheduler le saca la CPU a un proceso que todavía quería
seguir, porque se le terminó el quantum o porque llegó uno de mayor
prioridad. Un CPU-bound nunca se bloquea por su cuenta (no hace I/O ni
`sleep`), así que todas sus salidas de la CPU son involuntarias. En la
captura, `while True: pass` tiene 1 voluntario contra 958 involuntarios.

**"Si mato un analizador con `kill`, ¿qué pasa?"**
- Con `kill` (SIGTERM) **no pasa nada**: los hijos ignoran SIGTERM porque el
  único que decide el apagado es el principal.
- Con `kill -9`, el supervisor lo relanza en menos de 0,5 s y avisa en la TUI.
  El display sigue mostrando el último dato de esa vista mientras tanto. Más
  detalle en la sección 3.

**"Diferencia entre PID y TID en `/proc`."**
Para el kernel, un thread es una tarea (LWP) con su propio TID. El "PID" que
se ve en `/proc/<pid>` es en realidad el **TGID**, el ID del grupo de threads,
que coincide con el TID del thread principal. Cada thread aparece en
`/proc/<pid>/task/<tid>/`. En la vista Threads el principal se marca con `*`
porque `TID == PID`, y los demás tienen TIDs propios. La lista de procesos
solo muestra TGIDs, porque `os.listdir("/proc")` no lista los TIDs, aunque
`/proc/<tid>` también existe si se accede directo.

---

## 9. Extensiones implementadas (bonus)

| # | Extensión | Dónde |
|---|---|---|
| 1 | **Histórico:** sparklines de CPU% y RSS de las últimas 60 lecturas del proceso seleccionado | `display.py`, vista Resumen |
| 2 | **Detección de anomalías:** zombies, CPU ≥ 90%, RSS ≥ 10% de la RAM y analizadores atrasados | `agregador.py`, barra de estado y vista 7 |
| 3 | **Modo daemon:** sin TUI, loggea un resumen cada 10 s | `MODO=daemon` |
| 5 | **Vista de jerarquía** tipo `pstree` | tecla `a` |
| 6 | **Tests:** 47, con archivos de muestra de `/proc` e integración con señales reales | `tests/` |
| 7 | **Señales recibidas en pantalla** | barra de estado |
| — | **Supervisor** que relanza analizadores muertos | `main.py` |
