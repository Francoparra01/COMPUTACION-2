"""Lógica de la interfaz, configuración, agregador y señales."""

import json
import os
import signal

import config
import display
import senales
from agregador import calcular


def proc(pid, ppid=1, cpu=0.0, rss=0, comando="x", usuario="root", uid=0):
    return {"pid": pid, "ppid": ppid, "cpu": cpu, "rss_kb": rss, "comando": comando,
            "usuario": usuario, "uid": uid, "comm": comando.split()[0], "estado": "S",
            "threads": 1, "kernel": False}


LISTA = [proc(1, 0, 1.0, 500, "init"), proc(20, 1, 50.0, 100, "python3 app.py", "agustin", 1000),
         proc(30, 20, 5.0, 900, "bash", "agustin", 1000), proc(40, 1, 50.0, 50, "sshd")]


def test_filtros():
    assert [p["pid"] for p in display.filtrar(LISTA, "PYTHON")] == [20]
    assert [p["pid"] for p in display.filtrar(LISTA, "", "agus")] == [20, 30]
    assert [p["pid"] for p in display.filtrar(LISTA, "", "1000")] == [20, 30]


def test_ordenamiento():
    assert [p["pid"] for p in display.ordenar(LISTA, "cpu")] == [20, 40, 30, 1]  # empate: por PID
    assert [p["pid"] for p in display.ordenar(LISTA, "rss")] == [30, 1, 20, 40]
    assert [p["pid"] for p in display.ordenar(LISTA, "pid")] == [1, 20, 30, 40]


def test_arbol():
    filas = display.armar_arbol(LISTA, "pid")
    assert [(p["pid"], pref) for p, pref in filas] == [
        (1, ""), (20, "├─ "), (30, "│  └─ "), (40, "└─ ")]


def test_intervalos_respetan_minimos():
    assert display.cambiar_intervalo("resumen", 0.5, -1) == 0.5   # mínimo 0.5
    assert display.cambiar_intervalo("resumen", 2.0, +1) == 2.5
    assert display.cambiar_intervalo("senales", 5.0, -1) == 5.0   # mínimo 5
    assert display.cambiar_intervalo("senales", 10.0, +1) == 11.0
    assert display.cambiar_intervalo("scheduling", 60.0, +1) == 60.0  # máximo


def test_formatos():
    assert display.tamanio(512) == "512 KiB"
    assert display.tamanio(2048) == "2.0 MiB"
    assert display.duracion(93784) == "1d 2h 3m"
    assert display.sparkline([0, 50, 100], 10, 100) == "▁▄█"


def test_config(tmp_path):
    ruta = tmp_path / "config.json"
    ruta.write_text(json.dumps({"intervalos": {"senales": 1, "resumen": 3}, "filtro_usuario": "root",
                                "orden": "rss"}))
    c, error = config.cargar(ruta)
    assert error is None
    assert c["intervalos"]["senales"] == 5.0   # se acota al mínimo
    assert c["intervalos"]["resumen"] == 3.0
    assert c["filtro_usuario"] == "root" and c["orden"] == "rss"

    ruta.write_text("{mal json")
    c, error = config.cargar(ruta)
    assert error and c["intervalos"] == config.INTERVALOS_DEFAULT  # no se cae


class Valor:
    def __init__(self, v):
        self.value = v


def test_agregador_top_y_alertas():
    snapshot = {"resumen": {"datos": {p["pid"]: p for p in LISTA + [proc(50, cpu=95.0, rss=4000)]}},
                "sistema": {"datos": {"zombies": [{"pid": 9, "ppid": 1, "comm": "z"}],
                                      "memoria": {"MemTotal": 10000}}}}
    intervalos = {v: Valor(2.0) for v in config.VISTAS}
    latidos = [100.0] * 9
    r = calcular(snapshot, intervalos, latidos, ahora=101.0)
    assert [p["pid"] for p in r["top_cpu"]] == [50, 20, 40]
    assert [p["pid"] for p in r["top_mem"]] == [50, 30, 1]
    assert any("Zombie: PID 9" in a for a in r["alertas"])
    assert any("CPU alta: PID 50" in a for a in r["alertas"])
    assert any("Memoria alta: PID 50" in a for a in r["alertas"])
    assert not any(s["atrasado"] for s in r["salud"].values())
    r = calcular(snapshot, intervalos, latidos, ahora=200.0)  # nadie latió en 100 s
    assert all(s["atrasado"] for s in r["salud"].values())


def test_self_pipe():
    previos = {s: signal.getsignal(s) for s in senales.MANEJADAS}
    fd = senales.instalar_self_pipe()
    try:
        os.kill(os.getpid(), signal.SIGUSR1)
        os.kill(os.getpid(), signal.SIGHUP)
        assert senales.leer_senales(fd) == [signal.SIGUSR1, signal.SIGHUP]
        assert senales.leer_senales(fd) == []
    finally:
        signal.set_wakeup_fd(-1)
        for s, h in previos.items():
            signal.signal(s, h)
        os.close(fd)
