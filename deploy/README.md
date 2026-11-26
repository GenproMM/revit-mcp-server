# Corporate deployment (closed network)

How this repository is delivered to a department that has no internet access on
its workstations, only an SMB share and a per-user pyRevit install.

## Why the MCP server cannot live on the server

`revit_mcp/` is a set of pyRevit Routes handlers running **inside the Revit
process**, serving `127.0.0.1:48884`. `bridge.py` fixes `BASE_URL` once at import
from `REVIT_HOST` and `REVIT_PORT`, so one server process serves exactly one
Revit instance on one workstation. Pointing a central instance at users' machines would need
per-request host routing, Routes bound to `0.0.0.0` everywhere, and an auth
layer on both hops — while `/execute_code/` is unauthenticated arbitrary
IronPython with full `doc`/`DB`/`clr` access.

Both halves therefore run on the workstation. **The server is a distribution
and update point, not a runtime.**

## Coexistence with another MCP

Our extension folder remains `revit-mcp-server.extension`. Its API namespace is
`genpro_revit_mcp`; `startup.py` explicitly loads the adjacent `revit_mcp/`
source directory as the Python package `genpro_revit_mcp`. Relative imports stay
inside that owned package. Neither `sys.modules["revit_mcp"]` nor another
extension's files or routes are replaced. The bridge never falls back to
`/revit_mcp/` when our API is absent.

`install.cmd` does not retire or disable other extensions, forget their search
paths, change shared Routes settings, switch pyRevit attachments or overwrite
Hermes entries. A read-only settings check requires enabled Routes on
`127.0.0.1` and reports the existing port for OUR `REVIT_PORT`. Missing or unsafe
settings stop installation for an operator decision. A same-name local copy
also stops installation for explicit path review.

This is namespace isolation, **not dispatcher isolation**. Both MCPs still use
pyRevit's shared dispatcher. Validate them sequentially, preserving the foreign
status response before/after; never infer concurrent-request safety from two
working status URLs. Full live coexistence acceptance is separate from offline
tests. Both the extension and CPython payload must be updated together for this
namespace migration; keep the foreign MCP unchanged.

## Layout

```
<MCP_SHARE_ROOT>\                  (read-only for users)
├─ revit-mcp-server\               git working copy — yours only, in NO search path
├─ inbox\                          contributed tool packages
├─ contrib-kit\                    revitmcp-contrib-kit.zip for tool developers
├─ ext\revit-mcp-server.extension\ published, pruned; pyRevit loads this over UNC
├─ ext-staging\                    next extension while it is built and gated; never register with pyRevit
├─ ext-previous\                   one prior extension for rollback; never register with pyRevit
├─ ext-rejected\                   extension displaced by a rollback; never register with pyRevit
├─ _build\operator_policy.toml     optional fleet operator policy, beside bridge_secret
├─ payload\                        mirrored to workstations
│   ├─ VERSION                     written LAST by build-payload.cmd
│   ├─ ENGINE                      pyRevit CPython the wheels were built for
│   ├─ app\                        main.py, bridge.py, tools\, server.py, libs\, gate.py, warm.py
│   │   └─ policy_source            staged path to operator_policy.toml
│   ├─ install-libs\               ruamel.yaml, for the installer only
│   └─ configure_hermes.py
└─ install\  install.cmd, update.cmd, find-python.cmd

WORKSTATION (user profile only — no admin, no UAC)
├─ %LOCALAPPDATA%\RevitMCP\versions\<VERSION>\
├─ %LOCALAPPDATA%\RevitMCP\current  ──junction──> versions\<VERSION>
├─ %HERMES_HOME%\config.yaml               managed block under mcp_servers
│    (defaults to %LOCALAPPDATA%\hermes on Windows -- NOT ~\.hermes)
├─ %APPDATA%\pyRevit\pyRevit_config.ini    written ONLY via pyrevit.exe
└─ update trigger at logon                 scheduled task, else Startup folder
```

`MCP_SHARE_ROOT` is set in `config.cmd`; on the reference fleet it is
`\\srv-dfs\BIM\06_RevitMCP`. The working copy may live
anywhere — `publish-extension.cmd` and `build-payload.cmd` derive the repo root
relative to themselves (`%~dp0..`), so a local disk works just as well. Keeping
it beside the published copies is convenience, not a requirement.

