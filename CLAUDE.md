# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## The Two-Runtime Rule (read this first)

This repo contains **two separate Python codebases that never share an interpreter**. They
communicate over local HTTP. Mixing their idioms is the single most common way to break things.

| Side | Files | Runtime | Rules |
|------|-------|---------|-------|
| MCP server | `main.py`, `bridge.py`, `tools/`, `tests/` | CPython ≥3.11 (dev pin 3.13) | async/await, f-strings, `list[str]`, type hints |
| Revit extension | `startup.py`, `revit_mcp/` | IronPython **2.7 or 3.4** inside pyRevit/Revit | `"{}".format(x)`, **no** f-strings, no `async`, no `pathlib`, no modern typing |

Keep the Revit half compatible with both pyRevit engines, `IPY2712` and
`IPY342`. Write for their intersection, not for modern Python 3: f-strings
(3.6+) are a `SyntaxError` at extension load, and `scripts/conventions.py`
rejects them. Keep `io.open(..., "rb")` for the shared-secret file: the builtin
binary `open` on IPY2712 returns `str`, not `bytes`. Compatibility must not relax
secret, integrity or permit enforcement.

Both halves keep an encoding cookie on line 1 (`# -*- coding: utf-8 -*-` / `UTF-8`) — IronPython needs it.

`revit_mcp/utils.py` and `tools/utils.py` are **unrelated files that happen to share a name**.

Route modules import package siblings **relatively**: `from .utils import ...`, never
`from utils import ...`. A flat import of a sibling is an implicit relative import, which
Python 3 removed — under IronPython 3 it raises `ImportError` at load, the domain is
skipped, its tools never appear, and `/status/` answers `Route does not exist` from
pyRevit's own routes server rather than ours. On 2026-09-07 this took out 22 of 23 domains
on the first pilot machine while the extension itself reported a clean load.

Keep the form consistent, not merely working: pyRevit also puts the module directory on
`sys.path`, so mixing the two forms loads `utils.py` twice under two identities with
separate state. `tests/unit/test_conventions.py` enforces this.

## Commands

```bash
uv sync                              # install (uv.lock is the source of truth; requirements.txt is a stale mirror)
uv run main.py                       # stdio transport (Claude Desktop / Claude Code)
uv run main.py --streamable-http     # HTTP at http://localhost:8000/mcp
uv run main.py --sse                 # SSE at /sse, /messages/
uv run main.py --combined            # both HTTP + SSE under one uvicorn
mcp dev main.py                      # MCP Inspector at http://127.0.0.1:6274

uv sync --group dev                     # adds pytest (dev-only; never ships in the payload)
uv run pytest tests/unit                # Revit-free suite; run before every commit
python tests/test_init_latency.py       # cold-start gate (<2.0s); runs anywhere
python tests/test_model_info_format.py  # needs live Revit + pyRevit Routes on :48884
```

Two test tiers. `tests/unit/` is a pytest suite that must never need Revit, pyRevit or the
network — run it before every commit (`uv run pytest tests/unit`). The two scripts directly
in `tests/` are the older tier: standalone `asyncio.run` programs run one at a time that
print an uppercase sentinel (`MODEL_INFO_OK`, `INIT_LATENCY_S=…`) on pass; they are excluded
from pytest collection because they execute at import. To add one, copy the stdio-client
skeleton from an existing test, keep the absolute-`main.py`-path idiom, and note in a comment
whether it needs live Revit.

There is no lint/format config and no CI. `revit_mcp/` cannot be imported under CPython (it
needs pyRevit), so **new domain logic belongs on the CPython side where it can be tested**;
keep the Revit half a thin data provider. Pure helpers that both halves need go in
`revit_mcp/textutils.py` and `revit_mcp/trust.py`, which import nothing from pyRevit and are
unit tested; `revit_mcp/integrity.py` is the read-only file reader that feeds `trust.py`.

Verifying the Revit side requires Revit open with a document, pyRevit installed, and
Routes Server enabled — check `http://localhost:48884/genpro_revit_mcp/status/` in a browser.

## Architecture

```
MCP client ──stdio/SSE/HTTP──> main.py + bridge.py + tools/ ──HTTP :REVIT_PORT (48884)──> startup.py + revit_mcp/ ──> Revit API
             (CPython, async)                                  (IronPython, sync, in Revit process)
```

