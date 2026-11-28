"""Parseo de /proc con archivos de muestra (tests/muestras/proc)."""

import signal

import pytest

import procfs
from conftest import MUESTRAS


def test_stat_con_espacios_y_parentesis_en_el_nombre():
    st = procfs.leer_stat(4242, MUESTRAS)
    # Un split() ingenuo correría todos los campos una o dos posiciones
    assert st["comm"] == "Web (Content) x"
    assert st["estado"] == "S"
    assert st["ppid"] == 1
    assert (st["pgrp"], st["sid"]) == (4242, 4200)
    assert (st["minflt"], st["cminflt"], st["majflt"], st["cmajflt"]) == (1500, 300, 2, 1)
    assert (st["utime"], st["stime"]) == (120, 45)
    assert (st["prioridad"], st["nice"], st["num_threads"]) == (20, 0, 2)
    assert st["starttime"] == 12345
    assert (st["cpu_actual"], st["rt_priority"], st["policy"]) == (3, 0, 0)


def test_stat_de_un_thread():
    st = procfs.leer_stat(4242, MUESTRAS, tid=4243)
    assert st["pid"] == 4243 and st["comm"] == "worker" and st["estado"] == "R"


def test_status_y_kb():
    status = procfs.leer_status(4242, MUESTRAS)
    assert status["Uid"].split()[0] == "1000"
    assert procfs.kb(status["VmRSS"]) == 10240
    assert procfs.kb(None) == 0  # los hilos de kernel no tienen VmRSS


def test_cmdline():
    assert procfs.leer_cmdline(4242, MUESTRAS) == ["python3", "app.py", "--modo", "prueba"]
    assert procfs.leer_cmdline(99, MUESTRAS) == []  # zombie: cmdline vacío


def test_listar():
    assert procfs.listar_pids(MUESTRAS) == [7, 99, 4242]
    assert procfs.listar_tids(4242, MUESTRAS) == [4242, 4243]


@pytest.mark.parametrize("hexa, esperado", [
    ("0000000000000000", []),
    ("0000000000004002", ["SIGINT", "SIGTERM"]),       # bits 1 y 14
    ("0000000000000001", ["SIGHUP"]),                  # bit 0 = señal 1
    ("0000000000010000", ["SIGCHLD"]),                 # bit 16 = señal 17
    ("0000000380004002", ["SIGINT", "SIGTERM", "SIG32", "SIG33", "SIGRTMIN"]),
    ("8000000000000000", ["SIGRTMAX"]),                # bit 63 = señal 64
])
def test_decodificar_mascara(hexa, esperado):
    assert procfs.decodificar_mascara(hexa) == esperado


def test_nombre_senal_tiempo_real():
    assert procfs.nombre_senal(signal.SIGRTMIN + 3) == "SIGRTMIN+3"


@pytest.mark.parametrize("destino, tipo", [
    ("socket:[56789]", "socket"), ("pipe:[1111]", "pipe"), ("anon_inode:[eventfd]", "anon_inode"),
    ("/dev/shm/pym-1-abc (deleted)", "memoria_compartida"), ("/dev/pts/0", "tty"), ("/dev/tty1", "tty"), ("/dev/null", "dispositivo"),
    ("/memfd:buffer (deleted)", "memfd"), ("/tmp/x (deleted)", "borrado"),
    ("/var/log/app.log", "archivo"), ("net:[4026531840]", "otro"),
])
def test_tipo_fd(destino, tipo):
    assert procfs.tipo_fd(destino) == tipo


def test_listar_fds_desde_symlinks():
    fds = procfs.listar_fds(4242, MUESTRAS)
    assert [n for n, _, _ in fds] == [0, 1, 2, 3, 4, 5, 6, 7, 10]  # orden numérico, no alfabético
    assert fds[3] == (3, "socket:[56789]", "socket")


def test_segmentos_de_maps():
    regiones = procfs.parsear_maps(procfs.leer(f"{MUESTRAS}/4242/maps"))
    g = procfs.agrupar_segmentos(regiones)
    assert g["text"] == {"kb": 2048 + 8, "regiones": 2}   # binario r-xp + [vdso]
    assert g["data"] == {"kb": 64 + 64, "regiones": 2}    # rw-p del binario + anónima
    assert g["heap"]["kb"] == 1024
    assert g["stack"]["kb"] == 132
    assert g["shared"]["kb"] == 1024                     # rw-s
    assert g["otros"]["kb"] == 4                         # r--p


def test_sistema_global():
    stat = procfs.leer_stat_global(MUESTRAS)
    assert stat["cpus"] == 2 and stat["btime"] == 1700000000
    mem = procfs.leer_meminfo(MUESTRAS)
    assert mem["MemTotal"] == 16000000
    load = procfs.leer_loadavg(MUESTRAS)
    assert load["1min"] == 0.52 and load["entidades"] == 812
    assert procfs.leer_uptime(MUESTRAS) == 93784.25


def test_porcentajes_cpu_por_delta():
    antes = dict.fromkeys(procfs.CAMPOS_CPU, 0)
    despues = dict(antes, user=30, system=10, idle=50, iowait=10)
    pct = procfs.porcentajes_cpu(antes, despues)
    assert (pct["user"], pct["system"], pct["idle"], pct["iowait"]) == (30.0, 10.0, 50.0, 10.0)


def test_cpu_porcentaje_de_un_proceso():
    # 50 jiffies en 1 s con CLK_TCK=100 -> medio núcleo
    assert procfs.cpu_porcentaje(100, 10.0, 150, 11.0, clk_tck=100) == 50.0
    assert procfs.cpu_porcentaje(100, 10.0, 300, 11.0, clk_tck=100) == 200.0  # 2 núcleos
    assert procfs.cpu_porcentaje(100, 10.0, 150, 10.0, clk_tck=100) == 0.0


def test_proceso_que_desaparece():
    with pytest.raises(procfs.ERRORES_PROC):
        procfs.leer_stat(123456, MUESTRAS)
