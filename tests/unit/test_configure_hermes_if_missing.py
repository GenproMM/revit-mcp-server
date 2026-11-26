# -*- coding: utf-8 -*-
"""configure_hermes.py --if-missing: install.cmd adds OUR Hermes entry only when absent."""

import pytest

from deploy import configure_hermes as ch

UI_ENTRY = (
    "model: gpt\n"
    "mcp_servers:\n"
    "  Revit-MCP:\n"
    "    enabled: true\n"
    '    command: "${APPDATA}\\\\pyRevit-Master\\\\bin\\\\cengines\\\\CPY3123\\\\python.exe"\n'
    "    args:\n"
    '    - "${LOCALAPPDATA}\\\\RevitMCP\\\\current\\\\app\\\\server.py"\n'
)
FOREIGN = (
    "mcp_servers:\n"
    "  revit:\n"
    "    command: cmd\n"
    "    args: [/c, npx, -y, mcp-server-for-revit]\n"
    "  other: {command: x}\n"
    "toolsets: [a]\n"
)


def test_has_our_entry_matches_any_spelling_but_not_comments():
    assert ch.has_our_entry(UI_ENTRY)
    assert ch.has_our_entry("mcp_servers:\n  x:\n    args: [C:/Users/u/AppData/Local/RevitMCP/current/app/server.py]\n")
    assert not ch.has_our_entry("# args: [RevitMCP\\current\\app\\server.py]\n" + FOREIGN)


def test_server_names_lists_direct_children_only():
    assert ch.server_names(FOREIGN) == ["revit", "other"]
    assert ch.server_names("model: x\n") == []


@pytest.fixture
def install(tmp_path, monkeypatch):
    root = tmp_path / "RevitMCP" / "current"
    (root / "app").mkdir(parents=True)
    (root / "app" / "server.py").write_text("")
    python = tmp_path / "python.exe"
    python.write_text("")
    cfg = tmp_path / "hermes" / "config.yaml"
    monkeypatch.setattr(ch, "hermes_is_running", lambda: False)

    def run(*extra):
        return ch.main(["--root", str(root), "--python", str(python), "--config", str(cfg),
                        "--if-missing"] + list(extra))
    return run, cfg


def test_existing_entry_is_left_alone_even_while_hermes_runs(install, monkeypatch):
    run, cfg = install
    cfg.parent.mkdir()
    cfg.write_bytes(UI_ENTRY.encode("utf-8"))
    monkeypatch.setattr(ch, "hermes_is_running", lambda: True)
    assert run() == 0
    assert cfg.read_bytes() == UI_ENTRY.encode("utf-8")
    assert not list(cfg.parent.glob("*.bak.*"))


def test_foreign_revit_entry_is_kept_and_ours_gets_a_spare_name(install):
    run, cfg = install
    cfg.parent.mkdir()
    cfg.write_bytes(FOREIGN.encode("utf-8"))
    assert run("--port", "48885") == 0
    text = cfg.read_text(encoding="utf-8")
    assert text.startswith(FOREIGN.split("toolsets")[0])
    assert "  revitmcp:" in text and 'REVIT_PORT: "48885"' in text
    assert ch.server_names(text) == ["revit", "other", "revitmcp"]
    assert ch.has_our_entry(text) and text.rstrip().endswith("toolsets: [a]")


def test_missing_config_is_created_without_default_port(install):
    run, cfg = install
    assert run("--port", "48884") == 0
    text = cfg.read_text(encoding="utf-8")
    assert "  revit:" in text and "REVIT_PORT" not in text and ch.has_our_entry(text)


def test_client_running_sees_gena_and_hermes_by_image_name():
    gena = '"Gena.exe","4242","Console","1","180 000 K"\r\n'
    others = '"explorer.exe","100","Console","1","90 000 K"\r\n"Revit.exe","200","Console","1","1 K"\r\n'
    assert ch.client_running(others + gena)
    assert ch.client_running('"hermes-agent.exe","7","Console","1","1 K"\r\n')
    assert ch.client_running('"HERMES.EXE","7","Console","1","1 K"\r\n')
    assert not ch.client_running(others)
    # Only the image column counts: a name elsewhere on the line is not a client.
    assert not ch.client_running('"genadmin.exe","8","Gena.exe","1","1 K"\r\n')
    assert not ch.client_running("INFO: No tasks are running which match the specified criteria.\r\n")


def test_hermes_running_blocks_only_a_needed_write(install, monkeypatch):
    run, cfg = install
    cfg.parent.mkdir()
    cfg.write_bytes(FOREIGN.encode("utf-8"))
    monkeypatch.setattr(ch, "hermes_is_running", lambda: True)
    assert run() == 2
    assert cfg.read_bytes() == FOREIGN.encode("utf-8")
