# -*- coding: utf-8 -*-
"""deploy/prepare_workstation.py: install.cmd's own replacement for START-HERE.txt.

Offline: pyrevit.exe and tasklist are replaced by a fake that edits a scratch
pyRevit_config.ini the way the real CLI does.
"""

import json
import os
import re

import pytest

from deploy import prepare_workstation as prep

OWN = r"\\srv-dfs\BIM\06_RevitMCP_pilot\install\..\ext"
OLD_MAIN = r"\\srv-dfs\BIM\06_RevitMCP\install\..\ext"
OLD_PILOT1 = r"\\Srv-dfs\BIM\06_RevitMCP\RevitMCP-pilot-20261026-113138\ext"
FOREIGN = r"\\other-server\tools\pyRevitExtensions"
FOREIGN_OFFLINE = r"\\offline\share\ext"

LINE = '{clone} | Product: "Autodesk Revit {year}" | Engine: {engine} | Path: "C:\\pyRevit-Master"{scope}'


def env_lines(*rows):
    return "\n".join(["==> Attachments"] + [LINE.format(clone=c, year=y, engine=e,
                                                        scope=" | AllUsers" if a else "")
                                            for c, y, e, a in rows]) + "\n"


def ini_text(paths, routes="[routes]\nenabled = true\nport = 48884\n", newline="\n"):
    text = ("[core]\nuserextensions = {}\n{}[foreign.extension]\ndisabled = false\n"
            .format(json.dumps(paths), routes))
    return text.replace("\n", newline)


# --------------------------------------------------------------------------- #
# pure helpers
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("routes,stops", [
    ("[routes]\nenabled = true\n", 0),
    ('[routes]\nenabled = true\nhost = "127.0.0.1"\nport = 48885\n', 0),
    ("[routes]\nenabled = false\n", 1),
    ('[routes]\nenabled = true\nhost = "0.0.0.0"\n', 1),
    ("[routes]\nenabled = true\nport = 99999\n", 1),
    ("", 1),
    # An empty host is no host (pyRevit listens on 0.0.0.0): replaced, not a stop.
    ('[routes]\nenabled = true\nhost = ""\n', 0),
    ("[routes]\nenabled = true\nhost =\n", 0),
])
def test_routes_problems(routes, stops):
    assert len(prep.routes_problems(prep.routes_state(ini_text([], routes)))) == stops


@pytest.mark.parametrize("host_line", ['host = ""', "host =", "host = ''  "])
def test_add_routes_host_replaces_an_empty_host_in_place(host_line):
    text = ini_text([], "[routes]\nenabled = true\n{}\nport = 48885\n".format(host_line), "\r\n")
    new, added = prep.add_routes_host(text)
    assert added == 'host = "127.0.0.1" (was empty)'
    assert '[routes]\r\nenabled = true\r\nhost = "127.0.0.1"\r\nport = 48885\r\n[foreign.extension]' in new
    assert new.count("host") == 1 and "\n" not in new.replace("\r\n", "")
    new, added = prep.add_routes_host(ini_text([], '[routes]\nhost = ""\n'))
    assert added == 'host = "127.0.0.1" (was empty); port = 48884'
    assert prep.routes_port(prep.routes_state(new)) == 48884 and new.count("host") == 1


def test_add_routes_host_adds_host_and_missing_port_and_keeps_newlines():
    text = ini_text([], "[routes]\nenabled = true\n", "\r\n")
    new, added = prep.add_routes_host(text)
    assert added == 'host = "127.0.0.1"; port = 48884'
    assert '[routes]\r\nhost = "127.0.0.1"\r\nport = 48884\r\nenabled = true\r\n[foreign.extension]' in new
    assert "\n" not in new.replace("\r\n", "")
    state = prep.routes_state(new)
    assert (state["host"], state["port"], prep.routes_port(state)) == ("127.0.0.1", "48884", 48884)


