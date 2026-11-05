# -*- coding: utf-8 -*-
"""deploy/gpo-prep.ps1 against a scratch profile: a stub pyrevit and stub update.cmd. Windows only.

The attachment lines are the real "pyrevit env" shapes seen on fleet machines,
including "Engine: DEFAULT (2712)", a non-"master" clone name and AllUsers.
"""

import ctypes
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "gpo-prep.ps1"
POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell")

pytestmark = pytest.mark.skipif(os.name != "nt" or not POWERSHELL, reason="needs Windows PowerShell")

# env prints engine-after.txt once an attach happened, engine.txt before that.
_PYREVIT_STUB = r"""@echo off
if /i "%1"=="env" (
  if exist "%~dp0attach.log" ( type "%~dp0engine-after.txt" ) else ( type "%~dp0engine.txt" )
  exit /b 0
)
if /i "%1"=="attach" ( >>"%~dp0attach.log" echo %* & exit /b 0 )
exit /b 1
"""

_LINE = 'Unnamed-363FBF8 | Product: "{product}" | Engine: {engine} | Path: "C:\\Program Files\\pyRevit-Master"{scope}'


def _lines(rows, all_users):
    scope = " | AllUsers" if all_users else ""
    return "".join(_LINE.format(product=p, engine=e, scope=scope) + "\r\n" for p, e in rows)


def _revit_running():
    out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True).stdout
    return any(part.lower() == "revit.exe" for part in out.replace('"', "").split(","))


def _is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _run(tmp_path, ext_share="main", all_users=False, journals=False):
    if _revit_running():
        pytest.skip("Revit is running here; the script would correctly refuse to change anything")
    appdata, local, bin_dir = tmp_path / "ad", tmp_path / "la", tmp_path / "bin"
    main, pilot = tmp_path / "share" / "06_RevitMCP", tmp_path / "share" / "06_RevitMCP_pilot"
    for d in (appdata / "pyRevit", local / "RevitMCP", bin_dir, main / "install", pilot / "install"):
        d.mkdir(parents=True)
    (local / "RevitMCP" / "current-version.txt").write_text("2026.09.17-1352.110bf73\r\n", encoding="ascii")
    (local / "RevitMCP" / "update.log").write_text("[x] already at 2026.09.17-1352.110bf73\r\n", encoding="ascii")
    if journals:
        (main / "gpo" / "01_Journals").mkdir(parents=True)
    registered = (main if ext_share == "main" else pilot) / "install" / ".." / "ext"
    ini = ('[core]\r\nuserextensions = ["{}"]\r\n[routes]\r\nenabled = true\r\n'
           .format(str(registered).replace("\\", "\\\\")))
    (appdata / "pyRevit" / "pyRevit_config.ini").write_bytes(ini.encode("utf-8"))
    before = [("2024.3 Update", "DEFAULT (2712)"), ("2022.1.2 Hotfix", "DEFAULT (2712)"),
              ("Autodesk Revit 2020", "DEFAULT (2712)")]
    after = [("2024.3 Update", "IPY342 (342)"), ("2022.1.2 Hotfix", "DEFAULT (2712)"),
             ("Autodesk Revit 2020", "DEFAULT (2712)")]
    (bin_dir / "engine.txt").write_text(_lines(before, all_users), encoding="ascii")
    (bin_dir / "engine-after.txt").write_text(_lines(after, all_users), encoding="ascii")
    (bin_dir / "pyrevit.cmd").write_text(_PYREVIT_STUB.replace("\n", "\r\n"), encoding="ascii")
    marker = tmp_path / "update-ran.txt"
    for share in (main, pilot):
        (share / "install" / "update.cmd").write_text(
            '@echo off\r\n>>"{}" echo %~dp0\r\n'.format(marker), encoding="ascii")
    env = dict(os.environ, APPDATA=str(appdata), LOCALAPPDATA=str(local))
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
         "-ShareRoot", str(main), "-PyRevit", str(bin_dir / "pyrevit.cmd")],
        env=env, capture_output=True, timeout=120)
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    raw = (local / "RevitMCP" / "gpo-prep.log").read_bytes()
    attach = bin_dir / "attach.log"
    return {
        "journals": main / "gpo" / "01_Journals",
        "raw_log": raw,
        "log": raw.decode("utf-8"),
        "attach": attach.read_text().strip() if attach.exists() else None,
        "ini": (appdata / "pyRevit" / "pyRevit_config.ini").read_text(encoding="utf-8"),
        "marker": marker,
    }


def test_script_is_ascii_so_windows_powershell_reads_it():
    data = SCRIPT.read_bytes()
    assert all(b < 0x80 for b in data) and b"*" not in data


