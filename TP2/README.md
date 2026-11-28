# TP2 — Plataforma de Tareas Distribuidas

**Alumno:** Franco Parra
**Materia:** Computación II — Cohorte 2026
**Institución:** Universidad de Mendoza

---

## 1. Descripción y uso

Un servicio HTTP al que se le encargan trabajos. Los encola, los ejecuta de
forma concurrente con un pool de workers asíncronos y deja consultar su estado
y su resultado en cualquier momento. Todo corre en **un solo hilo** con
`asyncio`: las tareas CPU-bound se mandan a un executor para no congelar el
event loop.

### Levantar el sistema

```bash
docker compose up --build
```

- La API queda en `http://localhost:8000`.
- La documentación interactiva (Swagger) queda en `http://localhost:8000/docs`.
- Los volcados de estado se guardan en `./data/`.

La configuración se cambia con variables de entorno, sin tocar el código:

```bash
WORKERS=16 HILOS_CPU=8 docker compose up --build
```

| Variable | Defecto | Qué controla |
|---|---|---|
| `WORKERS` | 4 | Tamaño del pool de workers (corrutinas) |
| `HILOS_CPU` | 4 | Hilos del `ThreadPoolExecutor` para `hashear` |
| `PROCESOS_CPU` | núcleos | Procesos del `ProcessPoolExecutor` para `hashear` |
| `MAX_COLA` | 10000 | Tope de tareas encoladas. Con la cola llena, el POST responde 503 |
| `TIMEOUT_DEFECTO` | 60 | Timeout de una tarea si no se indica otro (s) |
| `LIMITE_APAGADO` | 10 | Cuánto se espera a las tareas en curso al apagar (s) |
| `BACKOFF_BASE` | 1 | Base del backoff exponencial de los reintentos (s) |
| `MAX_CONEXIONES` | 100 | Conexiones HTTP salientes simultáneas, entre todas las descargas |
| `RATE_CAPACIDAD` / `RATE_RECARGA` | 200 / 50 | Rate limit por IP (token bucket). `0` lo desactiva |

### Endpoints

| Método | Ruta | Qué hace |
|---|---|---|
| `POST` | `/tareas` | Encola una tarea y responde **202** al instante con `id` y `estado` |
| `GET` | `/tareas?estado=&tipo=` | Lista tareas, con filtros opcionales |
| `GET` | `/tareas/{id}` | Estado, resultado, error, intentos y tiempos de una tarea |
| `DELETE` | `/tareas/{id}` | Cancela una tarea **encolada, en ejecución o esperando un reintento** |
| `GET` | `/estadisticas` | Totales por estado, tiempos promedio, workers ocupados, cola |
| `WS` | `/eventos` | *(bonus)* Cambios de estado en tiempo real |
| `GET` | `/metrics` | *(bonus)* Métricas en formato Prometheus |
| `GET` | `/salud` | Healthcheck que usa Docker |

Estados: `pendiente` → `ejecutando` → `completada` | `fallida` | `cancelada`.
Una tarea con reintentos que falla vuelve a `pendiente` mientras espera el backoff.

Cuerpo del `POST`:

```json
{
  "tipo": "descargar | hashear | esperar",
  "parametros": { ... },
  "timeout": 30,
  "prioridad": "alta | normal | baja",
  "max_reintentos": 0
}
```

Solo `tipo` y `parametros` son obligatorios. Los parámetros se validan según el
tipo: si están mal, la API responde **422** con el detalle.

### Ejemplos con `curl`

**descargar** (I/O-bound). Baja las URLs concurrentemente y devuelve, por cada
una, el código HTTP, los bytes y los segundos:

```bash
curl -s -X POST localhost:8000/tareas -H 'Content-Type: application/json' \
  -d '{"tipo":"descargar","parametros":{"urls":["https://www.python.org","https://example.com","https://httpbin.org/get"]}}'
# {"id":"3f2a...","estado":"pendiente"}

curl -s localhost:8000/tareas/3f2a...
```

**hashear** (CPU-bound). SHA-256 aplicado N veces. El `modo` elige dónde
corre: `hilo` (por defecto), `proceso`, o `bloqueante`. Este último es un
anti-patrón a propósito y está solo para la medición 2.

```bash
curl -s -X POST localhost:8000/tareas -H 'Content-Type: application/json' \
  -d '{"tipo":"hashear","parametros":{"texto":"hola","iteraciones":3000000}}'

curl -s -X POST localhost:8000/tareas -H 'Content-Type: application/json' \
  -d '{"tipo":"hashear","parametros":{"texto":"hola","iteraciones":3000000,"modo":"proceso","algoritmo":"sha512"}}'
```

**esperar** (I/O simulado), y su cancelación mientras corre:

```bash
ID=$(curl -s -X POST localhost:8000/tareas -H 'Content-Type: application/json' \
  -d '{"tipo":"esperar","parametros":{"segundos":60}}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["id"])')
sleep 1
curl -s localhost:8000/tareas/$ID          # "estado": "ejecutando"
curl -s -X DELETE localhost:8000/tareas/$ID  # "estado": "cancelada", "error": "Cancelada por el usuario"
```