def test_add_routes_host_keeps_existing_port_and_never_changes_a_host():
    new, added = prep.add_routes_host(ini_text([], "[routes]\nenabled = true\nport = 48885\n"))
    assert added == 'host = "127.0.0.1"' and prep.routes_port(prep.routes_state(new)) == 48885
    text = ini_text([], '[routes]\nenabled = true\nhost = "127.0.0.1"\n')
    assert prep.add_routes_host(text) == (text, "")


def test_parse_attachments_reads_engine_scope_and_unnamed_clone():
    rows, unreadable = prep.parse_attachments(env_lines(
        ("master", 2024, "DEFAULT (2712)", False), ("Unnamed-363FBF8", 2025, "IPY342 (342)", True))
        + "broken | Engine: ???\n")
    assert [(r["clone"], r["year"], r["number"], r["all_users"]) for r in rows] == [
        ("master", 2024, "2712", False), ("Unnamed-363FBF8", 2025, "342", True)]
    assert rows[0]["path"] == "C:\\pyRevit-Master" and len(unreadable) == 1


def test_engine_problems():
    rows = prep.parse_attachments(env_lines(("master", 2022, "DEFAULT (2712)", False)))[0]
    assert prep.engine_problems(rows), "no Revit 2024+ attachment must stop"
    rows = prep.parse_attachments(env_lines(("master", 2024, "IPY340 (340)", False)))[0]
    assert prep.engine_problems(rows), "an unknown engine must stop"
    rows = prep.parse_attachments(env_lines(("master", 2024, "IPY2712PR (2712)", False),
                                            ("master", 2021, "IPY277 (277)", False)))[0]
    assert prep.engine_problems(rows) == []


def test_paths_to_forget_keeps_own_exact_string_and_foreign_paths(tmp_path):
    holder = tmp_path / "copied-kit"
    (holder / prep.EXTENSION_FOLDER).mkdir(parents=True)
    own_other_spelling = r"\\srv-dfs\BIM\06_RevitMCP_pilot\ext"
    paths = [OWN, OLD_MAIN, OLD_PILOT1, own_other_spelling, FOREIGN, str(holder)]
    assert prep.paths_to_forget(paths, OWN) == [OLD_MAIN, OLD_PILOT1, own_other_spelling, str(holder)]


def test_registered_paths_reads_json_and_rejects_garbage():
    assert prep.registered_paths(ini_text([OLD_MAIN, FOREIGN])) == [OLD_MAIN, FOREIGN]
    assert prep.registered_paths("[core]\nuserextensions = \n") == []
    with pytest.raises(ValueError):
        prep.registered_paths("[core]\nuserextensions = [broken\n")


# --------------------------------------------------------------------------- #
# prepare(): both passes against a fake pyrevit.exe
# --------------------------------------------------------------------------- #

class FakePyRevit:
    def __init__(self, cfg, rows, revit=False, forget_works=True, drop_offline=True):
        self.cfg, self.rows, self.revit = cfg, list(rows), revit
        self.forget_works, self.drop_offline = forget_works, drop_offline
        self.calls = []

    def _paths(self, change):
        text = open(self.cfg, "rb").read().decode("utf-8")
        paths = change(prep.registered_paths(text))
        lines = [("userextensions = " + json.dumps(paths)) if l.startswith("userextensions") else l
                 for l in text.split("\n")]
        open(self.cfg, "wb").write("\n".join(lines).encode("utf-8"))

    def __call__(self, command):
        if command[0] == "tasklist":
            return 0, '"Revit.exe","1234"' if self.revit else "INFO: No tasks are running"
        args = command[1:]
        self.calls.append(args)
        if args == ["env"]:
            return 0, env_lines(*self.rows)
        if args[0] == "attach":
            self.rows = [(c, y, "IPY342 (342)" if (y == int(args[3])) else e, a)
                         for c, y, e, a in self.rows]
            return 0, ""
        if args[:3] == ["extensions", "paths", "forget"]:
            if self.forget_works:
                # Like pyRevit: also drops a foreign path that is unreachable right now.
                self._paths(lambda ps: [p for p in ps if p != args[3]
                                        and not (self.drop_offline and p == FOREIGN_OFFLINE)])
            return 0, ""
        if args[:3] == ["extensions", "paths", "add"]:
            self._paths(lambda ps: ps + [args[3]])
            return 0, ""
        return 1, "unexpected " + " ".join(args)


