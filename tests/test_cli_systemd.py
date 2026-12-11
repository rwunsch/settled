"""`settled install` / `uninstall` / `status` on Linux: a systemd user unit.

The launchd half is tests/test_service_file.py and tests/test_cli.py. Here
there is no launchctl on PATH and the service manager is systemd --user,
through sessionplatform's SystemdUser: the desk's launch agent becomes
`~/.config/systemd/user/dev.sessionkit.settled.desk.service`, loaded with
`systemctl --user daemon-reload` and `enable --now`.

Nothing reaches the real systemd: every run points SESSIONPLATFORM_SYSTEMCTL
at tests/_fakesystemctl.py (argv logged, units scripted), under a scratch
HOME. The conftest points it at a path that does not exist otherwise.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from _fakesystemctl import FakeSystemctl

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from settled import cli  # noqa: E402

UNIT = f"{cli.LABEL}.service"


@pytest.fixture
def linux(tmp_path):
    """A scratch HOME, no launchctl on PATH, systemd chosen, the fake systemctl.
    Returns (home, run, fake)."""
    home = tmp_path / "home"
    home.mkdir()
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    fake = FakeSystemctl(tmp_path)

    def run(*args, **env):
        e = {k: v for k, v in os.environ.items() if k != "SETTLED_HOME"}
        e.update(HOME=str(home), PYTHONPATH=str(ROOT), PATH=str(bin_),
                 SESSIONPLATFORM_SERVICE_MANAGER="systemd",
                 SESSIONPLATFORM_SYSTEMCTL=str(fake.program),
                 SETTINGS_PASSKEYS=str(tmp_path / "pk.json"), **env)
        return subprocess.run([sys.executable, "-m", "settled", *args], cwd="/", env=e,
                              capture_output=True, text=True, timeout=60)

    return home, run, fake


def unit_file(home: Path) -> Path:
    return home / ".config" / "systemd" / "user" / UNIT


def service_file(home: Path) -> Path:
    return home / ".sessionkit" / "settled" / "services" / "desk.json"


def no_launchctl_words(r: subprocess.CompletedProcess) -> None:
    said = r.stdout + r.stderr
    assert "launchctl" not in said and "Traceback" not in said, said


def test_install_writes_the_unit_and_enables_it(linux):
    home, run, fake = linux
    r = run("install", "--port", "8799")
    assert r.returncode == 0, r.stdout + r.stderr
    no_launchctl_words(r)
    text = unit_file(home).read_text()
    assert f"ExecStart={sys.executable} -m settled serve --port 8799\n" in text
    assert "Restart=always\n" in text and "WantedBy=default.target\n" in text
    log = home / ".sessionkit" / "settled" / "log" / "web.log"
    assert f"StandardOutput=append:{log}\n" in text
    assert f"Environment=HOME={home}\n" in text
    assert log.parent.is_dir()
    writes = [c for c in fake.calls() if c[1] not in ("show", "list-units")]
    assert writes[-2:] == [["--user", "daemon-reload"], ["--user", "enable", "--now", UNIT]]
    assert f"enabled and started {UNIT} on http://localhost:8799/" in r.stdout
    assert "Next: run `settled enrol` here" in r.stdout
    rec = json.loads(service_file(home).read_text())
    assert rec["enabled"] is True and rec["port"] == 8799
    assert rec["install"] == "settled install --port 8799"
    assert not (home / "Library").exists(), "nothing under ~/Library on Linux"


def test_install_dry_run_prints_the_unit_and_writes_nothing(linux):
    home, run, fake = linux
    r = run("install", "--dry-run")
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("[Unit]\nDescription=")
    assert f"ExecStart={sys.executable} -m settled serve --port {cli.DEFAULT_PORT}" in r.stdout
    assert f"would write {unit_file(home)}" in r.stderr and "nothing written" in r.stderr
    assert "systemctl --user enable --now" in r.stderr
    no_launchctl_words(r)
    assert not (home / ".config").exists() and not (home / ".sessionkit").exists()
    assert fake.calls() == []


def test_a_failed_enable_is_exit_1_naming_systemctl(linux):
    home, run, fake = linux
    fake.state["enable_rc"] = 1
    fake.save()
    r = run("install")
    assert r.returncode == 1, r.stdout + r.stderr
    assert f"systemctl --user enable --now {UNIT} failed (1)" in r.stderr
    assert f"journalctl --user -u {UNIT}" in r.stderr
    no_launchctl_words(r)
    assert json.loads(service_file(home).read_text())["enabled"] is True, \
        "the file is the owner's word, written before the load, as on macOS"


def test_status_reads_the_unit(linux):
    home, run, fake = linux
    assert run("install", "--port", "8799").returncode == 0
    fake.unit(cli.LABEL, ActiveState="active", SubState="running", MainPID="4242")
    r = run("status")
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("agent: active (running), pid 4242; unit: present; port: 8799; "
                               "passkeys: "), r.stdout
    no_launchctl_words(r)


def test_status_with_nothing_installed(linux):
    home, run, fake = linux
    r = run("status")
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("agent: not loaded; unit: absent; port: -; passkeys: "), r.stdout
    no_launchctl_words(r)


def test_uninstall_disables_removes_and_keeps_the_service_file(linux):
    home, run, fake = linux
    assert run("install", "--port", "8799").returncode == 0
    r = run("uninstall")
    assert r.returncode == 0, r.stdout + r.stderr
    assert not unit_file(home).exists()
    assert ["--user", "disable", "--now", UNIT] in fake.calls()
    assert fake.calls()[-1] == ["--user", "daemon-reload"]
    assert f"settled: {UNIT} stopped and disabled; unit removed" in r.stdout
    rec = json.loads(service_file(home).read_text())
    assert rec["enabled"] is False and rec["port"] == 8799
    no_launchctl_words(r)
    again = run("uninstall")
    assert again.returncode == 0 and "unit was not there" in again.stdout


def test_a_user_manager_that_cannot_be_reached_is_one_line_not_a_traceback(linux):
    home, run, fake = linux
    fake.state["nobus"] = True
    fake.save()
    for verb, rc in (("install", 1), ("uninstall", 1), ("status", 0)):
        r = run(verb)
        assert r.returncode == rc, (verb, r.stdout + r.stderr)
        assert "systemd --user cannot be reached" in r.stdout + r.stderr, verb
        no_launchctl_words(r)


def test_the_conftest_fence_names_no_real_systemctl():
    assert os.environ["SESSIONPLATFORM_SYSTEMCTL"].endswith("no-systemctl-here")
    assert not Path(os.environ["SESSIONPLATFORM_SYSTEMCTL"]).exists()