`main.py` builds the `FastMCP` server and wires the tools. `bridge.py` owns the one pooled
`httpx.AsyncClient` and the lock, and exposes `revit_get` / `revit_post` / `revit_image`. Those
three callables are **injected** into every tool registrar — tool modules never import the
transport. The `bridge.py` module docstring is the full statement of what the lock covers.
`audit.py` sits beside `bridge.py` as a root module the payload copies: it writes the audit log of
what each call really did (see the audit invariant below).

Mirroring by domain: `revit_mcp/clash.py` ⇄ `tools/clash_tools.py`. Each side has one
registration entry point (`register_<domain>_routes(api)` / `register_<domain>_tools(mcp, revit_get, revit_post, revit_image=None)`).
The mirroring is a convention, not a law — `tools/process_tools.py` has no Revit half (it runs
when Revit is closed) and `tools/family_tools.py` maps onto `revit_mcp/placement.py`.

**Registration is by convention — there is no barrel to edit.** `startup.py` and
`tools/__init__.py` discover every module exposing a `register_*_routes` /
`register_*_tools` callable. **Adding a capability is 2 files plus the manifest:**

1. `revit_mcp/<domain>.py` — `@api.route("/<name>/", methods=[...])` handler taking pyRevit's injected `(doc, request)`; a non-GET handler opens with the `gate_or_response` preamble before any document or body access
2. `tools/<domain>_tools.py` — `@mcp.tool()` async function, `ctx: Context = None` **last**
3. `tests/unit/tool_manifest.txt` — add the tool name, same commit

Discovery rules that matter when writing a module:

- Order is alphabetical and **must stay insignificant — never import one `revit_mcp/` domain
  from another.** `tests/unit/test_registration.py` enforces this.
- A module exposing no registrar is treated as a helper and *reported*, so a misspelled
  registrar name surfaces instead of vanishing.
- Failures are isolated per domain: one broken module no longer kills the extension, but it
  is not silent — `/status/` returns `"health": "degraded"` and names the failed domains
  (`?verbose=true` also lists the registered ones).
- Imports still live *inside* the register functions, which keeps stdio cold start low.

Current surface: 59 MCP tools over 57 routes across 25 domain modules. The authoritative
list is `tests/unit/tool_manifest.txt`; `deploy/gate.py` blocks a release that diverges from it.

## Non-negotiable invariants

**Every non-GET route opens with the secret/integrity gate before the document guard.** Use
`gate_refusal = gate_or_response(request)` from `revit_mcp/security.py`, then immediately return
when it is not `None`; never add a bypass flag. The seven intentionally open POST reads instead
call `strip_envelope(request)` and are listed in `trust.OPEN_POST_READ_ROUTES`, mirrored in
`scripts/conventions.py`. `tests/unit/test_phase5_gate_wiring.py` is the closed-by-default
sentinel: a route that forgets the preamble fails it.

**Every closed non-GET route consumes a one-time permit (Phase 7).** `bridge.revit_post` sends every POST outside the open reads through `bridge._authorize` (`approval.authorize`: policy decision, the client confirmation window, and the permit) before `_dispatch`, so the human wait holds no Revit lock. `revit_mcp/security.gate_or_response` verifies and consumes the permit after the secret and integrity checks (403 on refusal), and it is the only caller of `permits.check_and_consume`. Policy lives only on the CPython side: `policy.base.toml` is in the payload and an optional operator file is named by `app\policy_source` or `REVIT_MCP_POLICY_FILE`. `/mutation_preflight/` is the eighth open POST read and is bridge-internal. A new tool or route needs a `[tools]`/`[routes]` entry in `policy.base.toml` in the same commit; `tests/unit/test_policy_inventory.py` enforces the inventory.

A process that can read the shared secret can mint its own one-time permits: the permit stops callers on the LAN, a stray curl and an outdated payload, not an agent running with the user's own OS rights.
Confirming execute_revit_code is not a review of the code: arbitrary code can still do anything the Revit API allows, including binding a shared parameter that is not in the company file.
A permit is bound to its own request bytes; it does not fix cross-process overlap in pyRevit's shared handler (backlog 999.1).
load_family is confirmed, but the shared parameters inside the loaded family file are not checked against the company shared-parameter file.
Which operations need a confirmation is the default of the base policy; the fleet operator can change any rule, relaxing ones included.
A client that redelivers an already executed allow-class call to a new server process can run it a second time without a window; a confirm-class call always opens a new window.

