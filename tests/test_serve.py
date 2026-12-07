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


def launch(tmp_path, port):
    """Runs serve.sh for real against a stand-in llama-server that only records its arguments."""
    bin_dir, model = tmp_path / "bin", tmp_path / "m.gguf"
    bin_dir.mkdir(exist_ok=True)
    model.write_bytes(b"")
    stub = bin_dir / "llama-server"
    stub.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {tmp_path}/argv\n'
                    f'echo "${{LLAMA_API_KEY:-unset}} $(umask)" > {tmp_path}/env\n')
    stub.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "XDG_STATE_HOME": str(tmp_path / "state"),
           "LLAMA_API_KEY": "a stray key from the shell"}
    r = subprocess.run(["bash", str(SERVE), "--model", str(model), "--port", str(port)], capture_output=True,
                       text=True, env=env)
    assert r.returncode == 0, r.stderr
    return tmp_path / "state" / "personalities" / f"server-{port}.key"


def test_each_launch_gets_a_private_key_that_never_appears_in_its_arguments(tmp_path):
    key_file = launch(tmp_path, 18431)
    key = key_file.read_text().strip()
    assert len(key) == 64 and key_file.stat().st_mode & 0o777 == 0o600
    argv = (tmp_path / "argv").read_text()
    record = (key_file.parent / "server-18431.json").read_text()
    assert f"--api-key-file\n{key_file}" in argv and key not in argv and key not in record

    key_file.chmod(0o644)
    assert launch(tmp_path, 18431).read_text().strip() != key and key_file.stat().st_mode & 0o777 == 0o600


def test_a_dry_run_makes_no_key():
    r = dry()
    assert r.returncode == 0 and "--api-key-file" in r.stdout and "--api-key " not in r.stdout


def test_the_server_keeps_its_files_private_and_ignores_a_stray_key(tmp_path):
    state = tmp_path / "state" / "personalities"
    state.mkdir(parents=True, mode=0o755)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text("not the key")
    (state / "server-18433.key").symlink_to(elsewhere)
    key_file = launch(tmp_path, 18433)
    assert not key_file.is_symlink() and elsewhere.read_text() == "not the key"
    assert state.stat().st_mode & 0o777 == 0o700 and (state / "slots-18433").stat().st_mode & 0o777 == 0o700
    assert (tmp_path / "env").read_text().split() == ["unset", "0077"]