`ext\`, `ext-staging\`, `ext-previous\`, `ext-rejected\`, `install\` and
`payload\` are created by the publish scripts; do not create them by hand. Only
`ext\` is in pyRevit's search path: never register any staging, previous or
rejected folder with pyRevit.

**The payload is staged in `%TEMP%` on the build host, not on the share.** The
acceptance gate spawns the server out of the staging directory, and over SMB that
measures the share's round-trip latency for ~1000 module files rather than cold
start — 2.30 s from the share against 0.91 s from local disk on the same commit,
against a 2.0 s limit. Workstations mirror the payload to `%LOCALAPPDATA%` and
run it from there, so local staging is what the gate ought to be measuring
anyway. Override with `MCP_BUILD_DIR` if `%TEMP%` is unsuitable; a leftover
`payload.build\` on the share is a relic of an older build.

**First-time setup and pilot rollout: follow [SETUP-RUNBOOK.md](SETUP-RUNBOOK.md).**
**Cutting a release (tag, pilot share, pilot acceptance, promotion, rollback): [RELEASE-RUNBOOK.md](RELEASE-RUNBOOK.md).**

## The interpreter: pyRevit's, not ours

We ship no Python. pyRevit is a hard prerequisite for every user, and it
installs an embeddable CPython at `bin\cengines\CPY<version>\python.exe`
(3.12.3 on the reference machine). Reusing it drops ~67 MB from the payload and,
more importantly, keeps an unsigned `python.exe` out of the user profile
entirely — which is exactly what AppLocker/WDAC default rules block.

**The engine folder is named differently across pyRevit generations, and the
minimum version is 3.11.** pyRevit 4.8 puts its interpreter in `bin\engines\`
without the leading `c` and bundles CPython **3.8**, which is below the `>=3.11`
of `pyproject.toml` and cannot run the payload at all. pyRevit 5.x and 6.5.3
both use `bin\cengines\CPY3123` (CPython 3.12).

| pyRevit | path | CPython | supported |
|---|---|---|---|
| 4.8 | `bin\engines\CPY385\python.exe` | 3.8 | no — upgrade pyRevit |
| 5.x | `bin\cengines\CPY3123\python.exe` | 3.12 | yes |
| 6.5.3 | `bin\cengines\CPY3123\python.exe` | 3.12 | yes |

`find-python.cmd` probes both layouts (`cengines\` first, so a machine carrying
both lands on the supported one), then asks the interpreter its own version and
exports `MCP_ENGINE_OK`. `install.cmd` refuses a too-old engine up front with
the version it found, rather than letting the install proceed to `warm.py` and
fail there on an opaque `ImportError`.

Two consequences follow from it being the *embeddable* distribution, and both
are load-bearing:

- It ships a `python312._pth`, so `site` is disabled and **`PYTHONPATH` is
  ignored outright**. Dependencies cannot be injected by environment variable.
  `app\server.py` — the entry point Hermes launches — puts `app\libs` on
  `sys.path` itself and then hands over to `main.py`. `configure_hermes.py`
  does the same for its own `install-libs\`.
- Editing pyRevit's `._pth` instead would be worse: that file is shared with
  pyRevit's in-Revit CPython engine and is overwritten on every pyRevit update.

The trade-off is an ABI pin: the wheels under `app\libs` are built for one
CPython minor version. `build-payload.cmd` records which engine it targeted in
`payload\ENGINE`; `update.cmd` warns on a mismatch and `install.cmd` fails with
a clear message. **A pyRevit update that changes the CPython engine means
re-running `build-payload.cmd`** — that is the one maintenance obligation this
choice creates.

## Releasing

On the build server (Windows x64, PyPI or an internal mirror, **and pyRevit
installed** so the wheels match the fleet's interpreter):

```bat
chcp 65001
pushd "\\srv-dfs\BIM\RevitMCP\src\revit-mcp-server"
git pull

