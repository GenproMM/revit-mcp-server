# -*- coding: utf-8 -*-
"""Bring this workstation into the state install.cmd needs, before it installs.

These are the steps START-HERE.txt used to ask a person or an assistant to type.
install.cmd runs this file under pyRevit's bundled CPython, with Revit closed:

    python.exe prepare_workstation.py --ext "<path install.cmd registers>" --pyrevit "<pyrevit.exe>"
    python.exe prepare_workstation.py --port        (prints the shared Routes port)
    python.exe prepare_workstation.py --unc PATH    (mapped drive letter -> network path)
    python.exe prepare_workstation.py --maintain --log "<update.log>"   (update.cmd)

Two passes. The first one only reads and collects every reason to stop. If there
is one, NOTHING is changed and the exit code is 1. The second pass changes, in
this order (the pyRevit CLI rewrites pyRevit_config.ini, so the hand-made edit of
the file comes last, on a fresh read):

  1. Engine. Every Revit 2024+ attachment on IronPython 2.7 -> 342. Under 2.7 the
     extension loads but never reads the shared secret, so every model change is
     refused with 401. Revit 2020-2023 is left alone. An attachment "for all
     users" needs an administrator; without one it is a warning, and the
     computer part of the RevitMCP group policy switches it at the next restart.
  2. Extension paths. Every registered path of an earlier RevitMCP (another
     share, an older kit, or this kit written differently) is forgotten with its
     exact stored spelling: for a network path pyRevit's forget removes only an
     exact match and silently does nothing otherwise. forget also drops foreign
     paths that are unreachable at that moment, so any foreign path that
     vanished is added back.
  3. Routes. A [routes] section without host gets host = "127.0.0.1" (and
     port = 48884 when absent), after a backup. Without host pyRevit listens on
     0.0.0.0, and an empty host is the same thing, so it is replaced. Any other
     host is never changed; Routes is never switched on.

Exit codes: 0 ready, 1 stopped, 2 ready with warnings.

--maintain is update.cmd's pass, at every logon and from the Update RevitMCP
shortcut. It repeats steps 1 and 3 on a PC that is already installed, so a PC set
up by an earlier kit (the 09.17 installer neither switched the engine nor wrote a
host) gets there without install.cmd. It never stops anything: with Revit running
it looks at nothing and exits 3, otherwise it exits 0; every problem is a WARNING
line in update.log and the PC is left as it was.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time

MIN_REVIT_YEAR = 2024
EXTENSION_FOLDER = "revit-mcp-server.extension"
LOOPBACK = "127.0.0.1"
DEFAULT_PORT = 48884
REVIT_OPEN = 3  # --maintain: Revit is running, nothing was looked at

_ROUTES = re.compile(r"(?ms)^\[routes\][ \t]*\r?\n(.*?)(?=^\[|\Z)")
_HOST = re.compile(r"(?im)^[ \t]*host[ \t]*=([^\r\n]*)")
_USEREXT = re.compile(r"(?m)^[ \t]*userextensions[ \t]*=[ \t]*(.*?)[ \t]*\r?$")
_ENGINE = re.compile(r"Engine:\s*(\S+)\s*\((\d+)\)")
_YEAR = re.compile(r'Product:\s*"[^"]*?(20\d\d)')
_PATH = re.compile(r'Path:\s*"([^"]+)"')
_ALL_USERS = re.compile(r"\|\s*AllUsers\s*$")


# --------------------------------------------------------------------------- #
# environment (replaced in unit tests)
# --------------------------------------------------------------------------- #

def run(command):
    """Run a command; return (exit code, combined output text)."""
    try:
        done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              stdin=subprocess.DEVNULL, timeout=120,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "{}: {}".format(type(exc).__name__, exc)
    return done.returncode, done.stdout.decode("utf-8", "replace")


def revit_running():
    code, out = run(["tasklist", "/FI", "IMAGENAME eq Revit.exe", "/FO", "CSV", "/NH"])
    return code == 0 and '"revit.exe"' in out.lower()


def is_admin():
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def find_pyrevit():
    """pyrevit.exe where install.cmd looks for it, in the same order; None if absent."""
    for root, folder in (("APPDATA", "pyRevit-Master"), ("APPDATA", "pyRevit"),
                         ("PROGRAMFILES", "pyRevit-Master"), ("PROGRAMFILES", "pyRevit CLI")):
        base = os.environ.get(root, "")
        path = os.path.join(base, folder, "bin", "pyrevit.exe")
        if base and os.path.isfile(path):
            return path
    return shutil.which("pyrevit")


def network_root(drive):
    """Network path a mapped drive letter stands for ("X:" -> r"\\\\srv-dfs\\BIM"), or None.

    A remembered mapping that is disconnected right now (ERROR_CONNECTION_UNAVAIL)
    still names its network path, which is all that is needed here.
    """
    try:
        import ctypes
        size = ctypes.c_ulong(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        code = ctypes.windll.mpr.WNetGetConnectionW(drive, buffer, ctypes.byref(size))
    except Exception:
        return None
    if code not in (0, 1201):
        return None
    return buffer.value or None


def unc_path(path):
    """path with a mapped drive letter replaced by its network path; others unchanged.

    install.cmd registers the extension and the update task from where it was
    started. Started from X:\\06_RevitMCP_pilot\\install, that would be a drive letter
    that exists only while the drive is mapped, and the group policy, which knows
    the share as \\\\srv-dfs\\..., would not recognise it. Only the letter is
    replaced, so the rest keeps the spelling a start from the network path gives.
    """
    if len(path) >= 2 and path[1] == ":" and path[0].isalpha():
        root = network_root(path[:2].upper())
        if root:
            return root.rstrip("\\") + path[2:]
    return path


def config_path():
    return os.path.join(os.environ.get("APPDATA", ""), "pyRevit", "pyRevit_config.ini")


def local_extension_copy():
    return os.path.join(os.environ.get("APPDATA", ""), "pyRevit", "Extensions", EXTENSION_FOLDER)


def backup_dir():
    return os.path.join(os.environ.get("LOCALAPPDATA", ""), "RevitMCP")


# --------------------------------------------------------------------------- #
# pyRevit_config.ini
# --------------------------------------------------------------------------- #

def read_config(path):
    """Return (raw bytes, text without BOM, had BOM)."""
    with open(path, "rb") as stream:
        raw = stream.read()
    bom = raw.startswith(b"\xef\xbb\xbf")
    return raw, raw[3:].decode("utf-8") if bom else raw.decode("utf-8"), bom


def routes_state(text):
    """Values of the [routes] section, or None when there is no such section."""
    match = _ROUTES.search(text)
    if not match:
        return None
    body = match.group(1)

    def value(key):
        found = re.search(r"(?im)^[ \t]*" + key + r"[ \t]*=[ \t]*(.*?)[ \t]*\r?$", body)
        return found.group(1).strip().strip("\"'") if found else None

    return {"enabled": value("enabled"), "host": value("host"), "port": value("port")}


def routes_problems(state):
    """Reasons to stop. Switching Routes on or moving it is not ours to decide."""
    if state is None:
        return ["pyRevit Routes is off on this PC (pyRevit_config.ini has no [routes] section). "
                "Routes is shared with other extensions; ask the maintainer."]
    problems = []
    if (state["enabled"] or "").lower() != "true":
        problems.append("pyRevit Routes is not enabled (enabled = {}). Routes is shared with other "
                        "extensions; ask the maintainer.".format(state["enabled"]))
    if foreign_host(state):
        problems.append("pyRevit Routes host is {!r}, not {}, so Routes may accept connections from "
                        "the network. It is shared with other extensions and is never changed here; "
                        "ask the maintainer.".format(state["host"], LOOPBACK))
    port = state["port"]
    if port is not None and not (port.isascii() and port.isdecimal() and 1 <= int(port) <= 65535):
        problems.append("pyRevit Routes port {!r} is invalid; ask the maintainer.".format(port))
    return problems


def routes_port(state):
    if state and state["port"] and state["port"].isascii() and state["port"].isdecimal():
        return int(state["port"])
    return DEFAULT_PORT


def foreign_host(state):
    """True when [routes] names a host other than loopback. Empty counts as none."""
    host = (state["host"] or "").strip()
    return bool(host) and host != LOOPBACK


def add_routes_host(text):
    """Return (new text, what changed) or (text, '') when [routes] already has a host.

    An empty host is no host for pyRevit (it listens on 0.0.0.0), so that line is
    replaced in place; any other value is never changed.
    """
    match = _ROUTES.search(text)
    body = match.group(1)
    host = _HOST.search(body)
    if host and host.group(1).strip().strip("\"'").strip():
        return text, ""
    newline = "\r\n" if "\r\n" in text else "\n"
    wanted = 'host = "{}"'.format(LOOPBACK)
    added = wanted
    if host:
        body = body[:host.start()] + wanted + body[host.end():]
        added += " (was empty)"
        prefix = ""
    else:
        prefix = wanted + newline
    if not re.search(r"(?im)^[ \t]*port[ \t]*=", body):
        prefix += "port = {}".format(DEFAULT_PORT) + newline
        added += "; port = {}".format(DEFAULT_PORT)
    return text[:match.start(1)] + prefix + body + text[match.end(1):], added


def write_routes_host(cfg, reason, say):
    """Apply add_routes_host to the file after a backup; True when it was written."""
    raw, text, bom = read_config(cfg)
    new_text, added = add_routes_host(text)
    if not added:
        return False
    os.makedirs(backup_dir(), exist_ok=True)
    backup = os.path.join(backup_dir(), "pyRevit_config.before-{}-{}.ini"
                          .format(reason, time.strftime("%Y%m%d-%H%M%S")))
    with open(backup, "wb") as stream:
        stream.write(raw)
    with open(cfg, "wb") as stream:
        stream.write((b"\xef\xbb\xbf" if bom else b"") + new_text.encode("utf-8"))
    say("routes: added {}; backup {}".format(added, backup))
    return True


def registered_paths(text):
    """userextensions as a list of the exact stored strings. Raises ValueError."""
    match = _USEREXT.search(text)
    if not match or not match.group(1).strip():
        return []
    value = json.loads(match.group(1))
    if not isinstance(value, list):
        raise ValueError("userextensions is not a list")
    return [str(item) for item in value]


def is_ours(path):
    """A path of any RevitMCP kit: on one of our shares, or holding our extension."""
    if "\\06_revitmcp" in path.replace("/", "\\").lower():
        return True
    try:
        return os.path.isdir(os.path.join(path, EXTENSION_FOLDER))
    except (OSError, ValueError):
        return False


def paths_to_forget(paths, own):
    """Every earlier RevitMCP path except the exact string install.cmd registers."""
    return [path for path in paths if path != own and is_ours(path)]


# --------------------------------------------------------------------------- #
# pyRevit engine
# --------------------------------------------------------------------------- #

def parse_attachments(output):
    """One dict per "pyrevit env" attachment line, plus the lines it could not read."""
    rows, unreadable = [], []
    for line in output.splitlines():
        if "Engine:" not in line:
            continue
        engine, year = _ENGINE.search(line), _YEAR.search(line)
        if not engine or not year:
            unreadable.append(line.strip())
            continue
        path = _PATH.search(line)
        rows.append({
            "clone": line.split("|")[0].strip(),
            "year": int(year.group(1)),
            "name": engine.group(1),
            "number": engine.group(2),
            "path": path.group(1) if path else None,
            "all_users": bool(_ALL_USERS.search(line)),
        })
    return rows, unreadable


def label(row):
    return "Revit {} ({} {}{})".format(row["year"], row["name"], row["number"],
                                      ", AllUsers" if row["all_users"] else "")


def engine_problems(rows):
    current = [row for row in rows if row["year"] >= MIN_REVIT_YEAR]
    if not current:
        return ["pyRevit is not attached to Revit {} or newer; RevitMCP has nothing to load "
                "into. Install pyRevit for this Revit first.".format(MIN_REVIT_YEAR)]
    return ["{}: unknown pyRevit engine; expected 342 or 2712. Ask the maintainer."
            .format(label(row)) for row in current
            if row["number"] != "342" and not row["number"].startswith("27")]


def switch_engines(pyrevit, rows, admin, say, warn):
    """Attach IronPython 3 (342) wherever Revit 2024+ still runs 2.7."""
    tried = False
    for row in rows:
        if row["year"] < MIN_REVIT_YEAR or not row["number"].startswith("27"):
            continue
        command = ["attach", row["clone"], "342", str(row["year"])]
        if row["all_users"]:
            command.append("--allusers")
        if row["all_users"] and not admin:
            warn("{} is IronPython 2.7 for all users; an administrator has to run: pyrevit {} "
                 "(the computer part of the RevitMCP group policy does it at the next restart). "
                 "Until then model changes are refused with 401.".format(label(row), " ".join(command)))
            continue
        if row["clone"].startswith("Unnamed-"):
            # attach accepts only a clone registered for the running account.
            if not row["path"]:
                warn("{}: clone {} has no Path in pyrevit env; engine not switched"
                     .format(label(row), row["clone"]))
                continue
            name = "RevitMCP-" + row["clone"][len("Unnamed-"):]
            code, out = run([pyrevit, "clones", "add", name, row["path"]])
            if code != 0:
                warn("pyrevit clones add {} failed (exit {}): {}".format(name, code, out.strip()))
                continue
            command[1] = name
        code, out = run([pyrevit] + command)
        tried = True
        if code != 0:
            warn("pyrevit {} failed (exit {}): {}".format(" ".join(command), code, out.strip()))
        else:
            say("engine: {} -> pyrevit {}".format(label(row), " ".join(command)))
    if not tried:
        return
    code, out = run([pyrevit, "env"])
    left = [row for row in parse_attachments(out)[0] if row["year"] >= MIN_REVIT_YEAR
            and row["number"].startswith("27") and not (row["all_users"] and not admin)]
    if code != 0 or left:
        warn("still IronPython 2.7 for {}; model changes will be refused with 401"
             .format(", ".join(label(row) for row in left) or "an unknown attachment"))


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def prepare(own_ext, pyrevit, say=print):
    stops, warnings = [], []

    def warn(message):
        warnings.append(message)
        say("WARNING: " + message)

    cfg = config_path()
    if revit_running():
        stops.append("Revit is running. Save your work, close EVERY Revit window and run "
                     "install.cmd again.")
    if not os.path.isfile(cfg):
        stops.append("{} not found. Start Revit with pyRevit once, close it, and run install.cmd "
                     "again.".format(cfg))
        text = None
    else:
        text = read_config(cfg)[1]
        stops.extend(routes_problems(routes_state(text)))
    if os.path.isdir(local_extension_copy()):
        stops.append("{} exists: a local copy of our extension would load beside the shared one. "
                     "Nothing is removed automatically; ask the maintainer.".format(local_extension_copy()))
    code, out = run([pyrevit, "env"])
    rows = []
    if code != 0:
        stops.append("pyrevit env failed (exit {}): {}".format(code, out.strip()))
    else:
        rows, unreadable = parse_attachments(out)
        stops.extend(engine_problems(rows))
        for line in unreadable:
            say("engine: cannot read line, skipped: " + line)
    forget = []
    if text is not None:
        try:
            forget = paths_to_forget(registered_paths(text), own_ext)
        except ValueError as exc:
            stops.append("cannot read userextensions in pyRevit_config.ini: {}".format(exc))

    if stops:
        for message in stops:
            say("STOP: " + message)
        say("Nothing was changed on this PC.")
        return 1

    switch_engines(pyrevit, rows, is_admin(), say, warn)

    if forget:
        before = registered_paths(read_config(cfg)[1])
        for path in forget:
            code, out = run([pyrevit, "extensions", "paths", "forget", path])
            say("extension: earlier RevitMCP path {} -> forget, exit {}".format(path, code))
        after = registered_paths(read_config(cfg)[1])
        left = [path for path in forget if path in after]
        if left:
            say("STOP: pyRevit did not unregister {}. Two RevitMCP copies would load; "
                "do not edit pyRevit_config.ini by hand. Ask the maintainer.".format("; ".join(left)))
            return 1
        for path in before:
            if path not in forget and path not in after:
                code, out = run([pyrevit, "extensions", "paths", "add", path])
                if code == 0:
                    say("extension: foreign path {} was dropped by pyRevit; added back".format(path))
                else:
                    warn("pyRevit dropped the foreign extension path {} and it could not be added "
                         "back (exit {}); add it again when that folder is reachable".format(path, code))

    write_routes_host(cfg, "install", say)
    return 2 if warnings else 0


def maintain(say=print):
    """update.cmd's pass: steps 1 and 3 of prepare() on an installed PC, never a stop.

    Returns REVIT_OPEN when Revit is running (nothing is looked at, so a running
    Revit never sees its engine or its Routes settings change underneath it), else 0.
    """
    if revit_running():
        say("maintain: Revit is running, so the pyRevit engine and the Routes host were not "
            "checked. Close every Revit window and run Update RevitMCP again.")
        return REVIT_OPEN
    notes = []

    def note(message):
        notes.append(message)
        say(message)

    def warn(message):
        note("WARNING: " + message)

    try:
        cfg = config_path()
        if not os.path.isfile(cfg):
            say("maintain: {} not found; nothing to check".format(cfg))
            return 0
        pyrevit = find_pyrevit()
        if not pyrevit:
            warn("pyrevit.exe not found; the pyRevit engine was not checked")
        else:
            code, out = run([pyrevit, "env"])
            if code != 0:
                warn("pyrevit env failed (exit {}), the pyRevit engine was not checked: {}"
                     .format(code, out.strip()))
            else:
                rows, unreadable = parse_attachments(out)
                for line in unreadable:
                    note("engine: cannot read line, skipped: " + line)
                for message in engine_problems(rows):
                    warn(message)
                switch_engines(pyrevit, rows, is_admin(), note, warn)
        # The pyRevit CLI rewrites pyRevit_config.ini, so the hand edit reads it afresh, last.
        state = routes_state(read_config(cfg)[1])
        for message in routes_problems(state):
            warn(message)
        if state is not None and not foreign_host(state):
            write_routes_host(cfg, "update", note)
    except Exception as exc:  # this pass must never fail the update itself
        warn("maintain stopped: {}: {}".format(type(exc).__name__, exc))
        return 0
    if not notes:
        say("maintain: pyRevit engine and Routes host already as RevitMCP needs")
    return 0


def update_log(path):
    """say() for --maintain: print the line and append it to update.log as update.cmd's :log does."""
    def say(message):
        try:
            print(message)
            sys.stdout.flush()
        except (OSError, UnicodeError):
            pass
        if not path:
            return
        try:
            # ASCII with escapes: cmd writes this file in the OEM code page, so a
            # non-ASCII profile path in a backup name must not add a second encoding.
            with open(path, "a", encoding="ascii", errors="backslashreplace") as stream:
                stream.write("[{}] {}\n".format(time.strftime("%Y-%m-%d %H:%M:%S"), message))
        except OSError:
            pass
    return say


def main(argv):
    parser = argparse.ArgumentParser(description="Prepare this PC for install.cmd.")
    parser.add_argument("--ext", help="extension path exactly as install.cmd registers it")
    parser.add_argument("--pyrevit", help="pyrevit.exe")
    parser.add_argument("--port", action="store_true", help="print the shared Routes port and exit")
    parser.add_argument("--unc", metavar="PATH",
                        help="print PATH with a mapped drive letter replaced by its network path")
    parser.add_argument("--maintain", action="store_true",
                        help="update.cmd: switch the engine and add the Routes host on an installed PC")
    parser.add_argument("--log", help="with --maintain: also append every line to this file")
    args = parser.parse_args(argv)
    if args.maintain:
        return maintain(update_log(args.log))
    if args.unc is not None:
        print(unc_path(args.unc))
        return 0
    if args.port:
        state = routes_state(read_config(config_path())[1]) if os.path.isfile(config_path()) else None
        print(routes_port(state))
        return 0
    if not args.ext or not args.pyrevit:
        parser.error("--ext and --pyrevit are required")

    def say(message):
        print("       " + message)
        sys.stdout.flush()

    return prepare(args.ext, args.pyrevit, say)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