@pytest.fixture
def workstation(tmp_path, monkeypatch):
    appdata, local = tmp_path / "Roaming", tmp_path / "Local"
    (appdata / "pyRevit").mkdir(parents=True)
    local.mkdir()
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setattr(prep, "is_admin", lambda: False)
    cfg = appdata / "pyRevit" / "pyRevit_config.ini"

    def make(paths, rows, routes="[routes]\nenabled = true\n", **fake):
        cfg.write_bytes(ini_text(paths, routes).encode("utf-8"))
        pyrevit = FakePyRevit(str(cfg), rows, **fake)
        monkeypatch.setattr(prep, "run", pyrevit)
        monkeypatch.setattr(prep, "revit_running", lambda: pyrevit.revit)
        monkeypatch.setattr(prep, "find_pyrevit", lambda: "pyrevit.exe")
        return cfg, pyrevit, local

    return make


def test_prepare_reinstall_over_pre_pilot_version(workstation):
    cfg, pyrevit, local = workstation([OLD_MAIN, FOREIGN, FOREIGN_OFFLINE],
                                      [("master", 2024, "DEFAULT (2712)", False),
                                       ("master", 2022, "DEFAULT (2712)", False)])
    said = []
    assert prep.prepare(OWN, "pyrevit.exe", said.append) == 0, said
    text = cfg.read_bytes().decode("utf-8")
    assert prep.registered_paths(text) == [FOREIGN, FOREIGN_OFFLINE]
    state = prep.routes_state(text)
    assert (state["host"], state["port"]) == ("127.0.0.1", "48884")
    assert ["attach", "master", "342", "2024"] in pyrevit.calls
    assert not any(c[0] == "attach" and c[3] == "2022" for c in pyrevit.calls)
    assert len(list((local / "RevitMCP").glob("pyRevit_config.before-install-*.ini"))) == 1


def test_prepare_stops_before_any_change(workstation):
    cfg, pyrevit, _ = workstation([OLD_MAIN], [("master", 2024, "DEFAULT (2712)", False)],
                                  routes='[routes]\nenabled = true\nhost = "0.0.0.0"\n', revit=True)
    before = cfg.read_bytes()
    said = []
    assert prep.prepare(OWN, "pyrevit.exe", said.append) == 1
    assert cfg.read_bytes() == before
    assert pyrevit.calls == [["env"]]
    assert sum(line.startswith("STOP:") for line in said) == 2 and said[-1] == "Nothing was changed on this PC."


def test_prepare_all_users_engine_without_admin_is_a_warning(workstation):
    cfg, pyrevit, _ = workstation([OWN], [("Unnamed-363FBF8", 2024, "DEFAULT (2712)", True)])
    said = []
    assert prep.prepare(OWN, "pyrevit.exe", said.append) == 2
    assert not any(c[0] in ("attach", "clones") for c in pyrevit.calls)
    assert any("pyrevit attach Unnamed-363FBF8 342 2024 --allusers" in line for line in said)
    assert prep.registered_paths(cfg.read_bytes().decode("utf-8")) == [OWN]


