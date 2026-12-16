from council import cli
from council.chat import app


def test_chat_subcommand_parses(monkeypatch):
    seen = []
    monkeypatch.setattr(app, "main", lambda port, open_browser, server=None, fake=False, runs=None: seen.append((port, open_browser)) or 0)
    assert cli.main(["chat", "--port", "9999", "--no-open"]) == 0
    assert seen == [(9999, False)]


def test_chat_defaults_to_8765_and_opens_the_browser(monkeypatch):
    seen = []
    monkeypatch.setattr(app, "main", lambda port, open_browser, server=None, fake=False, runs=None: seen.append((port, open_browser, server, runs)) or 0)
    cli.main(["chat"])
    assert seen == [(8765, True, cli.DEFAULT_SERVER, cli.RUNS)]


def test_chat_runs_folder_can_be_given(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(app, "main", lambda port, open_browser, server=None, fake=False, runs=None: seen.append(runs) or 0)
    assert cli.main(["chat", "--runs", str(tmp_path / "runs")]) == 0
    assert seen == [tmp_path / "runs"]


def test_the_cli_loads_the_chat_server_only_when_asked():
    import subprocess
    import sys
    code = "import sys, council.cli; sys.exit('council.chat.app' in sys.modules or 'council.chat.web' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


def test_fake_is_hidden_from_help(capsys):
    import pytest
    with pytest.raises(SystemExit):
        cli.main(["chat", "--help"])
    out = capsys.readouterr().out
    assert "--port" in out and "--fake" not in out


def test_fake_starts_and_serves_the_page():
    import re
    import subprocess
    import sys
    import urllib.request
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    proc = subprocess.Popen([sys.executable, "-m", "council", "chat", "--fake", "--no-open", "--port", "0"],
                            cwd=root, stdout=subprocess.PIPE, text=True)
    try:
        link = None
        for line in proc.stdout:
            m = re.search(r"Council chat: (\S+)", line)
            if m:
                link = m.group(1)
                break
        assert link
        assert b"<html" in urllib.request.urlopen(link, timeout=10).read().lower()
    finally:
        proc.terminate()
        # A clean exit, not death by the signal: serve's cleanup ran.
        assert proc.wait(10) == 0
