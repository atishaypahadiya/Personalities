import os
import subprocess
from pathlib import Path

import pytest

SERVE = Path(__file__).resolve().parents[1] / "scripts" / "serve.sh"


def dry(*args, env=None):
    return subprocess.run(["bash", str(SERVE), "--dry-run", *args], capture_output=True, text=True,
                          env={**os.environ, **(env or {})})


def test_the_server_listens_on_this_machine_even_if_the_environment_says_otherwise():
    r = dry(env={"LLAMA_ARG_HOST": "0.0.0.0"})
    assert r.returncode == 0 and "--host 127.0.0.1" in r.stdout


@pytest.mark.parametrize("extra", [["--host", "0.0.0.0"], ["--host", "::"], ["--host", "127.0.0.1,0.0.0.0"],
                                   ["--host", "127.evil.example"], ["--connect"], ["--rpc", "10.0.0.2:50052"],
                                   ["--host=0.0.0.0"], ["--rpc=10.0.0.2:50052"],
                                   ["--host", "0.0.0.0", "--host", "127.0.0.1"], ["--host", "127.0.0.1,"],
                                   ["--host", "127.0.0.1\n0.0.0.0"]])
def test_a_host_beyond_this_machine_is_refused_unless_asked_for(extra):
    r = dry("--", *extra)
    assert r.returncode == 2 and "--allow-network" in r.stderr
    assert dry("--allow-network", "--", *extra).returncode == 0


@pytest.mark.parametrize("host", ["127.0.0.2", "localhost", "::1"])
def test_another_loopback_host_is_fine(host):
    assert dry("--", "--host", host).returncode == 0


@pytest.mark.parametrize("var", ["LLAMA_ARG_CONNECT", "LLAMA_ARG_RPC"])
def test_a_tunnel_or_remote_compute_in_the_environment_is_refused(var):
    assert dry(env={var: "1"}).returncode == 2
    assert dry("--allow-network", env={var: "1"}).returncode == 0


def test_a_host_without_a_value_is_refused():
    r = dry("--", "--host")
    assert r.returncode == 2 and "needs a value" in r.stderr