**Timeout y reintentos con backoff.** Esta tarea dura 10 s pero tiene un
timeout de 1 s, así que falla. Se reintenta 2 veces, esperando 1 s y 2 s, y al
final queda `fallida` con el motivo:

```bash
curl -s -X POST localhost:8000/tareas -H 'Content-Type: application/json' \
  -d '{"tipo":"esperar","parametros":{"segundos":10},"timeout":1,"max_reintentos":2}'
# ... "estado":"fallida","intentos":3,"error":"Timeout: superó el límite de 1.0 s"
```

**Prioridad, listado, estadísticas y métricas:**

```bash
curl -s -X POST localhost:8000/tareas -H 'Content-Type: application/json' \
  -d '{"tipo":"esperar","parametros":{"segundos":1},"prioridad":"alta"}'
curl -s 'localhost:8000/tareas?estado=completada&tipo=esperar'
curl -s localhost:8000/estadisticas
curl -s localhost:8000/metrics
```

**WebSocket de eventos.** Con Python, que ya está en el contenedor:

```bash
docker compose exec api python -c "
import asyncio, websockets
async def main():
    async with websockets.connect('ws://localhost:8000/eventos') as ws:
        while True: print(await ws.recv())
asyncio.run(main())"
```

Cada mensaje tiene la forma
`{"evento":"ejecutando","id":"...","tipo":"esperar","estado":"ejecutando","intentos":1,...}`.

### Tests y mediciones

```bash
docker compose exec api pytest -q            # 33 tests (pytest-asyncio)
python mediciones/medir.py io|bloqueo|pool|cpu|carga   # necesita httpx en el host
```

---

## 2. Arquitectura

```
                   Cliente HTTP / WebSocket
                            │
                            ▼
 ┌───────────────────────────────────────────────────────────────────────┐
 │  Proceso Python — UN hilo, UN event loop (uvicorn + FastAPI)          │
 │                                                                       │
 │  ┌──────────────────┐  put_nowait   ┌────────────────────────────┐    │
 │  │ API (main.py)    │ ────────────► │ ColaPrioridad              │    │
 │  │ POST/GET/DELETE  │  (nunca       │ (subclase de asyncio.Queue)│    │
 │  │ rate limit, 422  │   espera)     │ alta │ normal │ baja       │    │
 │  └───────┬──────────┘               │ round robin 4:2:1          │    │
 │          │ lee/cancela              └─────────────┬──────────────┘    │
 │          ▼                                        │ await get()       │
 │  ┌──────────────────┐               ┌─────────────▼──────────────┐    │
 │  │ Gestor           │◄──────────────│ Pool de N workers          │    │
 │  │ dict id → Tarea  │  actualiza    │ (corrutinas)               │    │
 │  │ en_curso: Tasks  │  estado       │ cada tarea = asyncio.Task  │    │
 │  └───────┬──────────┘               │ con asyncio.timeout()      │    │
 │          │ publica                  └──┬────────┬──────────┬─────┘    │
 │          ▼                             │        │          │          │
 │  ┌──────────────────┐        descargar │ esperar│  hashear │          │
 │  │ BusEventos → WS  │                  ▼        ▼          ▼          │
 │  └──────────────────┘       httpx.AsyncClient  asyncio  run_in_       │
 │                             (gather, 1 cliente  .sleep  executor      │
 │                             compartido)                  │   │        │
 └──────────────────────────────────────────────────────────┼───┼────────┘
                                                            ▼   ▼
                                           ThreadPoolExecutor   ProcessPoolExecutor
                                           (modo "hilo")        (modo "proceso")

  SIGTERM / SIGINT ──► dejar de aceptar ─► esperar en curso (≤ LIMITE_APAGADO)
                       ─► cancelar el resto ─► volcar data/estado_<timestamp>.json
```

### Flujo de una tarea

1. `POST /tareas`: pydantic valida el cuerpo, se crea la `Tarea` en estado
   `pendiente` y se hace `cola.put_nowait((prioridad, id))`. No hay ningún
   `await` en el camino, así que la respuesta 202 sale en ~2 ms aunque la
   tarea dure una hora.
2. Un worker libre, que estaba suspendido en `await cola.get()`, se despierta
   con el id.
3. El worker crea una `asyncio.Task` para la tarea, la registra en
   `en_curso[id]` (para poder cancelarla) y espera a que termine con
   `asyncio.wait`.
4. La tarea pasa a `ejecutando` y corre dentro de
   `async with asyncio.timeout(t)`.
5. Al terminar, pasa a uno de estos estados:
   - `completada`, con el resultado;
   - `fallida`, con el motivo. Si le quedan reintentos, vuelve a `pendiente`
     y se reencola después del backoff;
   - `cancelada`.
6. Cada cambio se publica en el bus de eventos, que lo reenvía a los clientes
   del WebSocket.

### Estructura del código

