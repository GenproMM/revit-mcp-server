#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Idempotently register the Revit MCP server in the user's Hermes Agent config.

Runs on the WORKSTATION, executed by pyRevit's own bundled CPython:

    python.exe configure_hermes.py --root <install root> --python <that python.exe>

This edits a file the user owns and may have hand-written, so the strategy is
deliberately conservative:

  * PyYAML is NOT used. It drops comments, reorders keys (``sort_keys=True``),
    and is YAML 1.1 -- where a bare ``on`` / ``no`` / ``y`` anywhere in the file
    silently becomes a boolean and ``22:30`` becomes an integer.
  * ruamel.yaml is used ONLY to validate, never to re-emit.
  * The actual write is a text splice between sentinel comments, so every byte
    outside our managed block is preserved exactly.
  * If the user already has an ``mcp_servers`` entry with our name outside the
    sentinels, we refuse to touch it and print the block for a manual merge.

This module is deploy-only. Nothing the stdio server imports may import it --
it prints to stdout, which would corrupt the MCP protocol stream.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time

# ruamel.yaml ships beside this script in install-libs\. It has to be put on
# sys.path here rather than via PYTHONPATH: pyRevit's embeddable CPython has a
# python3XX._pth next to it, which makes the interpreter ignore PYTHONPATH.
sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "install-libs")
)

BEGIN = "# >>> RevitMCP managed block -- do not edit by hand >>>"
END = "# <<< RevitMCP managed block <<<"

DEFAULT_NAME = "revit"


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def die(msg: str, code: int = 1) -> "None":
    sys.stderr.write("ERROR: {}\n".format(msg))
    raise SystemExit(code)


def hermes_config_path() -> str:
    """Resolve the config.yaml Hermes actually reads.

    Mirrors the agent's own hermes_constants.py: HERMES_HOME wins, and the
    fallback is platform-native -- %LOCALAPPDATA%\\hermes on Windows,
    ~/.hermes everywhere else.

    ``~/.hermes`` is NOT a Windows fallback, which is the whole reason this
    function exists. Hardcoding it wrote a file the agent never reads on every
    machine in the fleet: the installer reported success and Hermes showed no
    Revit tools, with nothing in either place pointing at the mismatch.
    """
    home = os.environ.get("HERMES_HOME", "").strip()
    if not home:
        if sys.platform == "win32":
            base = os.environ.get("LOCALAPPDATA", "").strip()
            if not base:
                base = os.path.join(os.path.expanduser("~"), "AppData", "Local")
            home = os.path.join(base, "hermes")
        else:
            home = os.path.join(os.path.expanduser("~"), ".hermes")
    return os.path.join(os.path.expanduser(home), "config.yaml")


def client_running(tasklist_csv: str) -> bool:
    """True if a ``tasklist /FO CSV /NH`` listing has Gena or Hermes running.

    Users run Hermes Agent as Gena, %LOCALAPPDATA%\\Programs\\Gena\\Gena.exe, whose
    image name does not contain "hermes"; any image named like hermes still counts.
    Only the image name column is read.
    """
    for line in tasklist_csv.splitlines():
        image = line.split(",", 1)[0].strip().strip('"').lower()
        if image == "gena.exe" or "hermes" in image:
            return True
    return False


def hermes_is_running() -> bool:
    """True if Gena (Hermes Agent) is running.

    Hermes reads config.yaml at startup and may write it back from its own
    settings UI, which would clobber whatever we splice in.
    """
    try:
        out = subprocess.check_output(
            ["tasklist", "/FO", "CSV", "/NH"],
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        return False  # can't tell -- don't block the install on it
    return client_running(out.decode("utf-8", "replace"))


def read_text(path: str) -> "tuple[str, str, bool]":
    """Return (text, newline, had_bom), preserving the file's own conventions."""
    with open(path, "rb") as fh:
        raw = fh.read()
    had_bom = raw.startswith(b"\xef\xbb\xbf")
    if had_bom:
        raw = raw[3:]
    text = raw.decode("utf-8")
    newline = "\r\n" if text.count("\r\n") >= text.count("\n") - text.count("\r\n") else "\n"
    if "\r\n" not in text:
        newline = "\n"
    return text.replace("\r\n", "\n"), newline, had_bom


def write_text_atomic(path: str, text: str, newline: str, bom: bool) -> None:
    payload = text.replace("\n", newline).encode("utf-8")
    if bom:
        payload = b"\xef\xbb\xbf" + payload
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)  # atomic on NTFS within a volume