**Every document mutation runs in a transaction, and `suppress_warnings(t)` comes immediately
after `t.Start()`.** Without it a routine Revit warning pops a modal dialog that blocks the
headless Routes server *forever* — every later request times out until a human clicks it.
Pattern: `revit_mcp/editing.py:55-58`. The one exception: `Save`/`SaveAs` must run **outside**
any transaction (`revit_mcp/document.py`).

Keep what `suppress_warnings(t)` returns (`swallower = suppress_warnings(t)`) and commit **only**
through `commit_and_report(t, swallower)`; a bare `t.Commit()` discards the `TransactionStatus`
Revit returns, so a rollback reads as a success. `scripts/conventions.py` rejects a `Commit`
attribute anywhere in `revit_mcp/` except inside `commit_and_report`, and rejects a discarded
swallower, in the repository suite and in `scripts/intake_package.py`. Every mutating reply is then
built with `finalize_outcome(commit_result, data, requested, succeeded, failed)` (a 500 reply uses
`exception_outcome`). It adds an `outcome` block (`transaction_status`, `requested`, `succeeded`,
`failed` as `{item, reason}`, `revit_failures`) and sets the status: `success` (200), `partial`
(200), `failed` (422) or `rolled_back` (409). A validation refusal before any transaction (400,
404, 503) carries no `outcome`.

**Never touch `ElementId.Value` / `.IntegerValue` or call `DB.ElementId(int)` directly.** Use
`get_element_id_value()` and `make_element_id()` from `revit_mcp/utils.py` — they span the
Revit 2024–2027 API differences via try/except chains. Bare `DB.ElementId(<int>)` fails on
2027 with "Multiple targets could match". These are the highest-leverage untested functions
in the repo.

**A parameter is "shared" only if its `InternalDefinition.GetTypeId()` ForgeTypeId starts with
`revit.local.shared`** (vs `revit.local.project` for a plain project parameter). Never test for
`DB.ExternalDefinition`: `doc.ParameterBindings` always yields `InternalDefinition`, because a
shared parameter acquires an internal definition the moment it loads into a project — so that
test reports "not shared" for every parameter, `ADSK_*` included. Helpers:
`_classify_definition()` in `revit_mcp/parameters.py`.

**A POST body is declared `text/plain` and parsed with `parse_request_data()`.** pyRevit
parses an `application/json` body itself, before dispatch, and that parse is broken under
IronPython 3: `routes/server/server.py` hands the raw bytes from `rfile.read()` to a
3.5-level `json.loads`, which answers `TypeError: the JSON object must be str, not 'bytes'`.
Every POST route then returns 500 with nothing reaching Revit. The extension cannot patch
it — the routes server runs in its own IronPython engine with its own module table, so a
patch installed from `startup.py` lands on a different copy of that module (measured live,
2026-09-07). So `bridge.py` sends `Content-Type: text/plain; charset=utf-8` and handlers call
`parse_request_data(request.data)` (`revit_mcp/textutils.py`), which takes bytes, str or
dict. Never hand-roll the parse: `scripts/conventions.py` and `tests/unit/` reject
`json.loads(request.data)`, and any client that still sends `application/json` — curl
included — hits pyRevit's broken parse rather than the route.

**Route handlers never raise.** Wrap the whole body in `try/except` and return
`routes.make_response(data=..., status=...)`. Status conventions: `400` bad/missing payload,
`404` element not found, `500` unexpected exception, `503` no active document.

**A dict is an error only if it has a truthy `error` key or a status in
`error/failed/failure/exception`.** Every other dict is data. Do not add new implicit error
signals to `format_response` (`tools/utils.py`) — treating status-less dicts as failures was a
real shipped bug (commit `c1231f6`) that hid valid data behind an `=== ERROR DETAILS ===` banner;
`tests/test_model_info_format.py` guards against its return. `partial` is deliberately **not** an
error: a mixed batch is a 200 with its own `PARTIAL SUCCESS` branch in `format_response`, which
lists the failed items and their reasons, while `failed` (422) and `rolled_back` (409) reach the
model as errors.