```
TP2/
├── app/
│   ├── main.py          API FastAPI, lifespan (arranque/apagado), servidor uvicorn
│   ├── gestor.py        Estado, pool de workers, ejecución, cancelación, reintentos, apagado
│   ├── tareas.py        descargar / hashear / esperar
│   ├── cola.py          Cola con prioridades sin inanición (subclase de asyncio.Queue)
│   ├── modelos.py       Tarea, estados, validación de parámetros (pydantic)
│   ├── eventos.py       Bus de eventos para el WebSocket
│   ├── limitador.py     Rate limiting por cliente (token bucket)
│   ├── metricas.py      Formato Prometheus
│   ├── persistencia.py  Volcado JSON y detección del volcado previo
│   └── config.py        Configuración por variables de entorno
├── tests/               33 tests con pytest-asyncio
├── mediciones/
│   ├── medir.py         Script de las mediciones
│   └── resultados/      Números crudos de cada medición (JSON)
├── data/                Volcados estado_<timestamp>.json (volumen de Docker)
├── Dockerfile
└── docker-compose.yml
```

---

## 3. Decisiones de diseño

### ¿Por qué `asyncio.Queue` y no `queue.Queue`?

`queue.Queue` está pensada para **hilos**: su `get()` bloquea el hilo que la
llama con un lock del sistema operativo. Acá todo corre en un único hilo, el
del event loop, así que un `queue.Queue().get()` con la cola vacía congelaría
el programa entero. Ni siquiera podría llegar el POST que la llenaría:
deadlock.

`asyncio.Queue.get()` es una corrutina. Si la cola está vacía, el worker queda
suspendido en un `Future` y el event loop sigue atendiendo requests. Cuando
alguien hace `put`, ese Future se resuelve y el worker se despierta. Además no
necesita locks: no hay hilos que se peleen, solo corrutinas que se turnan en
los `await`.

Para las prioridades hice una **subclase** de `asyncio.Queue` (`app/cola.py`)
que reemplaza `_init/_put/_get`. Es el mismo mecanismo que usa
`asyncio.PriorityQueue` por dentro, así que mantengo `maxsize`, `task_done` y
toda la semántica de la cola.

### ¿Cómo evito que una tarea CPU-bound congele la API?

El event loop es cooperativo: solo puede cambiar de corrutina en un `await`.
Un bucle de 4 millones de `sha256()` no tiene ningún `await`, así que mientras
corre no se atiende nada más. La medición 2 lo muestra: un `GET` tardó
**2,8 s** en vez de 2 ms.

La solución es `loop.run_in_executor(ejecutor, funcion, ...)`:

- La función sincrónica corre en **otro hilo** (`ThreadPoolExecutor`) o en
  **otro proceso** (`ProcessPoolExecutor`).
- La corrutina hace `await` del Future que devuelve. Mientras tanto, el event
  loop queda libre.

Hay dos modos porque se comportan distinto, como se ve en las mediciones:

- **Hilo:** no bloquea el loop, pero **comparte el GIL**. Mientras hashea, le
  disputa el intérprete al hilo del event loop. Las respuestas se mantienen
  (~24 ms), pero son más lentas que sin carga, y varios hashes en hilos
  **no corren en paralelo**. `hashlib` solo suelta el GIL con entradas de más
  de 2 KB, y acá cada iteración hashea 32 bytes.
- **Proceso:** cada proceso tiene su propio intérprete y su propio GIL. Es
  paralelismo real y el event loop queda intacto (2,3 ms). El costo es
  serializar los argumentos con pickle y arrancar los procesos. Por eso
  `hashear_bloque` es una función de módulo: si no, pickle no la puede
  mandar al proceso hijo.

**Detalle importante:** el hash no se manda entero al executor, sino en
**bloques de 50.000 iteraciones** (`BLOQUE_HASH`). Entre bloque y bloque la
corrutina recupera el control, y ahí puede llegarle una cancelación o un
timeout (ver la sección siguiente).

### ¿Cómo implementé la cancelación? ¿Qué pasa con los recursos a medio usar?

Cada tarea en ejecución es una `asyncio.Task` guardada en
`gestor.en_curso[id]`. `DELETE /tareas/{id}` actúa según en qué estado esté la
tarea:

| Situación | Qué hace |
|---|---|
| **En cola** | La marca `cancelada`. `asyncio.Queue` no permite sacar un elemento del medio, así que queda en la cola y el worker la descarta al sacarla (borrado perezoso) |
| **En ejecución** | `task.cancel()` inyecta un `CancelledError` en el `await` donde está suspendida. El DELETE espera (con `await`, sin bloquear el loop) a que la tarea termine de limpiar, así que responde con el estado final |
| **Esperando un reintento** | Cancela la Task del temporizador de backoff |

Qué pasa con los recursos en cada tipo:

- **descargar:** cada descarga corre dentro de `async with cliente.stream(...)`.
  Al llegar el `CancelledError`, el `async with` cierra la respuesta y libera
  la conexión. `asyncio.gather` propaga la cancelación a **todas** las
  descargas hijas, así que no quedan corrutinas huérfanas. El test
  `test_cancelar_descarga_a_mitad` lo verifica contando las Tasks vivas.
  Además, `_descargar_una` captura solo `httpx.HTTPError`, nunca
  `CancelledError`, para no tragarse la cancelación.