def test_prepare_registers_unnamed_clone_before_attach_as_admin(workstation, monkeypatch):
    _, pyrevit, _ = workstation([], [("Unnamed-363FBF8", 2024, "DEFAULT (2712)", True)])
    monkeypatch.setattr(prep, "is_admin", lambda: True)
    pyrevit_calls = pyrevit.calls

    def clones_ok(command):
        if command[1:3] == ["clones", "add"]:
            pyrevit_calls.append(command[1:])
            return 0, ""
        return pyrevit(command)

    monkeypatch.setattr(prep, "run", clones_ok)
    assert prep.prepare(OWN, "pyrevit.exe", lambda _: None) == 0
    assert ["clones", "add", "RevitMCP-363FBF8", "C:\\pyRevit-Master"] in pyrevit_calls
    assert ["attach", "RevitMCP-363FBF8", "342", "2024", "--allusers"] in pyrevit_calls


def test_prepare_stops_when_pyrevit_does_not_forget(workstation):
    cfg, _, _ = workstation([OLD_MAIN], [("master", 2024, "IPY342 (342)", False)], forget_works=False)
    said = []
    assert prep.prepare(OWN, "pyrevit.exe", said.append) == 1
    assert any("did not unregister" in line for line in said)
    assert prep.routes_state(cfg.read_bytes().decode("utf-8"))["host"] is None


def test_prepare_repeat_run_changes_nothing(workstation):
    routes = '[routes]\nenabled = true\nhost = "127.0.0.1"\nport = 48884\n'
    cfg, pyrevit, local = workstation([OWN, FOREIGN], [("master", 2024, "IPY342 (342)", False)],
                                      routes=routes)
    before = cfg.read_bytes()
    assert prep.prepare(OWN, "pyrevit.exe", lambda _: None) == 0
    assert cfg.read_bytes() == before and pyrevit.calls == [["env"]]
    assert not list(local.rglob("*.ini"))


# --------------------------------------------------------------------------- #
# maintain(): update.cmd's pass on an installed PC
# --------------------------------------------------------------------------- #

def test_maintain_brings_a_0917_pc_to_what_install_leaves(workstation):
    # The 09.17 installer switched Routes on with a port, wrote no host and never
    # touched the engine; its extension path stays (same share, same folder).
    cfg, pyrevit, local = workstation([OLD_MAIN, FOREIGN],
                                      [("master", 2024, "DEFAULT (2712)", False),
                                       ("master", 2022, "DEFAULT (2712)", False)],
                                      routes="[routes]\nenabled = true\nport = 48884\n")
    said = []
    assert prep.maintain(said.append) == 0, said
    assert ["attach", "master", "342", "2024"] in pyrevit.calls
    assert not any(c[0] == "attach" and c[3] == "2022" for c in pyrevit.calls)
    assert not any(c[0] in ("extensions", "configs") for c in pyrevit.calls)
    text = cfg.read_bytes().decode("utf-8")
    state = prep.routes_state(text)
    assert (state["host"], state["port"]) == ("127.0.0.1", "48884")
    assert prep.registered_paths(text) == [OLD_MAIN, FOREIGN]
    assert len(list((local / "RevitMCP").glob("pyRevit_config.before-update-*.ini"))) == 1
    assert not any(line.startswith("WARNING") for line in said), said


def test_maintain_with_revit_running_looks_at_nothing(workstation):
    cfg, pyrevit, _ = workstation([OWN], [("master", 2024, "DEFAULT (2712)", False)], revit=True)
    before = cfg.read_bytes()
    said = []
    assert prep.maintain(said.append) == prep.REVIT_OPEN == 3
    assert pyrevit.calls == [] and cfg.read_bytes() == before
    assert len(said) == 1 and "Close every Revit window and run Update RevitMCP again" in said[0]


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.20", "localhost"])
def test_maintain_never_changes_an_existing_host_and_says_so(workstation, host):
    routes = '[routes]\nenabled = true\nhost = "{}"\nport = 48884\n'.format(host)
    cfg, _, local = workstation([OWN], [("master", 2024, "IPY342 (342)", False)], routes=routes)
    before = cfg.read_bytes()
    said = []
    assert prep.maintain(said.append) == 0
    assert cfg.read_bytes() == before and not list(local.rglob("*.ini"))
    warnings = [line for line in said if line.startswith("WARNING")]
    assert len(warnings) == 1 and host in warnings[0] and "never changed" in warnings[0]