**Tool functions always return `str`, always via `format_response(response)`.** The transport
coerces exceptions to `"Error: …"` strings, so a bridge result may be `dict` or `str` — never
index one directly.

**Never `print()` in `main.py`, `bridge.py` or `audit.py` under stdio transport** — it corrupts the protocol stream. The
one existing `print` is guarded to `--combined` mode. Revit-side logging goes through
`logger = logging.getLogger(__name__)`; tool-side progress uses `await ctx.info(...)` guarded by `if ctx:`.
`tests/unit/test_audit_stdio.py` enforces it: an AST check over `audit.py` and `bridge.py` (no `print`, no
`sys.stdout`, no `StreamHandler`) and a real stdio session of `main.py` whose stdout must stay pure JSON-RPC.

**Every call to Revit is audited on the CPython side (Phase 6).** `bridge._dispatch` hands every call that was
sent to `audit.record_call` (GET, POST and image; `GET /status/` only inside `get_revit_status`; never the
identity handshake, discovery probes or a refusal that sent nothing). The outcome comes from the provenance and
the reply body, never from `format_response`. Schema 1 lives in the `audit.py` module docstring and
`audit.SCHEMA_1_FIELDS`. The log is one JSONL file per server process under `%LOCALAPPDATA%\RevitMCP\audit`
(`REVIT_MCP_AUDIT_DIR` overrides; never a share or the repository by default); segments roll forward instead of
being renamed, and at start-up `audit.prune` deletes `audit-*.jsonl` files older than
`REVIT_MCP_AUDIT_MAX_AGE_DAYS` (default 180) and then the oldest until the directory is within
`REVIT_MCP_AUDIT_MAX_TOTAL_MB` (default 500, MiB). `main.py` injects the optional `user_request` parameter into
every tool through `audit.install_audited_tools`, so a tool function never declares it and its `Args:` block does
not list it. `format_response` appends `Audit: call_id <id>` for mutations and non-success outcomes. The shared
secret is redacted in one place (`audit.redact_text`) and never reaches a file. A writer failure never changes a
tool's result (one stderr line per process, naming only the exception class). A new route or tool needs nothing
for the audit; unit tests isolate the directory through the `conftest.py` fixture.

**All tool-facing dimensions are millimeters.** Routes convert to Revit's internal feet
(`MM_TO_FEET = 1.0 / 304.8`). Any Revit-sourced name goes through `sanitize_string()` /
`get_element_name()` before landing in JSON — these guard against `None`/type edge cases
but preserve non-ASCII text (e.g. Cyrillic element/view names); pyRevit's routes JSON
serializer escapes it as `\uXXXX`, so it round-trips to the client intact.

## Tool docstrings are the API contract

A `@mcp.tool()` docstring is what the model sees, so write it for a model, not a developer:
purpose, scope rules, return shape, known limitations, then an `Args:` block naming every
parameter including `ctx`. `check_clashes` in `tools/clash_tools.py` is the reference example.

## Known sharp edges

- The Routes target is `REVIT_HOST` (default `localhost`) plus `REVIT_PORT` (default `48884`), read
  once at import in `bridge.py`. An invalid `REVIT_PORT` (non-digit, empty, outside 1..65535) makes
  the server exit 2 with a message on stderr; there is no fallback to another port. It is a
  deployment and development setting: users share the one `revit` entry that `configure_hermes.py`
  registers and do not add entries. Choosing a Revit per call is Phase 2.
- `_revit_call` (in `bridge.py`) uses a 30s default timeout. Every call except `GET /status/` may
  first wait up to its own timeout in the queue, so the worst case is about twice the timeout, and
  a slow read such as a clash check now delays a mutation queued behind it, and the other way round.