- **esperar:** `asyncio.sleep` se cancela al instante.
- **hashear:** un hilo **no se puede matar** desde afuera: Python no lo
  permite. Por eso el trabajo va en bloques. Si se cancela, el bloque que se
  está calculando termina (~25 ms) y su resultado se descarta, pero ya no se
  manda el siguiente. El hilo queda libre casi enseguida. Lo prueba
  `test_cancelar_hash_libera_el_hilo`: con un único hilo, una tarea de 50
  millones de iteraciones cancelada deja pasar a la siguiente en menos de 1 s.
- **Timeouts:** `asyncio.timeout()` usa el mismo mecanismo, porque cancela la
  Task al vencer. Por eso los recursos se liberan igual. La diferencia es que
  convierte el `CancelledError` en `TimeoutError`, y la tarea queda `fallida`
  con el motivo.

En `_ejecutar`, el `except CancelledError` marca la tarea como `cancelada` y
**vuelve a lanzar la excepción**. Si se la tragara, la Task terminaría como
"completada normalmente" y `asyncio` perdería la noción de que fue cancelada.

**El bug que evité.** Si el worker hiciera `await task` y esa tarea se
cancelara por un DELETE, el `CancelledError` subiría hasta el worker. Como
`CancelledError` es `BaseException`, un `except Exception` no lo atrapa, y el
worker **moriría**: con N cancelaciones el pool quedaría vacío. Por eso el
worker espera con `asyncio.wait({task})`, que no relanza ni excepciones ni
cancelaciones de la tarea hija. El worker solo muere si lo cancelan a él, en
el apagado. Lo cubre el test `test_cancelar_no_mata_al_worker`.

### ¿Qué pasa si un worker lanza una excepción no capturada?

Hay dos capas:

1. **La tarea falla, no el worker.** `_ejecutar` captura cualquier
   `Exception` del código de la tarea y la marca `fallida` con
   `"TipoDeError: mensaje"`. Si tiene reintentos, se reencola.
2. **Red de seguridad del worker.** Si hubiera un bug en el propio código del
   worker, el `except Exception` del bucle lo registra con
   `logger.exception` y el worker sigue con la próxima tarea. El `finally`
   siempre llama a `cola.task_done()`, así que el contador de la cola no
   queda desbalanceado.

Si no existieran esas capas, la excepción terminaría la `asyncio.Task` del
worker. Esa excepción quedaría guardada en la Task, sin que nadie la lea
(Python solo avisa con *"Task exception was never retrieved"* cuando el objeto
se destruye). El pool perdería un worker en silencio, y con el tiempo dejaría
de procesar tareas sin ningún error visible.

### Otras decisiones

**httpx en lugar de aiohttp.** La consigna prohíbe `requests` porque es
sincrónico: bloquearía el loop durante cada descarga. Entre las alternativas
asíncronas elegí `httpx` por cuatro motivos:

- tiene una API casi igual a `requests`;
- sirve también para los tests (`ASGITransport` le habla a la app sin red y
  `MockTransport` simula servidores lentos);
- sirve para el script de mediciones, así que hay una sola librería HTTP en
  todo el proyecto;
- su `Limits(max_connections=...)` me da un tope global de conexiones.

aiohttp es algo más rápido con muchísimas conexiones, pero acá el cuello de
botella es la red, no el cliente.

**Un único `httpx.AsyncClient` compartido.** Así se reutilizan conexiones
keep-alive y el límite de conexiones es **global**. Si alguien manda 1.000
tareas de 200 URLs, no se abren 200.000 sockets: como mucho 100 a la vez, y
el resto espera su turno dentro del pool de httpx.

**El POST nunca espera.** Usa `put_nowait`. Si la cola llegó a `MAX_COLA`,
responde **503** en vez de quedarse colgado (backpressure). El límite evita
que una avalancha de tareas consuma toda la memoria.

**Prioridades sin inanición.** Con prioridad estricta, un flujo constante de
tareas `alta` dejaría a las `baja` esperando para siempre. Uso **round robin
ponderado suave** (el algoritmo de nginx) con pesos 4:2:1. La ronda es
`A N A B A N A`: de cada 7 tareas, al menos una es `baja` si hay alguna
esperando. Hay un test que lo verifica con 20 altas y 1 baja.

**Los reintentos no ocupan un worker.** El backoff (`base × 2^(intento-1)`)
se espera en una Task aparte que después reencola la tarea. Si el worker
hiciera el `sleep`, quedaría ocioso varios segundos sin poder tomar otra
tarea.

**Apagado ordenado.** uvicorn ya captura SIGTERM y SIGINT. Yo extendí
`uvicorn.Server.handle_exit` para que, **apenas llega la señal**, el gestor
deje de aceptar tareas (los POST responden 503). Ese método corre dentro del
manejador de señales, así que solo cambia un flag: nada de I/O ni logging, que
no son seguros ahí. Después, en el cierre del `lifespan`:

1. Se cancelan los temporizadores de reintento.
2. Se espera hasta `LIMITE_APAGADO` a las tareas en curso
   (`asyncio.wait(..., timeout=)`).
3. Se cancelan las que no terminaron, con el motivo "Cancelada por apagado
   del servidor".
4. Se cancelan los workers y se espera a que terminen.
5. Se vuelca el estado a `data/estado_<timestamp>.json`. La escritura es
   atómica: se escribe un `.tmp` y se renombra con `os.replace`.
6. Se cierran el cliente HTTP y los executors.