def test_maintain_without_a_routes_section_switches_nothing_on(workstation):
    cfg, _, _ = workstation([OWN], [("master", 2024, "IPY342 (342)", False)], routes="")
    before = cfg.read_bytes()
    said = []
    assert prep.maintain(said.append) == 0
    assert cfg.read_bytes() == before
    assert any(line.startswith("WARNING") and "Routes is off" in line for line in said)


def test_maintain_all_users_engine_without_admin_warns_and_still_adds_host(workstation):
    cfg, pyrevit, _ = workstation([OWN], [("Unnamed-363FBF8", 2024, "DEFAULT (2712)", True)])
    said = []
    assert prep.maintain(said.append) == 0
    assert not any(c[0] in ("attach", "clones") for c in pyrevit.calls)
    assert any(line.startswith("WARNING") and "--allusers" in line for line in said)
    assert prep.routes_state(cfg.read_bytes().decode("utf-8"))["host"] == "127.0.0.1"


def test_maintain_without_pyrevit_still_adds_host(workstation, monkeypatch):
    cfg, pyrevit, _ = workstation([OWN], [("master", 2024, "DEFAULT (2712)", False)])
    monkeypatch.setattr(prep, "find_pyrevit", lambda: None)
    said = []
    assert prep.maintain(said.append) == 0
    assert pyrevit.calls == []
    assert any(line.startswith("WARNING") and "pyrevit.exe not found" in line for line in said)
    assert prep.routes_state(cfg.read_bytes().decode("utf-8"))["host"] == "127.0.0.1"


def test_maintain_repeat_run_changes_nothing(workstation):
    routes = '[routes]\nenabled = true\nhost = "127.0.0.1"\nport = 48884\n'
    cfg, pyrevit, local = workstation([OWN], [("master", 2024, "IPY342 (342)", False)], routes=routes)
    before = cfg.read_bytes()
    said = []
    assert prep.maintain(said.append) == 0
    assert cfg.read_bytes() == before and pyrevit.calls == [["env"]]
    assert not list(local.rglob("*.ini"))
    assert said == ["maintain: pyRevit engine and Routes host already as RevitMCP needs"]


def test_maintain_never_fails_the_update(workstation, monkeypatch):
    workstation([OWN], [("master", 2024, "IPY342 (342)", False)])

    def broken(_text):
        raise ValueError("garbled section")

    monkeypatch.setattr(prep, "routes_state", broken)
    said = []
    assert prep.maintain(said.append) == 0
    assert said[-1] == "WARNING: maintain stopped: ValueError: garbled section"


def test_maintain_mode_prints_and_appends_to_update_log(workstation, tmp_path, capsys):
    workstation([OWN], [("master", 2024, "IPY342 (342)", False)], revit=True)
    log = tmp_path / "update.log"
    log.write_bytes(b"[2026-11-26 09:00:00] already at 2026.11.01\r\n")
    assert prep.main(["--maintain", "--log", str(log)]) == prep.REVIT_OPEN
    lines = log.read_bytes().decode("ascii").splitlines()
    assert len(lines) == 2 and lines[0].startswith("[2026-11-26 09:00:00]")
    assert re.match(r"^\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\] maintain: Revit is running", lines[1])
    assert "maintain: Revit is running" in capsys.readouterr().out