- **Serialization scope.** The three sentences below are pinned verbatim by `tests/unit/test_serialization_scope_docs.py`, so each stays on one line.
  Serialization covers calls issued through this one MCP server process only.
  Only /status/ skips the queue: every other call to Revit, reads included, waits for the lock.
  Overlapping sessions against one Revit can still cross-wire until d27-c lands.
  The Revit-side fix is backlog item 999.1 in `.planning/ROADMAP.md`. Not covered: another MCP server process (each assistant session runs
  its own), curl, and `/execute_code/` called directly; the lock is harm reduction, not access
  control. Residual: a call the client gave up on may still be running in Revit, the lock is
  released anyway, and the next call can overlap it inside pyRevit's handler. The basis is the 01-04
  overlap experiment (2026-10-07, pyRevit 6.5.3, `cross-wired-mutation` and `cross-wired-read`).
  A new route needs nothing for serialization: it is locked by default. Adding one to
  `UNLOCKED_GET` in `bridge.py` needs a live overlap measurement with
  `scripts/probe_handler_overlap.py`, the user's decision, and the test update. See the
  `bridge.py` module docstring for the full statement.
- `_revit_call` wording note: a busy queue or a failed connect says the request was not sent; a POST
  that failed after sending says the outcome is unknown.
- Bulk routes still catch per-element exceptions and `continue`, but they now list every skipped item with its reason in `outcome.failed` and answer `partial` (some succeeded) or `failed` (none did). `delete_elements` and `transform_elements` stay all-or-nothing: they either commit every requested element or roll back with a 409.
- `/execute_code/` is unauthenticated arbitrary IronPython with full `doc`/`DB`/`clr`/`System` access. It is the de-facto fallback for missing tools — prefer promoting a snippet into a typed route.
- `revit_mcp/colors.py` is 1246 lines (twice the next largest). Split by route before adding to it.
- `except Exception: pass` appears 60+ times in `revit_mcp/`; when touching one, narrow it and log at warning level.
- After editing anything under `revit_mcp/` (the IronPython/Routes side), pyRevit's **Reload**
  button is not enough to safely pick up the change — reload-then-request has been observed to
  crash the whole Revit process. Fully close and reopen Revit (which restarts the Routes server
  cleanly) before testing route changes live.
- `%APPDATA%\pyRevit\Extensions\revit-mcp-server.extension` is a **directory junction to this
  repo**, so edits here are the deployed extension — no copy step, but also no staging buffer.
  To exercise a new route's logic without restarting Revit, POST the route file's own text to
  `/execute_code/`, `exec` it in a throwaway namespace with a fake `api` object that captures the
  handler, then call the handler with `doc`. Strip `\r\n` — IronPython's `exec` rejects CRLF
  source. Since the modules now use `from .utils import …`, `exec` them with a package context
  (`__package__ = "revit_mcp"` in the namespace, after `import revit_mcp`) rather than by
  prepending `revit_mcp/` to `sys.path`, which no longer resolves a relative import.

- **Never detect the runtime by asking whether a Python 2 builtin exists.** pyRevit defines
  `unicode` in its IronPython 3 engine as an alias of `str`, so `try: unicode / except
  NameError` reports Python 2 on a Python 3 runtime. `textutils.py` did exactly that until
  2026-09-08: both type aliases collapsed onto `str`, no real `bytes` matched, and every POST
  route answered 500 (`'bytes' object has no attribute 'get'`) while the CPython unit suite
  stayed green, because CPython has no `unicode` and so took the correct branch. Use
  `sys.version_info` to identify the runtime. `if bytes is str:` tests the type layout,
  not the major version: it is false even on IPY2712.
- Two Revit instances can **both** bind `127.0.0.1:48884` — pyRevit's routes server sets no
  exclusive-address flag, so nothing fails loudly and requests land on whichever process the
  OS picks. Open a model in one and the other answers `No active Revit document`. Check
  `Get-NetTCPConnection -LocalPort 48884 -State Listen` returns exactly one row before
  trusting any live result; note Revit Accelerator can start a second instance by itself.
  On the 2026-10-07 bench a second Revit started after the first had answered `/status/` took
  `48885` (two PIDs, one listener each); a simultaneous launch was not measured. pyRevit hands out
  ports by checking other running Revit processes' registrations, not by an OS bind check, so
  simultaneous starts or a Revit Accelerator pre-warm can still collide.
- Launching Revit with a workshared model on the command line pops the **workset selection
  dialog**, which blocks the headless routes server forever. Boot Revit with no model and
  open through `/open_model/`, which supplies a `WorksetConfiguration` and so never prompts.
- Requests sent while Revit is still initializing **hang** rather than failing: handlers run
  through a Revit external event that does not pump until startup finishes. Poll `/status/`
  (a GET, which answers 503 promptly) before issuing the first POST.