def validate(text: str, name: str, require_absent: bool) -> "str | None":
    """Parse with ruamel; return an error string, or None if the doc is usable."""
    try:
        from ruamel.yaml import YAML
        from ruamel.yaml.error import YAMLError
    except ImportError:
        return None  # validation unavailable; the splice is still safe

    yaml = YAML()
    try:
        doc = yaml.load(text)
    except YAMLError as exc:
        return "config.yaml does not parse as YAML: {}".format(exc)

    if doc is None:
        return None
    if not hasattr(doc, "get"):
        return "config.yaml top level is not a mapping"

    servers = doc.get("mcp_servers")
    if servers is None:
        return None
    if not hasattr(servers, "get"):
        return "'mcp_servers' exists but is not a mapping"
    if require_absent and name in servers:
        return (
            "'mcp_servers.{}' already exists outside the managed block".format(name)
        )
    return None


# --------------------------------------------------------------------------- #
# block construction
# --------------------------------------------------------------------------- #

def yq(value: str) -> str:
    """Double-quoted YAML scalar. Backslashes must be escaped inside them."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


OUR_ENTRY = "revitmcp\\current\\app\\server.py"
FALLBACK_NAMES = ("revitmcp", "genpro-revit")
DEFAULT_PORT = 48884


def _normalized(text: str) -> str:
    return text.replace("/", "\\").replace("\\\\", "\\").lower()


def has_our_entry(text: str) -> bool:
    """True if any uncommented line points at OUR server.py, under any entry name.

    An entry made by hand in the Hermes UI may use ${LOCALAPPDATA}, a full path,
    doubled backslashes or another name; all of them end in the same tail.
    """
    return any(OUR_ENTRY in _normalized(line) for line in text.split("\n")
               if not line.lstrip().startswith("#"))


def server_names(text: str) -> "list[str]":
    """Names of the entries directly under mcp_servers (text level, no YAML needed)."""
    lines = text.split("\n")
    idx = find_mcp_servers(lines)
    if idx == -1:
        return []
    indent = detect_indent(lines, idx)
    names = []
    for line in lines[idx + 1:region_end(lines, idx)]:
        if not line.startswith(indent) or line[len(indent):len(indent) + 1] in (" ", "\t", "#", ""):
            continue
        found = re.match(r"""\s*(?:"([^"]+)"|'([^']+)'|([^:#\s][^:#]*?))\s*:""", line)
        if found:
            names.append(next(group for group in found.groups() if group))
    return names


def build_block(name: str, python_exe: str, entry_py: str, indent: str, port: "int | None" = None) -> str:
    i1 = indent
    i2 = indent * 2
    i3 = indent * 3
    lines = [
        i1 + BEGIN,
        i1 + "{}:".format(name),
        i2 + "command: {}".format(yq(python_exe)),
        i2 + "args: [{}]".format(yq(entry_py)),
        # start_revit blocks while Revit cold-starts and pyRevit loads -- 60-180 s
        # normally, longer with a large central model. The default per-call
        # timeout would cut that off mid-launch.
        i2 + "timeout: 600",
        i2 + "env:",
        # Routes binds 127.0.0.1 (IPv4 only). main.py defaults REVIT_HOST to
        # "localhost", which resolves to ::1 first on an IPv6-enabled image --
        # costing a failed connect on every single call.
        i3 + 'REVIT_HOST: "127.0.0.1"',
        # No PYTHONHOME/PYTHONPATH here. The interpreter is pyRevit's embeddable
        # CPython: it ships a python3XX._pth, which disables site and makes it
        # ignore PYTHONPATH outright, and setting PYTHONHOME would break its
        # zip-based stdlib. server.py injects sys.path itself instead.
        i3 + 'PYTHONUTF8: "1"',
        i3 + 'PYTHONIOENCODING: "utf-8"',
    ]
    # Only a non-default shared Routes port needs saying; the server defaults to 48884.
    if port and port != DEFAULT_PORT:
        lines.append(i3 + 'REVIT_PORT: "{}"'.format(int(port)))
    lines.append(i1 + END)
    return "\n".join(lines)


