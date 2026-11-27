# Revit MCP Server

MCP server for Autodesk Revit 2024/2025/2026/2027 via pyRevit — 51 tools for building design, editing, analysis, clash detection, MEP, interop, documentation, and model persistence.

Works with any MCP client: Claude Desktop, Claude Code, Cursor, Windsurf, Copilot, or any other MCP-compatible application.

## Подтверждение опасных операций / Confirmation of risky operations

Рискованные изменения требуют подтверждения в окне клиента, которое открывает сервер; подтверждение в чате не заменяет его. Что показывает окно, что означает отказ и границы этой защиты описаны в [deploy/USER-GUIDE.md](deploy/USER-GUIDE.md).

## How It Works

```
AI Client ──stdio/SSE/HTTP──> MCP Server (Python/FastMCP) ──HTTP :REVIT_PORT (default 48884)──> pyRevit Routes ──> Revit API
```

The MCP server runs on your machine and communicates with Revit through pyRevit's Routes API. Any MCP-compatible AI client can connect to it.

## Prerequisites

| Requirement | Details |
|-------------|---------|
| **Windows 10/11** | Revit is Windows-only |
| **Autodesk Revit** | 2024, 2025, 2026, or 2027 |
| **pyRevit** | Installed and loaded in Revit |
| **uv** | Python package manager ([install](https://docs.astral.sh/uv/getting-started/installation/)) |
| **A project open in Revit** | Tools require an active document |

## Install pyRevit (if not already installed)

pyRevit is a free add-in that lets scripts run inside Revit. This MCP server needs it to communicate with Revit.

1. Go to https://github.com/pyrevitlabs/pyRevit/releases
2. Download the latest **.exe installer** (e.g. `pyRevit_CLI_x.x.x.x_admin_signed.exe`)
3. Run the installer — accept all defaults, click **Next** through each screen
4. Open (or restart) Revit — you should see a **pyRevit** tab in the ribbon at the top
5. In the pyRevit tab, click **Settings** (gear icon)
6. In the Settings window, go to the **Routes** section on the left
7. Check the box to **Enable Routes Server**
8. Click **Save Settings** and let pyRevit reload

To verify: open a browser and go to `http://localhost:48884/` — you should see a response (not a "connection refused" error).

## Quick Start

> **Deploying to a team?** Don't follow this section. The steps below set up a
> single developer machine from a git clone with internet access. For rolling
> this out across an organisation — a file share, self-contained runtime,
> silent updates, and no admin rights on workstations — see
> [deploy/README.md](deploy/README.md).

### Step 1: Clone and install

```bash
git clone https://github.com/Demolinator/revit-mcp-server.git
cd revit-mcp-server
uv sync
```

### Step 2: Install the pyRevit extension

The `revit_mcp/` folder and `startup.py` need to run inside Revit via pyRevit.

1. Copy the repo folder to `%APPDATA%\pyRevit\Extensions\`
2. Rename the copy to **`revit-mcp-server.extension`** — the trailing
   `.extension` is required, and the name itself matters: pyRevit keys its
   config section by the folder name, so a different name is a different
   extension as far as its enabled/disabled state is concerned.
3. In Revit, go to pyRevit tab > Settings > Custom Extensions
4. Add the path to the `.extension` folder
5. **Fully restart Revit.** pyRevit's Reload button is not enough for changes
   under `revit_mcp/` — reload-then-request has been observed to crash Revit.

> The "MCP Server for Revit Python" entry in pyRevit's Extensions panel points
> at a different upstream repository and will not install this fork.

### Step 3: Activate pyRevit Routes

If another MCP is already installed, preserve its extension, client entry and
shared Routes settings. Our API and Python package are `genpro_revit_mcp`, loaded
from our adjacent `revit_mcp/` directory. Do not replace the other extension's
`revit_mcp` package. Reuse the existing loopback port (set `REVIT_PORT` for our
server if it is not 48884). Shared runtime/Routes changes need agreement with
the other extension's owner. Use both MCPs sequentially: namespace isolation
does not fix pyRevit's shared concurrent-request dispatcher.

For a new pyRevit setup only:

1. In Revit, go to pyRevit tab > Settings
2. Navigate to Routes > activate **Routes Server**
3. pyRevit will start listening on `http://localhost:48884/`

### Step 4: Verify connection

Open a browser and go to:

```
http://127.0.0.1:48884/genpro_revit_mcp/status/
```

You should see:

```json
{
  "status": "active",
  "health": "healthy",
  "revit_available": true,
  "document_title": "your_project_name",
  "api_name": "genpro_revit_mcp"
}
```

### Step 5: Start the MCP server

```bash
uv run main.py
```

That's it. Your AI client can now connect.

## Connecting Your AI Client

### Claude Desktop / Claude Code

Add to your MCP config:

```json
{
  "mcpServers": {
    "revit": {
      "command": "uv",
      "args": ["run", "main.py"],
      "cwd": "/path/to/revit-mcp-server"
    }
  }
}
```

### Configuration

The pyRevit Routes address this one server process talks to is set with two optional
environment variables, supplied through an `env` block in the same entry:

```json
"env": { "REVIT_HOST": "127.0.0.1", "REVIT_PORT": "48884" }
```

- `REVIT_HOST` — default `localhost`; use `127.0.0.1` where IPv6 is enabled.
- `REVIT_PORT` — default `48884`.

Both are read once, when the server starts (in `bridge.py`). An invalid `REVIT_PORT` stops the
server with a message on stderr instead of falling back to another port. One server process
talks to one Revit. This is a deployment setting, not a way to add a second Revit to a session;
choosing a Revit instance per call is planned for a later phase.

### Serialization scope

Serialization covers calls issued through this one MCP server process only.
Only /status/ skips the queue: every other call to Revit, reads included, waits for the lock.
Overlapping sessions against one Revit can still cross-wire until d27-c lands.

The lock does not cover another MCP server process (for example a second assistant session,
which runs its own server process), curl, or `/execute_code/` called directly. A call that timed
out on the client may still be running in Revit, and the next call can overlap it.

### Audit log

Every call this server sends to Revit leaves one line in a local audit log, so an engineer can
see afterwards what each call really did. Every tool also accepts an optional `user_request`
argument: the assistant is asked to put the user's latest message there, and the log records it
as the assistant reported it (unverified; omitting it never blocks a call).

- **Where.** `%LOCALAPPDATA%\RevitMCP\audit` (`~/.revit-mcp/audit` on other systems), one
  `audit-<UTC time>-<PID>.jsonl` file per server session; a long session continues in
  `audit-<UTC time>-<PID>.0002.jsonl` and so on. Set `REVIT_MCP_AUDIT_DIR` to use another
  folder. The default is per user, never a network share and never the repository.
- **What an entry holds.** Time, tool, route, the target Revit process (PID, port, session
  token, version), the document (token, title, path), the affected elements, the true outcome
  (`success`, `partial`, `failed`, `rolled_back`, rejected by the gate or the document check,
  `unknown` when no trustworthy reply came back), the Windows user, the tool arguments and the
  user's request. The schema is documented at the top of `audit.py` (schema 1).
- **What it never holds.** The shared secret, request bodies, or the data a read returned.
- **Retention.** At start-up the server deletes `audit-*.jsonl` files older than
  `REVIT_MCP_AUDIT_MAX_AGE_DAYS` (default 180) and then the oldest files until the folder is at
  most `REVIT_MCP_AUDIT_MAX_TOTAL_MB` (default 500, MiB). It touches nothing else in the folder.
- **Finding an entry.** A mutation, or any call that did not succeed, ends its reply with
  `Audit: call_id <id>`; search the `.jsonl` files for that id. To find what touched an element,
  search for its element id (it is listed in `succeeded` and `failed`).

If the log cannot be written, the call still completes and the server prints one line to
stderr naming the error class.

### Cursor / Windsurf / Other MCP Clients

Use HTTP transport:

```bash
uv run main.py --streamable-http
```

Then configure your client to connect to `http://localhost:8000/mcp`.

### Transport Modes

| Flag | Transport | Endpoints | Use Case |
|------|-----------|-----------|----------|
| *(none)* | stdio | stdin/stdout | Claude Desktop / Claude Code |
| `--sse` | SSE | `/sse`, `/messages/` | Legacy clients |
| `--streamable-http` | HTTP | `/mcp` | HTTP-based clients |
| `--combined` | Both | All above | Maximum compatibility |

### Testing with MCP Inspector

```bash
mcp dev main.py
```

Then open `http://127.0.0.1:6274` in your browser.

## Supported Tools (54)

### Create (15)

| Tool | Description |
|------|-------------|
| `create_level` | Create new levels with elevations |
| `create_line_based_element` | Create walls, beams, and other line-based elements |
| `create_surface_based_element` | Create floors, roofs, and surface elements |
| `place_family` | Place a family instance at specified location |
| `create_grid` | Create column grid lines |
| `create_structural_framing` | Create structural beams and framing |
| `create_sheet` | Create new drawing sheets |
| `create_schedule` | Create schedules with custom fields |
| `create_room` | Create rooms at specified levels |
| `create_room_separation` | Create room separation boundary lines |
| `create_duct` | Create ducts between two points (MEP) |
| `create_pipe` | Create pipes between two points (MEP) |
| `create_mep_system` | Create mechanical or piping systems |
| `create_detail_line` | Create view-specific detail lines |
| `create_view` | Create floor plans, sections, elevations, 3D views |

### Query (13)

| Tool | Description |
|------|-------------|
| `get_revit_status` | Check if the API is active and responding |
| `get_revit_model_info` | Get model information |
| `list_levels` | Get all levels with elevations |
| `list_families` | Get available family types |
| `list_family_categories` | Get all family categories |
| `get_revit_view` | Export a view as an image |
| `list_revit_views` | List all exportable views |
| `get_current_view_info` | Get active view details |
| `get_current_view_elements` | Get elements in current view |
| `get_selected_elements` | Get currently selected elements |
| `list_category_parameters` | List parameters for a category |
| `get_element_properties` | Get all parameters and properties of an element |
| `list_project_parameters` | List project parameters, flagging which are shared |

### Reading another open model

Use `list_documents` to obtain an opaque `document` selector for the chosen Revit
process (`target`). Model-data reads in Inspect and Analyze accept this optional
selector and read that open document directly, even when its tab is inactive.
Omitting `document` preserves the active-model default. Unknown, closed or stale
selectors are refused; a title or file path is not a selector and never selects a
replacement model. Element IDs are interpreted only within the selected document.
`read_document_summary` and `read_document_levels` also remain available with a
required document selector. `list_model_worksets` instead inspects a file on disk.

UI state is different: `get_selected_elements`, `get_current_view_info` and
`get_current_view_elements` require the selected document to be active and refuse
an inactive selection with HTTP 412. `ai_element_filter(visible_in_view=True)` has
the same restriction. Reads never switch tabs implicitly. Named-view export uses
the selected document; actual inactive-document export still needs live acceptance.

Use the separate `activate_document` action to switch the active model. Already-open,
saved file-backed workshared models and saved detached copies are eligible through
their own existing path. The action makes one activation attempt, then checks the
actual active document; it does not save, synchronize, substitute a central path or
retry. Unsaved, linked, family and cloud documents remain unsupported. The expanded
workshared/detached activation contract is covered offline, not yet live-accepted.
Mutations still require the active document and keep their existing approval gates.

Both the MCP server and extension must be updated together. After extension changes,
fully close and reopen Revit; do not use pyRevit Reload for live testing.

### Modify (9)

| Tool | Description |
|------|-------------|
| `delete_elements` | Delete elements from the model |
| `modify_element` | Modify element parameter values |
| `color_splash` | Color elements by parameter values |
| `clear_colors` | Reset element colors |
| `tag_walls` | Tag all walls in current view |
| `set_parameter` | Set a single parameter value on an element |
| `tag_elements` | Tag specific elements with annotation symbols |
| `transform_elements` | Move, copy, rotate, or mirror elements |
| `set_active_view` | Switch the active view in Revit |

### Analyze (5)

| Tool | Description |
|------|-------------|
| `ai_element_filter` | Filter elements by category and parameters |
| `export_room_data` | Export room areas, volumes, boundaries |
| `get_material_quantities` | Material takeoff data |
| `check_clashes` | Detect hard clashes (interferences) between disciplines, e.g. structure vs MEP |
| `analyze_model_statistics` | Element counts and model stats |

### Document (2)

| Tool | Description |
|------|-------------|
| `create_dimensions` | Create dimension annotations |
| `export_document` | Export views to PDF or image |

### Interop & Persistence (7)

| Tool | Description |
|------|-------------|
| `export_ifc` | Export model to IFC format (IFC2x3/IFC4) |
| `link_file` | Link or import DWG, DXF, DGN, SAT, SKP, 3DM, or RVT files |
| `load_family` | Load a Revit family (`.rfa`) from disk so its types can be placed |
| `edit_family` | Edit a loaded family's type parameters and reload it into the project |
| `list_model_worksets` | Read a model's worksets from disk without opening it |
| `open_model` | Open a model: a central opens as a new local copy by default (an existing copy is kept under a date-stamped name), or detached on request, choosing which worksets open |
| `save_document` | Save / Save-As the model to disk (as a new central when workshared) |

### Advanced (1)

| Tool | Description |
|------|-------------|
| `execute_revit_code` | Execute IronPython code in Revit context |

### Revit process (2)

The only two tools that work while Revit is **closed** — everything else goes
through the pyRevit Routes bridge, which lives inside the Revit process.

| Tool | Description |
|------|-------------|
| `get_revit_process_status` | Is Revit running, is a document open, which versions are installed |
| `start_revit` | Launch Revit (optionally opening a model) and wait for the bridge |

## Architecture

Two runtimes communicate over HTTP:

| Component | Runtime | Location | Purpose |
|-----------|---------|----------|---------|
| `main.py` + `bridge.py` + `tools/` | Python 3.11+ (CPython) | Your machine | MCP protocol, tool definitions |
| `startup.py` + `revit_mcp/` | IronPython 2.7 or 3.4 (inside Revit) | Revit process | pyRevit route handlers, Revit API |

## Multi-Version Revit Support

This server supports Revit 2024, 2025, 2026, and 2027 through centralized helper functions that handle the ElementId API differences across versions:

- `get_element_id_value()` — Extracts integer IDs using `.Value` (2024+) with `.IntegerValue` fallback
- `make_element_id()` — Creates ElementIds using `System.Int64` (2024+) with `int` fallback

No configuration needed — version detection is automatic via try/except at runtime.

> **Revit 2027 note:** Revit 2027 runs on **.NET 10** (vs .NET 8 in 2025/2026). This MCP server is pyRevit-based, so .NET compatibility is handled by pyRevit itself — ensure you run a **pyRevit build with Revit 2027 support**. None of the 48 tools use APIs removed in 2027 (AXM/FormIt import, `Mechanical.Zone` members, legacy rebar creation, or the dropped `EnergyDataSettings` properties).

## Unit Handling

All tools accept **millimeters (mm)**. The server converts to Revit's internal feet.

| From | To mm |
|------|-------|
| meters | x 1000 |
| feet | x 304.8 |
| inches | x 25.4 |

## Creating Your Own Tools

Adding a new tool takes 2 files. Registration is by convention — there is no list to
append to, so a forgotten registration line is no longer possible:

1. **Route handler** in `revit_mcp/<domain>.py` (IronPython 2.7 and 3.4 compatible), exposing
   `register_<domain>_routes(api)`
2. **Tool definition** in `tools/<domain>_tools.py` (Python 3.11+), exposing
   `register_<domain>_tools(mcp, revit_get, revit_post, revit_image=None)`

Then add the new tool's name to `tests/unit/tool_manifest.txt` in the same commit — that
file is the authoritative tool list, and `deploy/gate.py` refuses to publish a build that
diverges from it.

Verify with `uv run pytest tests/unit`, then call the tool through `mcp dev main.py`.

**Read [CONTRIBUTING.md](CONTRIBUTING.md) first.** It covers the two-runtime rule, the
transaction and ElementId invariants, and how to write a tool docstring — which is the
API contract the model actually sees.

See `LLM.txt` for background (note: its directory layout and tool count are out of date).

## Contributing

Contributions are welcome. Start with [CONTRIBUTING.md](CONTRIBUTING.md) — almost none of
the conventions in this codebase are enforced by tooling, so they are worth reading before
your first pull request.

## Author

**Talal Ahmed**

## License

MIT