- **Shared secret and integrity manifest are enforced (Phase 5).**
  `deploy/secret_tool.py` stages `_bridge_secret` from `MCP_SECRET_FILE` (`deploy/config.cmd`)
  into the extension (`revit_mcp\_bridge_secret`) and the payload (`app\_bridge_secret`). It is
  created once and no build regenerates it; rotation is delete the file, rebuild both halves,
  restart Revit everywhere. A request carries it in the body under the reserved `_mcp` key,
  never a header, and no tool may put `_mcp` in its own data. It is a network barrier against
  callers on the LAN, not protection from anyone who can read the share, `ext\` or an installed
  payload. Every non-GET route uses the gate preamble; the seven open POST reads use
  `strip_envelope(request)` instead and the sentinel is `tests/unit/test_phase5_gate_wiring.py`.
  `401` means the secret is missing, different or not configured; `423` means extension files
  differ from `_manifest.json`. Startup reads the secret and runs the integrity check once at
  extension load, so an edit after load is observed only after a full Revit restart.
  `deploy/make_manifest.py` writes `_manifest.json` from `git ls-files` over the published copies
  right after the `revit_mcp` copy and fails the publish on an untracked `.py`; both artifact
  names are gitignored and excluded from the extension robocopy. On a dev machine run
  `uv run python scripts/dev_secret.py` once and run the server from the repo with `uv run main.py`,
  not from an installed payload, or the two halves read different secrets. The junction has no
  `_manifest.json`, so the integrity check reports `unverifiable` there and blocks nothing. A
  temporary `deploy/make_manifest.py --allow-repo-dest --repo . --dest .` manifest for the D-11
  live check blocks your own mutations after any edit to a listed file until you delete it.

## Reference documents

- `.planning/codebase/` — detailed maps: `ARCHITECTURE.md`, `CONVENTIONS.md`, `TESTING.md`, `STACK.md`, `STRUCTURE.md`, `INTEGRATIONS.md`, `CONCERNS.md`
- `README.md` — user setup, pyRevit install, full tool catalogue
- `LLM.txt` — long-form background; note its directory layout predates the current flat layout

## Release checkpoints (GSD)

Релизы не готовятся параллельно с фазами — они предлагаются на границе фазы. Когда фаза
стала Complete (verify-work пройден или пользователь закрыл её решением), **до** перехода к
следующей фазе (`/gsd-next`, `/gsd-progress`, `/gsd-plan-phase N+1`) прочитай
`.planning/RELEASES.md`, найди чекпоинт этой фазы (поле **Release checkpoint** в ROADMAP.md)
и через `AskUserQuestion` предложи: готовить релиз сейчас / отложить / пропустить.
Ответ запиши в Ledger в RELEASES.md. Предложение — не разрешение: `publish-extension.cmd`,
`build-payload.cmd`, push и тег запускает только пользователь. Если чекпоинт фазы уже
предложен, повторно не спрашивай.

## Obsidian Knowledge Vault
Хранилище знаний: .\rvt-mcp_Obsidian
### При старте сессии
Прочитай 00-home/index.md и текущие приоритеты.md.
Если задача касается модуля — прочитай заметку из knowledge/.
### При завершении (пользователь: "сохрани сессию")
1. Создай заметку в sessions/ с датой
2. Обнови текущие приоритеты.md
3. Если решение — создай в knowledge/decisions/
4. Если баг — создай в knowledge/debugging/
5. Обнови index.md если новые заметки
6. Если в текущей сессии были изменены файлы — создай коммит только из файлов, затронутых в этой сессии (тех, которые ты создал или редактировал через Write/Edit). Изменения из предыдущих сессий не включать. Каждая сессия — отдельный коммит. 
Шаблон:
сессия: <краткое описание работы за сессию в одном предложении>

## Информация о сессии
- Модель: <текущая LLM модель, например claude-sonnet-4-6>
- Дата: <дата последних изменений в формате YYYY-MM-DD>
- Изменено файлов: <N>

## Изменённые файлы
- <список файлов из git status>

## Результаты
- <что было сделано, список ключевых изменений>

Если изменений нет — коммит не создавать.

## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

Rules:
- For codebase questions, first run `graphify query "<question>"` when graphify-out/graph.json exists. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).