deploy\publish-extension.cmd     :: Revit half  -> live at each user's next Revit restart
deploy\build-payload.cmd         :: CPython half -> live at each user's next logon
popd
```

`chcp 65001` first, in that same cmd session — see "A mis-decoded share root publishes
into a twin tree" below. `pushd`, not `cd`: cmd cannot hold a UNC path as its working
directory.

Run whichever half you changed; running both is harmless. Neither requires any
action from users. Extension publication is staged through `ext-staging` and keeps
one prior copy in `ext-previous`; the R3 payload-first order, scanner, pilot
rehearsal, user messages and fingerprint check are in [RELEASE-RUNBOOK.md](RELEASE-RUNBOOK.md)
section 6.3.

`build-payload.cmd` refuses to publish unless the bundled runtime imports
cleanly and `tests/test_init_latency.py` passes under the **bundled**
interpreter. `publish-extension.cmd` refuses to publish unless
`extension.json` has `default_enabled: "True"` and `builtin: "False"`.

## First-time install (per user)

The user double-clicks `\\srv-dfs\BIM\06_RevitMCP\install\install.cmd`, checks
its output, fully restarts Revit at an agreed time, and registers OUR MCP through
Hermes UI following USER-GUIDE.md. Never replace a foreign MCP entry.

It copies the payload, verifies the interpreter, reads shared Routes settings,
registers/enables only our extension through `pyrevit.exe`, and attempts update
scheduling and Start Menu shortcuts without bypassing PowerShell policy. Hermes
configuration remains manual. No shared runtime or Routes setting is changed.

**The document to hand users is [USER-GUIDE.md](USER-GUIDE.md)** (Russian):
install, update, the Hermes MCP block including a manual merge, and a symptom
table. Nothing in it requires admin rights or share write access.

## The update trigger

`install.cmd` tries `schtasks /Create` first — a scheduled task is the better
trigger because it can wait for the network. **On a locked-down workstation
this is denied without admin**, in the root task folder *and* in a subfolder,
even at `/RL LIMITED`. Verified on the reference machine: access denied for
`schtasks /Create` and for `Register-ScheduledTask` alike.

So the installer falls back to a shortcut in the per-user Startup folder
(`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup`), which needs no
special rights. It launches minimised and runs `update.cmd /delayed`, which
waits ~1 minute (as the scheduled task's own logon delay) so the update does not contend with everything else starting
at logon and the network has time to come up.

Either way `update.cmd` exits silently and changes nothing when the share is
unreachable, so a laptop off the network simply updates at its next logon on
site. The installer removes the Startup shortcut if a scheduled task was
created, so the update never runs twice.

## Things that will bite you

**`extension.json` flags are load-bearing.** With `default_enabled: "False"`,
pyRevit writes `disabled = true` the first time it sees the extension on a
clean machine and it never loads — no error, no diagnostic. `builtin: "True"`
additionally sets `private_repo` and routes updates through the private-repo
path. `publish-extension.cmd` blocks on both.

**Never edit `pyRevit_config.ini` by hand.** pyRevit rewrites it on every Revit
start (`upgrade_user_config` then `save_changes`); `userextensions` is a JSON
array inside a TOML-ish file. A hand-appended line gets reformatted or dropped,
and a malformed value can wedge config loading for every extension. Use
`pyrevit extensions paths add`.

**The extension folder name is a contract.** pyRevit keys its config section by
the folder name. Renaming creates a fresh section that re-reads
`default_enabled`. Keep `revit-mcp-server.extension` forever.

**`rmdir /s` and `robocopy /MIR` traverse junctions transparently.** That is how
a version store gets wiped by accident. `update.cmd` releases the junction with
`rmdir` and no `/s`, and passes `/XJ` to every robocopy.

**Never point Hermes at a `.cmd` wrapper.** A batch file missing `@echo off`
echoes commands to stdout and corrupts the first JSON-RPC frame. Environment
goes in the `env:` block; Hermes runs `python.exe` directly.

**`REVIT_HOST` is pinned to `127.0.0.1`, not `localhost`.** Routes binds IPv4
only; on an IPv6-enabled image `localhost` resolves `::1` first and every call
eats a failed connect.

**`REVIT_PORT` is a deployment knob.** Default 48884. Set it to the existing
shared Routes port during manual registration of OUR entry; do not repurpose a
foreign `revit` entry. Engineers share the provisioned entry and do not add or
copy entries for multiple Revit processes. The legacy `configure_hermes.py`
helper is not invoked by the installer: it must not overwrite a foreign entry. An invalid value makes `server.py`
exit 2 with the reason on stderr (visible in the Hermes MCP log). Reaching a
second Revit per call is a later phase.
Overlapping sessions against one Revit can still cross-wire until d27-c lands.
Each assistant session runs its own server process and the lock is per process.

**Never launch `main.py` directly.** It is `server.py` that injects `sys.path`;
`python.exe main.py` under the embeddable interpreter dies on `import mcp`.
This is also why `tests/test_init_latency.py` cannot be used as-is against a
deployed install — it spawns `sys.executable main.py`. Use `app\gate.py`, which
measures the same thing through the real entry point.

**Extension loading is over UNC.** Cheap on a LAN (+0.2-1 s to Revit startup),
expensive over VPN: ~500-1000 SMB round trips of module probing, so tens of
seconds, and pyRevit's `startuplogtimeout = 10` will trip. If laptops appear,
mirror the extension (~370 KB) locally in `update.cmd` and repoint
`pyrevit extensions paths` — the machinery is already there.

**A mis-decoded share root publishes into a twin tree.** `config.cmd` is UTF-8 and
holds a Cyrillic `MCP_SHARE_ROOT`, but cmd parses batch files in the OEM code page
(866 on a `ru` install). The literal arrives mangled, and `mkdir` — which creates
intermediate directories — builds a whole parallel tree beside the real folder.
The script still prints `Published`, because its closing `dir /b "%DEST%"` reads the
same mangled variable. Run `chcp 65001` in the same session first, check that the
`to:` line is readable before letting it proceed, and confirm `ext\` with a separate
`dir` afterwards. Double-clicking from Explorer can never work: it spawns a fresh cmd
at the default code page.

**Use an ASCII, space-free share alias.** The Cyrillic path lands on IronPython
2.7's `sys.path`, in the TOML config and in cache keys, on a `ru` locale fleet.
Ask IT for a DFS link such as `\\srv-dfs\BIM\RevitMCP` and use only that — it also
retires the `chcp` dance above, since nothing non-ASCII would remain in the scripts.

**`/execute_code/` is unauthenticated RCE.** Fleet-wide rollout is fleet-wide
exposure; the only thing containing it is `[routes] host = "127.0.0.1"`.
`install.cmd` stops if it cannot confirm enabled loopback Routes. It never
changes the shared settings; get any required change reviewed before rollout.

## Diagnosing a broken workstation

| Symptom | Check |
|---|---|
| Hermes shows no Revit tools | Does `<pyrevit python.exe> %LOCALAPPDATA%\RevitMCP\current\app\warm.py` succeed? Is the managed block in the file Hermes actually reads — run `configure_hermes.py --print-only` and compare its `# target:` line |
| Tools present, every call errors | `http://localhost:48884/genpro_revit_mcp/status/` in a browser — empty means the extension did not load |
| Extension did not load | `[revit-mcp-server.extension] disabled` in `pyRevit_config.ini`; extension path registered; Revit fully restarted (Reload is not enough) |
| Server will not start | Compare `payload\ENGINE` with the machine's `bin\cengines\CPY*` — a pyRevit engine bump needs a payload rebuild |
| `pyRevit's CPython engine was not found` | pyRevit is genuinely absent, or installed somewhere `find-python.cmd` does not probe. Both `bin\cengines\CPY*` and `bin\engines\CPY*` are searched |
| `pyRevit's CPython engine ... is too old` | pyRevit 4.8, whose CPython 3.8 is below the payload's 3.11 minimum. Upgrade pyRevit to 5.x or later; there is no payload that runs on 3.8 |
| Stuck on an old version | `%LOCALAPPDATA%\RevitMCP\update.log`; run the "Update RevitMCP" shortcut by hand |