Las tareas que seguían en la cola quedan `pendiente` en el volcado. Al
arrancar, si hay un volcado previo, se reporta por log con un resumen por
estado.

En Docker, el `CMD` usa la forma exec (`["python", "-m", "app.main"]`) para
que Python sea el PID 1 y reciba el SIGTERM directamente, y
`stop_grace_period: 20s` le da margen antes del SIGKILL. Lo probé con
`docker compose stop` (SIGTERM) y con `docker kill -s INT` (SIGINT):

```
INFO  plataforma: Apagado ordenado: no se aceptan tareas nuevas
INFO  plataforma.gestor: Esperando hasta 10 s a 4 tareas en curso...
WARN  plataforma.gestor: Cancelando 1 tareas que no terminaron a tiempo
INFO  plataforma.gestor: Estado volcado en /app/data/estado_20261128_221233.json
...
INFO  plataforma: Volcado previo encontrado: /app/data/estado_20261128_221233.json
      {'total': 9, 'por_estado': {'completada': 3, 'cancelada': 1, 'pendiente': 5}}
```

---

## 4. Mediciones

Todas las corrí contra el contenedor con `mediciones/medir.py`. Los números
crudos de cada corrida están en `mediciones/resultados/`.

**Máquina:** Intel Core i7-8750H (6 núcleos / 12 hilos), Linux 6.14,
Docker 29, Python 3.12.

### Medición 1: Concurrencia I/O

Hice 20 descargas de 20 sitios reales distintos (python.org, github.com,
wikipedia, um.edu.ar, debian.org, etc.), con la **misma tarea** en sus dos
modos: `secuencial` (un `for` con `await` adentro) y `concurrente`
(`asyncio.gather`). Corrí una pasada de calentamiento (DNS y TLS) y después 5
repeticiones alternando los modos.

| Repetición | Secuencial | Concurrente | Descarga más lenta |
|---|---|---|---|
| 1 | 2,92 s | 1,00 s | 0,97 s |
| 2 | 2,74 s | 1,14 s | 1,11 s |
| 3 | 2,82 s | 1,10 s | 1,08 s |
| 4 | 2,42 s | 0,96 s | 0,93 s |
| 5 | 2,72 s | 1,11 s | 1,10 s |
| **Mediana** | **2,74 s** | **1,10 s** | 1,08 s |

**Speedup: 2,5x.**

**Interpretación.** Los números cumplen la predicción al pie de la letra:

- En modo secuencial, el total es **exactamente la suma** de las 20
  descargas: 2,74 s, contra 2,74 s de suma.
- En modo concurrente, el total es **la descarga más lenta más ~20 ms**:
  1,10 s contra 1,08 s.

El speedup "solo" es 2,5x por un motivo concreto. Una sola URL,
**www.um.edu.ar, tarda ~1 s** en todas las corridas, mientras que las otras 19
tardan entre 0,05 y 0,3 s. Esa URL sola ya pesa un tercio de la suma, y en el
modo concurrente marca el piso. Con 20 URLs igual de rápidas, el speedup se
acercaría a 20x. La lección es que la concurrencia no acelera a la más lenta:
**la convierte en el límite**.

En una corrida previa, `gnu.org` cortó la conexión y en modo concurrente llegó
al timeout de 15 s. La tarea entera tardó 15 s, pero las otras 19 descargas
completaron bien. Por eso cada URL captura su propio error en vez de hacer
fallar a todas.

### Medición 2: El event loop bloqueado

Mandé una tarea `hashear` de **4.514.672 iteraciones de SHA-256**, calibradas
para durar ~3 s. Mientras corría, el cliente hizo `GET /tareas` uno atrás de
otro y medí la latencia de cada uno. Repetí la prueba con los tres modos de
ejecución:

| Modo | GETs respondidos durante el hash | Mediana | p95 | Máximo |
|---|---|---|---|---|
| Sin carga (referencia) | 40 | 7,5 ms | 8,2 ms | 8,8 ms |
| **`bloqueante`** (sin executor) | **1** | **2796,6 ms** | 2796,6 ms | **2796,6 ms** |
| `hilo` (`ThreadPoolExecutor`) | 27 | 24,2 ms | 31,4 ms | 36,8 ms |
| `proceso` (`ProcessPoolExecutor`) | 57 | 2,3 ms | 3,5 ms | 5,1 ms |

**Interpretación.**

- **Sin executor**, el servidor quedó **sordo durante 2,8 segundos**. El
  primer GET llegó justo después de que arrancó el hash y no se respondió
  hasta que terminó. Durante los 3 s del hash entró **un solo** request. Lo
  mismo le habría pasado a cualquier otro cliente, al WebSocket, a los
  timeouts (que no pueden dispararse sin el loop) y a las demás tareas. Una
  sola línea sin `await` congela todo el sistema.
- **Con executor en hilo**, la API respondió siempre, en ~24 ms en lugar de
  2.796 ms: **115 veces mejor**. Pero no vuelve a la referencia, porque el
  hilo del hash y el del event loop se pelean el GIL. Python fuerza un cambio
  de hilo cada 5 ms (`sys.getswitchinterval()`), así que cada request espera
  algunos turnos.