def detect_indent(lines: "list[str]", start: int) -> str:
    """Indent used by the children of the mcp_servers: line at index `start`."""
    for line in lines[start + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        lead = len(line) - len(line.lstrip())
        if lead == 0:
            break
        return " " * lead
    return "  "


def find_mcp_servers(lines: "list[str]") -> int:
    for idx, line in enumerate(lines):
        if re.match(r"^mcp_servers\s*:", line):
            return idx
    return -1


def region_end(lines: "list[str]", start: int) -> int:
    """Index one past the last line belonging to the mcp_servers block."""
    end = len(lines)
    for idx in range(start + 1, len(lines)):
        line = lines[idx]
        if not line.strip():
            continue
        if len(line) - len(line.lstrip()) == 0:
            end = idx
            break
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return end


def splice(text: str, name: str, python_exe: str, entry_py: str,
           port: "int | None" = None) -> "tuple[str, str]":
    """Return (new_text, what_happened). Raises RuntimeError if a manual merge is needed."""
    lines = text.split("\n")

    # 1. Existing managed block -> replace it in place.
    b = next((i for i, l in enumerate(lines) if l.strip() == BEGIN), -1)
    e = next((i for i, l in enumerate(lines) if l.strip() == END), -1)
    if b != -1 and e != -1 and e > b:
        indent = " " * (len(lines[b]) - len(lines[b].lstrip())) or "  "
        block = build_block(name, python_exe, entry_py, indent, port)
        return "\n".join(lines[:b] + block.split("\n") + lines[e + 1:]), "updated"
    if (b == -1) != (e == -1):
        raise RuntimeError(
            "found only one of the two managed-block sentinels -- the block was "
            "edited by hand; remove it entirely and re-run"
        )

    # 2. No managed block. Find or create the mcp_servers mapping.
    idx = find_mcp_servers(lines)
    if idx == -1:
        err = validate(text, name, require_absent=True)
        if err:
            raise RuntimeError(err)
        block = build_block(name, python_exe, entry_py, "  ", port)
        prefix = lines[:]
        while prefix and not prefix[-1].strip():
            prefix.pop()
        tail = ["", "mcp_servers:"] + block.split("\n") + [""]
        return "\n".join(prefix + tail), "created mcp_servers"

    inline = re.sub(r"^mcp_servers\s*:", "", lines[idx]).strip()
    if inline and not inline.startswith("#"):
        if inline in ("{}", "{ }"):
            lines[idx] = "mcp_servers:"
        else:
            raise RuntimeError(
                "'mcp_servers' is written inline as {!r}; cannot splice safely".format(inline)
            )

    err = validate("\n".join(lines), name, require_absent=True)
    if err:
        raise RuntimeError(err)

    indent = detect_indent(lines, idx)
    block = build_block(name, python_exe, entry_py, indent, port)
    end = region_end(lines, idx)
    return "\n".join(lines[:end] + block.split("\n") + lines[end:]), "added"


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def main(argv: "list[str]") -> int:
    ap = argparse.ArgumentParser(description="Register the Revit MCP server with Hermes Agent.")
    ap.add_argument("--root", required=True,
                    help=r"Install root, e.g. %%LOCALAPPDATA%%\RevitMCP\current")
    ap.add_argument("--config", default=None,
                    # argparse %-expands help strings, so a literal percent
                    # has to be doubled or add_argument raises at parser build.
                    help="Path to Hermes config.yaml (default: %%HERMES_HOME%%, "
                         "else %%LOCALAPPDATA%%\\hermes on Windows)")
    ap.add_argument("--python", required=True,
                    help=r"Interpreter Hermes should launch -- pyRevit's bundled "
                         r"CPython at bin\cengines\CPY*\python.exe")
    ap.add_argument("--name", default=DEFAULT_NAME, help="MCP server name (default: revit)")
    ap.add_argument("--print-only", action="store_true",
                    help="Print the block and exit without writing anything")
    ap.add_argument("--if-missing", action="store_true",
                    help="Installer mode: change nothing when any entry already starts OUR "
                         "server.py; if the name is taken by another server, use a spare name")
    ap.add_argument("--port", type=int, default=None,
                    help="Shared pyRevit Routes port; written as REVIT_PORT only when not 48884")
    ap.add_argument("--libs", default=None,
                    help=r"Folder holding ruamel.yaml (payload install-libs\) when this script "
                         r"runs from somewhere else")
    args = ap.parse_args(argv)
    if args.libs:
        sys.path.insert(0, os.path.abspath(args.libs))

    root = os.path.abspath(args.root)
    python_exe = os.path.abspath(args.python)
    # server.py, not main.py: it injects libs\ onto sys.path first, which the
    # embeddable interpreter cannot be told to do any other way.
    entry_py = os.path.join(root, "app", "server.py")

    for label, path in (("interpreter", python_exe), ("server entry point", entry_py)):
        if not os.path.isfile(path):
            die("{} not found: {}\nRun the payload copy step first.".format(label, path))

    cfg = args.config or hermes_config_path()
    cfg = os.path.abspath(cfg)

    name = args.name
    if args.if_missing and os.path.isfile(cfg):
        current = read_text(cfg)[0]
        if has_our_entry(current):
            print("Hermes already has an entry for our server in {}; not changed.".format(cfg))
            return 0
        taken = [item.lower() for item in server_names(current)]
        if name.lower() in taken:
            # Never replace another project's entry (e.g. a foreign "Revit" server).
            spare = [item for item in FALLBACK_NAMES if item not in taken]
            if not spare:
                sys.stderr.write("\nHermes already has entries named {}; add ours by hand.\n"
                                 .format(", ".join([name] + list(FALLBACK_NAMES))))
                return 3
            print("The name '{}' belongs to another MCP server; ours is added as '{}'."
                  .format(name, spare[0]))
            name = spare[0]

    block_preview = build_block(name, python_exe, entry_py, "  ", args.port)

    if args.print_only:
        # The target path is half the answer when diagnosing "Hermes shows no
        # Revit tools": the block can be perfect and still land in a file the
        # agent does not read.
        print("# target: {}".format(cfg))
        print("mcp_servers:")
        print(block_preview)
        return 0

    if hermes_is_running():
        sys.stderr.write(
            "\nGena (Hermes Agent) is running. It read config.yaml at startup and may write it\n"
            "back from its own settings UI, which would discard this change.\n"
            "Close Gena (Gena.exe) and re-run this installer, or paste the block below by hand:\n\n"
            "mcp_servers:\n" + block_preview + "\n\n"
        )
        return 2

    if not os.path.isfile(cfg):
        os.makedirs(os.path.dirname(cfg), exist_ok=True)
        body = "mcp_servers:\n" + block_preview + "\n"
        write_text_atomic(cfg, body, "\r\n", False)
        print("Created {}".format(cfg))
        return 0

    text, newline, bom = read_text(cfg)
    try:
        new_text, action = splice(text, name, python_exe, entry_py, args.port)
    except RuntimeError as exc:
        sys.stderr.write(
            "\nRefusing to modify {}:\n  {}\n\n"
            "Nothing was changed. Merge this block under 'mcp_servers:' by hand:\n\n"
            "{}\n\n".format(cfg, exc, block_preview)
        )
        return 3

    if new_text == text:
        print("{} already up to date.".format(cfg))
        return 0

    backup = "{}.bak.{}".format(cfg, time.strftime("%Y%m%d-%H%M%S"))
    write_text_atomic(backup, text, newline, bom)
    write_text_atomic(cfg, new_text, newline, bom)

    # Re-read and re-validate what we actually wrote; roll back on any doubt.
    verify, _, _ = read_text(cfg)
    err = validate(verify, name, require_absent=False)
    if err:
        write_text_atomic(cfg, text, newline, bom)
        die("post-write validation failed ({}); restored from {}".format(err, backup))

    print("{} {} (backup: {})".format(cfg, action, os.path.basename(backup)))
    print("Run /reload-mcp in Gena, or restart it, to pick up the change.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
