"""Los 7 analizadores contra el /proc de muestra."""

from analizadores import fds, memoria, resumen, scheduling, senales, sistema, threads
from conftest import MUESTRAS

PIDS = [7, 99, 4242, 55555]  # 55555 no existe: simula un proceso que murió


def test_resumen():
    estado = {}
    r = resumen.analizar(PIDS, estado, False, proc=MUESTRAS)
    assert set(r) == {7, 99, 4242}  # el que no existe se saltea sin romper
    p = r[4242]
    assert p["ppid"] == 1 and p["uid"] == 1000 and p["gid"] == 1000
    assert p["estado"] == "S" and p["threads"] == 2 and p["rss_kb"] == 10240
    assert p["comando"] == "python3 app.py --modo prueba"
    assert p["cpu"] == 0.0  # primera lectura: todavía no hay delta
    assert r[99]["comando"] == "[defunct-hijo]" and r[99]["kernel"]  # sin cmdline
    # Segunda lectura: ya hay historial de jiffies para el delta
    assert (4242, 12345) in estado["jiffies"]


def test_memoria():
    m = memoria.analizar([4242], {}, False, proc=MUESTRAS)[4242]
    assert m["VmSize"] == 102400 and m["VmHWM"] == 12288 and m["VmSwap"] == 512
    assert m["minflt"] == 1500 and m["majflt"] == 2
    assert m["segmentos"]["heap"]["kb"] == 1024
    assert "regiones_grandes" not in m
    verbose = memoria.analizar([4242], {}, True, proc=MUESTRAS)[4242]
    assert verbose["regiones_grandes"][0]["kb"] == 2048


def test_fds():
    f = fds.analizar([4242], {}, False, proc=MUESTRAS)[4242]
    assert f["total"] == 9
    assert f["por_tipo"]["tty"] == 2 and f["por_tipo"]["socket"] == 1


def test_threads():
    hilos = threads.analizar([4242, 99], {}, False, proc=MUESTRAS)[4242]
    assert [h["tid"] for h in hilos] == [4242, 4243]
    principal, worker = hilos
    assert principal["principal"] and not worker["principal"]
    assert worker["nombre"] == "worker" and worker["estado"] == "R"
    assert worker["involuntarios"] == 2000


def test_senales():
    s = senales.analizar([4242], {}, False, proc=MUESTRAS)[4242]
    assert s["SigCgt"]["senales"][:2] == ["SIGINT", "SIGTERM"]
    assert s["SigIgn"]["senales"] == ["SIGPIPE"]
    assert s["SigBlk"]["senales"] == ["SIGCHLD"]
    assert s["ShdPnd"]["senales"] == ["SIGKILL"]
    assert s["SigPnd"]["senales"] == []


def test_scheduling():
    r = scheduling.analizar([4242, 7], {}, False, proc=MUESTRAS)
    assert r[4242]["politica"] == "OTHER" and r[4242]["afinidad"] == "0-3"
    assert (r[4242]["sid"], r[4242]["pgid"]) == (4200, 4242)
    assert r[4242]["voluntarios"] == 150 and r[4242]["involuntarios"] == 30
    assert r[7]["politica"] == "FIFO" and r[7]["rt_priority"] == 50


def test_sistema():
    estado = {}
    s = sistema.analizar([7, 99, 4242], estado, False, proc=MUESTRAS)
    assert s["cpu"] is None  # primera lectura: falta el delta
    assert s["procesos"] == 3 and s["por_estado"] == {"S": 2, "Z": 1}
    assert s["threads"] == 1 + 1 + 2
    assert s["zombies"] == [{"pid": 99, "ppid": 4242, "comm": "defunct-hijo"}]
    assert s["memoria"]["SwapFree"] == 1500000
    s2 = sistema.analizar([7], estado, False, proc=MUESTRAS)
    assert s2["cpu"]["idle"] == 0.0  # mismas lecturas: delta 0 en todo
