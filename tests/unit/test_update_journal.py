# -*- coding: utf-8 -*-
"""update.cmd refreshes one journal file per user and PC on the share after every run.

The file is <share>\\gpo\\01_Journals\\<COMPUTER>_<user>_update.log, a copy of the
whole local update.log, replaced on each run (gpo-prep.ps1 writes the same name).
The Windows test runs the real update.cmd against a scratch share and profile;
MCP_PREPARED keeps the pyRevit pass out of it, so nothing outside tmp is touched.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
NAMING = "-replace '[^\\w.-]', '_'"


def test_every_exit_of_update_cmd_passes_the_journal():
    # read_text turns the file's CRLF into "\n".
    text = (DEPLOY / "update.cmd").read_text(encoding="ascii")
    head, body = text.split("\n:update\n", 1)
    assert "call :update %*" in head and "if defined MCP_SHARE_OK call :journal" in head
    assert head.index("call :update %*") < head.index("call :journal") < head.index("exit /b %MCP_RC%")
    # Inside a called label %0 is the label, so the script's folder comes from HERE.
    assert "%~dp0" not in body.split("\n:journal\n")[0]
    # Only a run that reached the share writes there (no second SMB timeout).
    assert body.index('call :log "share unreachable') < body.index('set "MCP_SHARE_OK=1"')
    journal = body.split("\n:journal\n", 1)[1].split("\n:log\n", 1)[0]
    assert r"%SHARE%\gpo\01_Journals" in journal and "'_update.log'" in journal
    assert NAMING in journal and "Copy-Item -LiteralPath $env:LOG" in journal and "-Force" in journal


def test_journal_name_matches_gpo_prep():
    gpo = (DEPLOY / "gpo-prep.ps1").read_text(encoding="ascii")
    assert NAMING in gpo and "'_update.log'" in gpo and r"gpo\01_Journals" in gpo


@pytest.mark.skipif(os.name != "nt", reason="runs update.cmd under cmd.exe")
def test_update_cmd_replaces_one_journal_file_per_user_and_pc(tmp_path):
    share = tmp_path / "share"
    (share / "install").mkdir(parents=True)
    for name in ("update.cmd", "find-python.cmd", "prepare_workstation.py"):
        shutil.copy2(DEPLOY / name, share / "install" / name)
    (share / "payload" / "app").mkdir(parents=True)
    (share / "payload" / "VERSION").write_bytes(b"2026.11.26-test")
    (share / "payload" / "app" / "server.py").write_bytes(b"# stub\n")
    (share / "payload" / "app" / "warm.py").write_bytes(b"pass\n")
    journals = share / "gpo" / "01_Journals"
    journals.mkdir(parents=True)
    for name in ("Roaming", "Local", "pf"):
        (tmp_path / name).mkdir()
    windir = os.environ.get("SystemRoot", r"C:\Windows")
    env = dict(os.environ, APPDATA=str(tmp_path / "Roaming"), LOCALAPPDATA=str(tmp_path / "Local"),
               PROGRAMFILES=str(tmp_path / "pf"), MCP_PYEXE=sys.executable, MCP_PREPARED="1",
               COMPUTERNAME="WS-TEST", USERNAME="e.test user",
               PATH=os.pathsep.join([os.path.join(windir, "System32"), windir,
                                     os.path.join(windir, "System32", "WindowsPowerShell", "v1.0")]))
    local_log = tmp_path / "Local" / "RevitMCP" / "update.log"
    expected = journals / "WS-TEST_e.test_user_update.log"  # the space becomes "_", as in gpo-prep

    def run():
        done = subprocess.run(["cmd", "/c", str(share / "install" / "update.cmd")], env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=180)
        assert done.returncode == 0, done.stdout.decode("cp866", "replace")[-2000:]

    run()  # first install of the payload
    assert [p.name for p in journals.iterdir()] == [expected.name]
    assert expected.read_bytes() == local_log.read_bytes()
    assert b"now at 2026.11.26-test" in expected.read_bytes()

    run()  # "already at": same single file, now with the longer log
    assert [p.name for p in journals.iterdir()] == [expected.name]
    assert expected.read_bytes() == local_log.read_bytes()
    assert expected.read_bytes().count(b"already at 2026.11.26-test") == 1

    shutil.rmtree(journals)  # a share without the folder: no error, one local line
    run()
    assert not journals.exists()
    assert b"01_Journals not found; not copied" in local_log.read_bytes()
