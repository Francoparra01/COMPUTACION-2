"""El monitor real (modo daemon, sin TUI) contra el /proc real: señales,
supervisión de analizadores y apagado limpio."""

import glob
import json
import os
import re
import signal
import subprocess
import sys
import time

import pytest

from conftest import RAIZ


def hijos(pid):
    with open(f"/proc/{pid}/task/{pid}/children") as f:
        return [int(x) for x in f.read().split()]


def esperar(condicion, limite=10.0):
    fin = time.time() + limite
    while time.time() < fin:
        if condicion():
            return True
        time.sleep(0.1)
    return False


@pytest.fixture
def monitor(tmp_path):
    env = dict(os.environ, MODO="daemon", MONITOR_DUMPS=str(tmp_path / "dumps"),
               MONITOR_LOGS=str(tmp_path / "logs"))
    # Sesión propia: el monitor y sus hijos quedan en su propio grupo de procesos
    p = subprocess.Popen([sys.executable, os.path.join(RAIZ, "src", "main.py")], env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         start_new_session=True)
    log = tmp_path / "logs" / "monitor.log"
    assert esperar(lambda: log.exists() and "Monitor iniciado" in log.read_text())
    yield p, tmp_path, log
    try:
        os.killpg(p.pid, signal.SIGKILL)  # pase lo que pase, no dejar procesos vivos
    except ProcessLookupError:
        pass
    p.wait()


def test_senales_supervision_y_apagado(monitor):
    p, tmp, log = monitor
    # Manager + recolector + 7 analizadores + agregador = 10 hijos
    assert esperar(lambda: len(hijos(p.pid)) == 10)

    # SIGUSR1 -> dump con el snapshot
    time.sleep(2.5)
    p.send_signal(signal.SIGUSR1)
    assert esperar(lambda: glob.glob(str(tmp / "dumps" / "dump_*.json")))
    dump = json.loads(open(glob.glob(str(tmp / "dumps" / "dump_*.json"))[0]).read())
    assert dump["pid_monitor"] == p.pid
    assert str(p.pid) in dump["snapshot"]["resumen"]["datos"]  # el monitor se ve a sí mismo

    # SIGUSR2 -> verbose, SIGHUP -> recarga config
    p.send_signal(signal.SIGUSR2)
    p.send_signal(signal.SIGHUP)
    assert esperar(lambda: "Modo verbose ON" in log.read_text() and "config recargada" in log.read_text())

    # kill -9 a un analizador: el supervisor lo relanza
    victima = int(re.search(r"'memoria': (\d+)", log.read_text()).group(1))
    os.kill(victima, signal.SIGKILL)
    assert esperar(lambda: "relanzado como PID" in log.read_text())
    assert esperar(lambda: len(hijos(p.pid)) == 10)

    # SIGTERM -> apagado limpio
    p.send_signal(signal.SIGTERM)
    assert p.wait(timeout=10) == 0
    texto = log.read_text()
    assert "Monitor apagado limpiamente" in texto
    assert "terminate()" not in texto  # todos terminaron solos al ver el Event


def test_ctrl_c_al_grupo_de_procesos(monitor):
    """Ctrl+C manda SIGINT a TODO el grupo de la terminal. Los hijos lo
    ignoran y el principal coordina el cierre."""
    p, tmp, log = monitor
    assert esperar(lambda: len(hijos(p.pid)) == 10)
    os.killpg(p.pid, signal.SIGINT)  # como Ctrl+C: a todo el grupo
    assert p.wait(timeout=10) == 0
    assert "Monitor apagado limpiamente" in log.read_text()


def test_si_matan_al_principal_los_hijos_no_quedan_huerfanos(monitor):
    p, tmp, log = monitor
    assert esperar(lambda: len(hijos(p.pid)) == 10)
    lista = hijos(p.pid)
    os.kill(p.pid, signal.SIGKILL)  # el principal muere sin poder avisar a nadie
    p.wait()
    assert esperar(lambda: not any(os.path.exists(f"/proc/{h}") and
                                   open(f"/proc/{h}/stat").read().split()[2] != "Z" for h in lista), 5)