def test_update_cmd_runs_maintain_before_the_version_check():
    deploy = os.path.join(os.path.dirname(prep.__file__))
    update = open(os.path.join(deploy, "update.cmd"), encoding="ascii").read()
    install = open(os.path.join(deploy, "install.cmd"), encoding="ascii").read()
    call = update.index('prepare_workstation.py" --maintain --log "%LOG%"')
    # After the share check (the script sits on the share), before "already at",
    # so it repeats at every logon even when the version is current.
    assert update.index('if not exist "%SHARE%\\payload\\VERSION"') < call
    assert call < update.index('call :log "already at %REMOTE%"')
    assert "if errorlevel 3 if not errorlevel 4 set \"MCP_REVIT_OPEN=1\"" in update
    assert "if not defined MCP_PREPARED if defined MCP_PYEXE" in update
    # install.cmd's step 1 has just done the same, so its call of update.cmd skips it.
    assert install.index('set "MCP_PREPARED=1"') < install.index('call "%~dp0update.cmd"')
    assert install.index('prepare_workstation.py" --ext') < install.index('set "MCP_PREPARED=1"')


def test_update_starts_one_minute_after_logon_on_both_triggers():
    # Short enough that the engine and Routes host pass usually runs before the
    # user opens Revit; the scheduled task and the Startup shortcut wait alike.
    deploy = os.path.join(os.path.dirname(prep.__file__))
    install = open(os.path.join(deploy, "install.cmd"), encoding="ascii").read()
    update = open(os.path.join(deploy, "update.cmd"), encoding="ascii").read()
    assert "/SC ONLOGON /DELAY 0001:00 " in install and "0005:00" not in install
    assert 'if /i "%~1"=="/delayed" ping -n 61 127.0.0.1' in update  # 60 one-second gaps


def test_port_mode_prints_the_shared_port(workstation, capsys):
    workstation([], [], routes='[routes]\nenabled = true\nhost = "127.0.0.1"\nport = 48885\n')
    assert prep.main(["--port"]) == 0
    assert capsys.readouterr().out.strip() == "48885"


def test_helper_never_switches_routes_on_or_moves_its_port():
    source = open(os.path.join(os.path.dirname(prep.__file__), "prepare_workstation.py"),
                  encoding="utf-8").read()
    assert '"configs"' not in source and "'configs'" not in source


# --------------------------------------------------------------------------- #
# drive letter -> network path
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("path,root,expected", [
    (r"X:\06_RevitMCP_pilot\install\..", r"\srv-dfs\BIM",
     r"\srv-dfs\BIM\06_RevitMCP_pilot\install\.."),
    (r"x:\06_RevitMCP_pilot\install\..", "\\srv-dfs\BIM\\",
     r"\srv-dfs\BIM\06_RevitMCP_pilot\install\.."),
    (r"C:\kits\06_RevitMCP_pilot\install\..", None, r"C:\kits\06_RevitMCP_pilot\install\.."),
])
def test_unc_path_replaces_only_a_mapped_drive_letter(monkeypatch, path, root, expected):
    asked = []
    monkeypatch.setattr(prep, "network_root", lambda drive: asked.append(drive) or root)
    assert prep.unc_path(path) == expected
    assert asked == [path[:2].upper()]


def test_unc_path_leaves_a_network_path_alone(monkeypatch):
    monkeypatch.setattr(prep, "network_root", lambda drive: pytest.fail("asked for " + drive))
    path = r"\srv-dfs\BIM\06_RevitMCP_pilot\install\.."
    assert prep.unc_path(path) == path


@pytest.mark.skipif(os.name != "nt", reason="WNetGetConnectionW is Windows-only")
def test_network_root_of_a_local_drive_is_none():
    assert prep.network_root(os.environ.get("SystemDrive", "C:")) is None


def test_unc_mode_prints_the_translated_path(monkeypatch, capsys):
    monkeypatch.setattr(prep, "network_root", lambda drive: r"\srv-dfs\BIM")
    assert prep.main(["--unc", r"X:\06_RevitMCP_pilot\install\.."]) == 0
    assert capsys.readouterr().out.strip() == r"\srv-dfs\BIM\06_RevitMCP_pilot\install\.."