def test_default_2712_engine_is_switched_only_for_revit_2024_and_newer(tmp_path):
    r = _run(tmp_path)
    assert r["attach"] == "attach Unnamed-363FBF8 342 2024"
    assert "Revit 2024+ now on IPY342" in r["log"]
    assert "engine: Revit 2022 (DEFAULT 2712) left as is" in r["log"]
    assert "engine: Revit 2020 (DEFAULT 2712) left as is" in r["log"]
    assert 'host = "127.0.0.1"' in r["ini"] and "port = 48884" in r["ini"]
    assert r["marker"].exists() and "06_RevitMCP\\install" in r["marker"].read_text()


def test_log_has_no_byte_order_mark(tmp_path):
    assert not _run(tmp_path)["raw_log"].startswith(b"\xef\xbb\xbf")


def test_all_users_attachment_is_left_to_an_administrator(tmp_path):
    if _is_admin():
        pytest.skip("this check is for a non-administrator session")
    r = _run(tmp_path, all_users=True)
    assert r["attach"] is None
    assert ("needs an administrator: pyrevit attach Unnamed-363FBF8 342 2024 --allusers") in r["log"]


def _engine_only(tmp_path, with_profile):
    if _revit_running():
        pytest.skip("Revit is running here; the script would correctly refuse to change anything")
    bin_dir, program_data, users = tmp_path / "bin", tmp_path / "pd", tmp_path / "Users"
    for d in (bin_dir, program_data, users / "Public"):
        d.mkdir(parents=True)
    if with_profile:
        mcp = users / "ivanov" / "AppData" / "Local" / "RevitMCP"
        mcp.mkdir(parents=True)
        (mcp / "current-version.txt").write_text("old", encoding="ascii")
    rows = [("2024.3 Update", "DEFAULT (2712)")]
    (bin_dir / "engine.txt").write_text(_lines(rows, False), encoding="ascii")
    (bin_dir / "engine-after.txt").write_text(_lines([("2024.3 Update", "IPY342 (342)")], False), encoding="ascii")
    (bin_dir / "pyrevit.cmd").write_text(_PYREVIT_STUB.replace("\n", "\r\n"), encoding="ascii")
    env = dict(os.environ, ProgramData=str(program_data))
    journals = tmp_path / "journals"
    journals.mkdir()
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
         "-EngineOnly", "-PyRevit", str(bin_dir / "pyrevit.cmd"), "-ProfilesRoot", str(users),
         "-JournalDir", str(journals)],
        env=env, capture_output=True, timeout=120)
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    log = program_data / "RevitMCP" / "gpo-prep.log"
    attach = bin_dir / "attach.log"
    return (log.read_text(encoding="utf-8") if log.exists() else None,
            attach.read_text().strip() if attach.exists() else None,
            sorted(p.name for p in journals.iterdir()))


def test_engine_only_does_nothing_where_nobody_has_revitmcp(tmp_path):
    log, attach, journals = _engine_only(tmp_path, with_profile=False)
    assert log is None and attach is None and journals == []


def test_engine_only_switches_the_engine_where_a_profile_has_revitmcp(tmp_path):
    log, attach, journals = _engine_only(tmp_path, with_profile=True)
    assert attach == "attach Unnamed-363FBF8 342 2024"
    assert "RevitMCP profiles ivanov" in log and "Revit 2024+ now on IPY342" in log
    assert journals == [os.environ["COMPUTERNAME"] + "_SYSTEM.log"]


def test_user_run_copies_its_logs_to_the_journal_folder(tmp_path):
    r = _run(tmp_path, journals=True)
    base = "{}_{}".format(os.environ["COMPUTERNAME"], os.environ["USERNAME"])
    names = sorted(p.name for p in r["journals"].iterdir())
    assert names == [base + ".log", base + "_update.log"]
    copied = (r["journals"] / (base + ".log")).read_text(encoding="utf-8")
    assert "RevitMCP 2026.09.17-1352.110bf73" in copied and copied.rstrip().endswith("done")


def test_missing_journal_folder_is_logged_and_does_not_fail(tmp_path):
    r = _run(tmp_path, journals=False)
    assert "done" in r["log"]
    log_after = (tmp_path / "la" / "RevitMCP" / "gpo-prep.log").read_text(encoding="utf-8")
    assert "01_Journals not reachable; not copied" in log_after


def test_pilot_user_is_never_switched_to_the_main_payload(tmp_path):
    r = _run(tmp_path, ext_share="pilot")
    assert "update: skipped; our extension is not registered from" in r["log"]
    assert not r["marker"].exists()