## Rollback

```bat
rmdir "%LOCALAPPDATA%\RevitMCP\current"
mklink /J "%LOCALAPPDATA%\RevitMCP\current" "%LOCALAPPDATA%\RevitMCP\versions\<older>"
echo <older>>"%LOCALAPPDATA%\RevitMCP\current-version.txt"
```

`rmdir` **without** `/s`. `update.cmd` will not garbage-collect the version the
junction points at, so a rollback survives until you deliberately move on.

For the Revit half, run `deploy\rollback-extension.cmd` on the share: it swaps
`ext-previous` back into `ext`, preserves the displaced build in `ext-rejected`,
and requires every affected user to fully restart Revit. Do not roll the payload
back while a new extension is live, or its mutations fail with `401 missing`.

To rotate the secret, delete `MCP_SECRET_FILE`, rebuild both halves and restart
Revit everywhere; also delete secret-bearing retained copies in `ext-previous` and
`ext-rejected` before keeping the new rotation.

## Starting Revit from the MCP server

`get_revit_process_status` and `start_revit` are the only tools that work while
Revit is closed — everything else goes through the Routes bridge, which lives
inside the Revit process. `start_revit` finds Revit under
`C:\Program Files\Autodesk\Revit *` (override with `REVIT_EXE`), launches it
detached with stdio pinned to DEVNULL — inheriting stdout would corrupt the MCP
stream — and polls the bridge until it answers.

A cold Revit start plus pyRevit load is 60-180 s, so the managed Hermes block
sets a generous per-server `timeout`. If the client still cuts the call off,
raise `timeout` there rather than shortening `wait_seconds`.