- **Con executor en proceso**, el loop queda completamente libre (2,3 ms):
  el hash corre en otro intérprete, con otro GIL. Incluso sale más rápido que
  la referencia. Probablemente es la CPU subiendo de frecuencia con la carga:
  la referencia se midió con la máquina en reposo.

La diferencia entre la primera fila y las otras dos es el punto de la
materia: asyncio da concurrencia **solo si el código coopera** haciendo
`await`.

### Medición 3: Techo del pool

Mandé N tareas `esperar 1 s` todas a la vez y medí cuánto tardó el lote
completo. Lo repetí con dos tamaños de pool:

| Tareas | 4 workers | Rondas teóricas (4) | 16 workers | Rondas teóricas (16) |
|---|---|---|---|---|
| 1 | 1,09 s | 1 | 1,09 s | 1 |
| 2 | 1,02 s | 1 | 1,11 s | 1 |
| 4 | 1,05 s | 1 | 1,05 s | 1 |
| 8 | **2,11 s** | 2 | 1,08 s | 1 |
| 16 | 4,11 s | 4 | 1,12 s | 1 |
| 32 | 8,13 s | 8 | **2,12 s** | 2 |
| 64 | 16,16 s | 16 | 4,14 s | 4 |

**El límite está exactamente en `WORKERS` tareas simultáneas.** Hasta ese
número, el lote tarda lo que una tarea. A partir de ahí, el tiempo crece en
escalones de `⌈N / WORKERS⌉` rondas: la tarea número 5 tiene que esperar a
que se libere uno de los 4 workers. El ~0,1 s de más en cada fila es el
polling del cliente cada 100 ms.

Esto confirma que **el techo no es asyncio sino el tamaño del pool**. Para
tareas I/O-bound los workers son baratísimos: son corrutinas, no hilos, y
cada una ocupa unos pocos KB. Subir `WORKERS` a cientos movería el techo
proporcionalmente.

**El techo de CPU es distinto.** Para verlo, mandé N hashes de 2 millones de
iteraciones a la vez, con 16 workers y 8 hilos, así que el pool no era el
límite:

| Hashes simultáneos | Modo `hilo` | Modo `proceso` |
|---|---|---|
| 1 | 1,31 s | 1,37 s |
| 2 | 2,99 s | 1,57 s |
| 4 | 6,20 s | 2,11 s |
| 8 | **11,90 s** | **3,23 s** |

- **Con hilos**, el tiempo crece **linealmente** con N, e incluso un poco
  peor: 8 hashes tardan 9 veces lo que uno. El GIL deja ejecutar bytecode
  Python a un solo hilo por vez, y cambiar entre hilos tiene su costo. Ahí el
  techo es **un núcleo**, aunque la máquina tenga 12.
- **Con procesos**, 8 hashes tardan 2,4 veces lo que uno. Hay paralelismo
  real, y el tiempo empieza a degradarse cuando N supera los **6 núcleos
  físicos**: los 12 "hilos" de Hyper-Threading comparten unidades de
  ejecución.

### Extra: ¿qué pasa si mando 10.000 tareas de golpe?

Mandé 10.000 `POST` de `esperar 0 s` desde 5 procesos cliente con 20
conexiones cada uno, con el rate limit desactivado. Con un solo proceso
cliente, el cuello de botella era el cliente mismo (100% de CPU en el cliente
y 23% en el servidor).

| Métrica | Valor |
|---|---|
| POST aceptados | 10.000 / 10.000 (todos 202) |
| Tiempo en encolar las 10.000 | 8,07 s → **1.239 POST/s** |
| Latencia del POST (mediana / p95 / máx.) | 74 ms / 93 ms / 753 ms |
| Hasta vaciar la cola | 8,17 s (los workers iban a la par) |
| CPU del servidor durante la ráfaga | **~104%** (un núcleo entero) |
| Memoria del contenedor | 47 MB → 59 MB |
| `GET /tareas` con 10.000 tareas | **435 ms** |

**Qué se rompe primero.**

1. **El núcleo del event loop.** El servidor quedó al ~100% de **un** núcleo
   parseando HTTP y validando JSON, mientras los otros 11 núcleos miraban.
   Ese es el techo de diseño de "un solo hilo": para pasarlo habría que
   correr varios procesos de uvicorn, y entonces la cola en memoria ya no
   podría ser compartida.
2. **Los endpoints que recorren todo.** `GET /tareas` sin filtro serializa
   10.000 tareas a JSON en el loop: **435 ms en los que no se atiende nada
   más**. Es la respuesta honesta a "mostrame dónde tu código podría bloquear
   el event loop". Lo mitiga el parámetro `limite`, pero la solución real
   sería paginar.
3. **La memoria, a largo plazo.** El `dict` de tareas nunca se limpia. Con
   ~1,2 KB por tarea no es urgente, pero crece sin límite.

Lo que **no** se rompe: la cola. `MAX_COLA=10000` devuelve 503 antes de
quedarse sin memoria, el límite de conexiones de httpx protege la red, y el
rate limit (activado por defecto) le pone freno a un solo cliente.

---

## 5. Conceptos del curso aplicados

| Concepto | Clase | Dónde está en el código |
|---|---|---|
| **Productor-consumidor** | 11 | El POST produce en `ColaPrioridad` y los workers consumen (`gestor._worker`). Es el mismo patrón que con `threading` + `queue.Queue`, pero con corrutinas. **No hace falta `Lock`** porque el event loop no interrumpe entre `await`s: entre `cola.get()` y `en_curso[id] = task` no hay ningún `await`, así que ninguna otra corrutina puede ver ese estado a medio actualizar. Con hilos, el planificador del SO podría cortar en cualquier bytecode |
| **Servidores concurrentes** | 13-14 | En TP1 y en clase, cada cliente era un hilo o un proceso. Acá uvicorn atiende miles de conexiones con un hilo: cada conexión es una corrutina suspendida en un `await` de lectura del socket |
| **I/O multiplexing** | 17 | Debajo de `asyncio` hay un `epoll` (selector). Cuando hago `gather` de 20 descargas, los 20 sockets quedan registrados en el mismo `epoll_wait`, y el loop despierta a cada corrutina cuando *su* socket tiene datos. Es el `select()` de la clase 17, escondido detrás de `await` |
| **De `yield` a `async`** | 18 | Una corrutina es un generador con superpoderes: `await` suspende la función guardando su estado, como `yield`, y el loop la retoma con `send()`. `cancel()` es literalmente un `throw(CancelledError)` en ese punto de suspensión, por eso la cancelación llega "en el próximo `await`" y por eso el hash bloqueante no se puede cancelar |
| **HTTP y FastAPI** | 19 | Endpoints, códigos de estado con significado (202 Accepted porque la tarea se aceptó pero no se completó, 409, 422, 429, 503), validación con pydantic, `Depends`, `lifespan` |
| **Asyncio en red y avanzado** | 20-21 | `asyncio.Queue`, `Task`, `cancel()`, `asyncio.timeout()`, `asyncio.wait` vs `gather`, `run_in_executor`, cancelar y esperar todas las Tasks en el apagado para no dejar huérfanas, WebSocket |
| **`concurrent.futures`** | 22 | `ThreadPoolExecutor` vs `ProcessPoolExecutor` en la tarea `hashear`, con la medición del GIL. `shutdown(cancel_futures=True)` al apagar |
| **Señales** | TP1 | SIGTERM/SIGINT con manejador que solo levanta un flag (lo único seguro dentro de un manejador). Es la misma idea que el SIGHUP del TP1 |
| **Context managers y generadores** | Bloque 0 | `lifespan` es un `@asynccontextmanager`: lo de antes del `yield` es el arranque y lo de después el apagado. `async with asyncio.timeout()`, `async with cliente.stream()` para liberar conexiones |

---

## 6. Respuestas a las preguntas de corrección

**"Mostrame dónde tu código podría bloquear el event loop."**
Hay tres lugares:

- El modo `hashear` `bloqueante`, a propósito.
- `GET /tareas` sin filtro con muchas tareas: 435 ms con 10.000.
- La escritura del JSON al apagar (`json.dump` sincrónico). Ahí da igual,
  porque ya no se atienden requests.

Fuera de eso, todo el I/O es asíncrono. Lo único CPU-bound va al executor en
bloques.

**"¿Qué pasa si cancelo una tarea justo a mitad de una descarga?"**
Le llega un `CancelledError` en el `await` donde está, que normalmente es la
lectura de un trozo del body. Lo que sigue:

- El `async with cliente.stream()` cierra la respuesta y libera la conexión.
- `gather` cancela las demás descargas de la misma tarea.
- La tarea queda `cancelada` y el DELETE responde cuando ya terminó de limpiar.
- El worker queda libre para la próxima.

No quedan corrutinas ni sockets huérfanos.

**"¿Por qué tu pool no necesita un `Lock`?"**
Porque hay un solo hilo, y una corrutina solo cede el control en un `await`
explícito. Las secciones que modifican estado compartido (la cola, el dict de
tareas, los contadores del rate limiter) no tienen `await` en el medio, así
que son atómicas respecto de las demás corrutinas. El único estado compartido
con otro hilo es el de `run_in_executor`, y ahí no comparto nada: la función
recibe bytes y devuelve bytes.

**"Si te mando 10.000 tareas de golpe, ¿qué se rompe primero?"**
Lo medí (ver el extra de la sección 4):

- Las 10.000 entran.
- Lo primero que se satura es **un núcleo de CPU** del event loop, a ~1.200
  POST/s.
- Después se degradan los endpoints que recorren todas las tareas.
- El rate limit (200 de ráfaga y 50/s por IP) frena a un solo cliente antes,
  y `MAX_COLA` evita quedarse sin memoria.

**"¿Qué diferencia hay entre `asyncio.gather` y un `for` con `await` adentro?"**
El `for` con `await` espera que cada corrutina termine antes de **crear** la
siguiente, así que el tiempo es la suma. `gather` las envuelve a todas en
Tasks de entrada y las deja correr juntas, así que el tiempo es el de la más
lenta. Es la medición 1: 2,74 s contra 1,10 s, con exactamente el mismo
código de descarga y solo `modo` cambiado. Además, `gather` propaga la
cancelación a todas las hijas.

**"¿Por qué `time.sleep()` en una corrutina es un bug y `asyncio.sleep()` no?"**
`time.sleep(5)` duerme **el hilo**, y en el hilo está el event loop: nada más
corre durante 5 s. Es el mismo efecto que el hash bloqueante de la medición 2.
`asyncio.sleep(5)` registra un timer en el loop y suspende *solo esa
corrutina*. Mientras tanto, el loop atiende todo lo demás. Además,
`asyncio.sleep` se puede cancelar y `time.sleep` no. En este proyecto no hay
ningún `time.sleep`.

---

## 7. Extensiones implementadas (bonus)

| Extensión | Dónde | Detalle |
|---|---|---|
| **WebSocket `/eventos`** | `eventos.py`, `main.py` | Cada cliente tiene su propia cola. Publicar es `put_nowait`, así que un cliente lento **nunca frena a los workers**: si se llena su buffer, se descartan sus eventos más viejos |
| **Prioridades** | `cola.py` | 3 niveles con round robin ponderado 4:2:1. **Sin inanición**: la `baja` sale al menos 1 de cada 7 |
| **Reintentos con backoff exponencial** | `gestor._fallar` | `max_reintentos` por tarea. Las esperas son 1 s, 2 s, 4 s… y no ocupan un worker. También se pueden cancelar durante el backoff |
| **Rate limiting** | `limitador.py` | Token bucket por IP. Responde 429 con `Retry-After` |
| **Métricas Prometheus** | `metricas.py` | `/metrics`: tareas por estado, workers, cola por prioridad, duración por tipo, clientes WS |
| **Tests** | `tests/` | 33 tests con pytest-asyncio, con la app real (lifespan y workers) y un servidor HTTP falso. Cubren: cancelación en cola, en ejecución, a mitad de descarga y durante el backoff; que cancelar no mata workers; que el hilo del hash se libera; timeouts; reintentos; prioridades; que el hash en hilo no bloquea y el bloqueante sí; el apagado con y sin límite; el volcado previo; el WebSocket |
| **Tarea con dos executors** | `tareas.hashear` | `hashear` acepta `modo: hilo/proceso` y `algoritmo: sha256/sha512/md5`. La medición 3b compara hilos contra procesos |

---

## 8. Limitaciones conocidas

- **Un solo núcleo para el loop.** El servidor no puede usar más de un núcleo
  para atender HTTP. Para escalar habría que correr varios procesos detrás de
  una cola externa (Redis, por ejemplo), y eso ya no sería "en memoria".
- **El estado no se limpia.** Las tareas terminadas quedan en memoria para
  siempre. Faltaría expirarlas después de cierto tiempo o cantidad.
- **`GET /tareas` no está paginado.** Con decenas de miles de tareas,
  serializar la lista bloquea el loop algunos cientos de ms (medido).
- **Las tareas pendientes no se recuperan.** Al arrancar solo se *reporta* el
  volcado previo; las tareas que quedaron `pendiente` no se reencolan.
- **Cancelación con latencia.** Cancelar un hash en modo `proceso` puede
  tardar hasta un bloque, y el bloque en curso se calcula igual. En modo
  `bloqueante` no se puede cancelar ni respeta el timeout, que es justamente
  lo que demuestra.
- **Cancelación perezosa en la cola.** Las tareas canceladas mientras estaban
  encoladas siguen ocupando un lugar en `MAX_COLA` hasta que un worker las
  descarta.
- **Rate limit poco fino.** Es por IP. Detrás de un proxy o NAT, todos los
  clientes comparten límite, y desde el host a Docker todos llegan con la IP
  del gateway.
- **Las mediciones dependen de internet.** La medición 1 usa sitios reales,
  así que los números cambian según la red y el momento.

---

## 9. Lo que aprendí

> ⚠️ *Borrador. Reescribilo con tus propias palabras antes de entregar.*

Antes de este TP pensaba en asyncio como "la forma rápida de hacer las
cosas". La medición 2 me cambió esa idea: una sola función sin `await`
dejó al servidor sordo casi tres segundos, y no importaba cuántos workers
tuviera. asyncio no hace nada más rápido. Lo que hace es aprovechar el
tiempo muerto de esperar a la red, y eso solo funciona si todo el código
coopera. Por eso ahora lo pienso como "concurrencia cooperativa": la
palabra importante es *cooperativa*.

Lo que más me costó fue la cancelación. Parecía trivial (`task.cancel()` y
listo) hasta que encontré que, si el worker hacía `await` de una tarea
cancelada, el `CancelledError` lo mataba a él también, porque no es una
`Exception` común. Entendí que `cancel()` es literalmente lanzar una
excepción en el punto donde la corrutina está suspendida, igual que
`throw()` en los generadores de la clase 18. Eso explica por qué un hilo
no se puede cancelar (no tiene puntos de suspensión) y me llevó a partir el
hash en bloques.

También me sorprendió que pasar el hash a un hilo, que es lo que pide la
consigna, no era la solución completa. La API dejó de congelarse, pero cada
request seguía tardando el triple, y ocho hashes en hilos tardaban nueve
veces lo que uno. Ahí vi el GIL en números y no solo en la teoría: hilos
para no bloquear, procesos para paralelizar.
