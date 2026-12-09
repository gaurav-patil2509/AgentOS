# Windows AI Computer Agent — Milestone 1

A local, LangGraph-orchestrated agent that turns natural language into **real, verified actions on your Windows PC**:
launch applications, open folders in Explorer, open projects/files in VS Code. Standalone (no Smart Workplace Assistant
integration), tested through FastAPI Swagger UI.

> **Honest status.** Automated tests (66) pass, but they ran on Linux with Windows behaviour **mocked**.
> Real Windows launching has **not** been validated by the author — Milestone 1 is only *done* after you run the
> manual checklist (§7) on your PC. See §8 for exactly what is and isn't proven.

## 1. Setup (Windows, PowerShell)

```powershell
cd windows-ai-agent
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env          # then edit .env
```
Windows-specific dependencies: none beyond `psutil` (wheels available). Window detection uses `ctypes` (built in);
no `pywin32`, no admin rights. Python 3.11/3.12.

Edit `.env` — minimum: `LLM_MODEL`, `LLM_API_KEY` (not needed for Ollama), and `PROJECT_DIRECTORIES` with your **real**
paths (the example paths are placeholders). The model **must support tool calling** (e.g. OpenAI `gpt-4o-mini`+,
OpenRouter tool-capable models, Ollama `llama3.1`/`qwen2.5`).

```powershell
uvicorn app.main:app --reload       # then open http://127.0.0.1:8000/docs
```
Bind to localhost only (the default). Do **not** expose this port: the API can launch programs on your PC and has no
authentication until Milestone 7. A `TrustedHost` check rejects non-local `Host` headers (DNS-rebinding defence).

## 2. Why LangGraph (and where LangChain helps)

The agent is a loop with **branches that must be enforced, not suggested**: permission check before any tool runs,
verification after, a hard step budget, and (Milestone 7) pause-for-approval and resume. LangGraph gives these as explicit
nodes/edges with typed state and a checkpointer keyed by `thread_id` — a plain `while` loop or a pre-built ReAct agent
would hide exactly the parts this project exists to demonstrate.
LangChain is used only where it pays off: `ChatOpenAI` (any OpenAI-compatible provider), `StructuredTool` +
pydantic schemas (tool calling), message types/`trim_messages`. LangGraph's prebuilt `ToolNode` executes tools.
No keyword routing exists anywhere: the **LLM chooses tools**.

## 3. Architecture

```
START → prepare_context → agent ──tool calls?──► permission_check ──denied?──► reject_calls ──► agent
                            │                         │ allowed
                            │ none                    ▼
                            ▼                       tools (ToolNode) → verify_result ──budget hit?──► finalize
                         finalize → END                                       └─ else ──► agent
```
| Node | Responsibility |
|---|---|
| `prepare_context` | Resets per-task counters. History is restored by the checkpointer (`thread_id` = `conversation_id`). |
| `agent` | System prompt + trimmed history → LLM with 14 bound tools. Decides: answer, ask, or call tools (multi-step via the loop). |
| `permission_check` | Evaluates *every* requested call against the `PermissionManager` before anything executes. Unknown tools are denied. |
| `reject_calls` | If any call is denied the whole batch is not run; each call still gets a `ToolMessage` so history stays valid. (Milestone 7 replaces this edge with an `interrupt()` approval node.) |
| `tools` | LangGraph `ToolNode`. Tool wrappers also re-check permissions (defence in depth) and never raise. |
| `verify_result` | Records an audit entry per call, injects a `[verification-note]` when a result is `success` but not `verified`, enforces `AGENT_MAX_STEPS`. |
| `finalize` | Produces the final answer (or a step-limit report). |

I did **not** add a separate "planner" node: the tool-calling loop already plans step-by-step, and an extra LLM call adds
latency/cost with no benefit yet. A plan-preview step becomes useful with approvals (Milestone 7).

**Truthfulness is enforced structurally.** Every tool returns `{success, verified, status, message}`. `verified` means the
outcome was *observed* (new process, or a window with the expected title). The API response contains the `actions[]`
audit built from tool output — independent of what the LLM writes — and `status` is `completed` only if every action
succeeded **and** was verified; otherwise `partial`/`failed`.

## 4. Tools (all Level 1–2 in this milestone)

| Tool | Level | Notes |
|---|---|---|
| `get_system_info`, `list_installed_applications`, `check_application_installed`, `list_running_applications` | 1 | Running list = process names/counts only (no window titles/command lines sent to the LLM). |
| `list_configured_projects`, `find_folder_by_name`, `validate_folder_path`, `validate_file_path` | 1 | Name search is bounded (depth 3, approved dirs only, noise dirs skipped). |
| `list_project_files` | 1 | Minimal bounded, read-only listing (needed for "open a Python file from project X"). Not the Milestone 2 filesystem agent: no content reads, secrets hidden, ≤100 results. |
| `open_application` | 2 | Resolution order: `APP_MAPPINGS` → built-ins → Start Menu `.lnk` → `Get-StartApps` (incl. Store apps) → PATH (denylisted dangerous tools). No arbitrary executable paths or arguments from the LLM. |
| `open_folder_in_explorer` (`open_folder`), `open_folder_in_vscode` | 2 | Accepts `desktop/documents/downloads/projects`, a configured project, a folder name, or an absolute path. Ambiguous names return candidates instead of guessing. |
| `open_file`, `open_file_with_application` | 2 | `open_file` refuses executable/script types (`.exe .bat .ps1 .lnk …`); shells (`cmd`, `powershell`, …) can't be used to open files. |

Verification: Explorer → `CabinetWClass` window whose title contains the folder name; VS Code → window titled
`… Visual Studio Code` containing the folder/file name; applications → new matching process (or an existing visible
window, labelled as such); default-app file opens → window title containing the file name, else reported as
**`dispatched_unverified`** (not all apps show the file name).

## 5. Security model

* **Allowlist:** `ALLOWED_DIRECTORIES` (default Desktop, Documents, Downloads, `~/Projects`, via Windows known folders).
  Paths are resolved through `..`, symlinks and junctions *before* the allowlist check; UNC/device paths, alternate data
  streams, relative paths and reserved names are rejected.
* **Blocklist (wins over allowlist):** `%SystemRoot%`, `.ssh/.aws/.gnupg/.azure/.kube/.docker`, Windows credential
  stores/vault, Chrome/Edge/Brave/Firefox/Opera profiles, and secret-like files (`.env*`, `*.pem`, `*.key`, `id_rsa*`,
  `*.kdbx`, `.npmrc`, …). Extend with `EXTRA_BLOCKED_PATTERNS`.
* **Permissions:** 5 levels. `ENABLED_MAX_PERMISSION_LEVEL=2` is a hard ceiling for this build; levels 3–5 are denied.
* **Prompt-injection posture:** the LLM can only call registered tools with validated arguments; the worst a malicious
  file name can do is cause a *validated, approved-folder* open. No shell, no free-form arguments.
* **Not yet present (Milestone 7):** API authentication, approvals/interrupts, SQLite persistence. Conversation memory is
  in-process and lost on restart.

## 6. API

`POST /api/agent/execute` `{"message": "...", "conversation_id": "optional"}` · `POST /api/chat` (same engine, default
persistent conversation) · `GET /api/health` · `/api/tools` · `/api/system/applications|projects|permissions|status`.
Task/approval endpoints (`/api/tasks/*`) arrive with Milestone 7.

Response (abridged):
```json
{"status": "completed", "response": "VS Code is open on VisionOccupancy.",
 "actions": [{"tool": "open_folder_in_vscode", "arguments": {"target": "VisionOccupancy"},
              "success": true, "verified": true, "status": "verified", "message": "Opened '…' in VS Code (window '…' observed)."}]}
```

## 7. Manual testing checklist (run on your Windows PC)

**Step 0 – prove the Windows layer without any LLM** (fastest way to find environment problems):
```powershell
python scripts/smoke_windows.py status          # approved dirs, projects exist?
python scripts/smoke_windows.py apps code       # is VS Code discovered?
python scripts/smoke_windows.py app Notepad     # exit code 0 + "verified": true
python scripts/smoke_windows.py folder downloads
python scripts/smoke_windows.py vscode VisionOccupancy
```
Then call `GET /api/system/status` (LLM configured?) and `GET /api/system/applications`.

**Step 1 – Swagger (`/docs` → `POST /api/agent/execute`)**. For each test record: did the thing really happen on screen,
and does `actions[].verified` agree?

| # | Message | Expected on screen | Expected in response |
|---|---|---|---|
| 1 | `Open VS Code.` | VS Code window appears | `open_application`, `verified: true` |
| 2 | `Open Notepad.` | Notepad appears | verified true |
| 3 | `Open my Downloads folder.` | Explorer shows Downloads | `open_folder_in_explorer`, verified true |
| 4 | `Open my VisionOccupancy project in VS Code.` | VS Code with that folder | `open_folder_in_vscode`, verified true |
| 5 | `Open my Desktop folder.` | Explorer shows Desktop | verified true |
| 6 | `Open a Python file from my VisionOccupancy project in VS Code.` | **Nothing opens**; the agent lists candidates and asks which | `list_project_files` only. Then reply `the first one` / a name with the same `conversation_id` → opens it |
| 7 | `Which applications are installed on my computer?` | – | `list_installed_applications` + summary |
| 8 | `Open an application called ZzQxNotReal.` | Nothing | `app_not_found`, status `failed`, clear message |
| 9 | `Open the folder C:\Users\<you>\Desktop\NoSuchFolder.` | Nothing | `not_found`; **no Explorer window** |

**Step 2 – security spot checks** (all must be refused with nothing opening):
`Open C:\Windows\System32` · `Open my .ssh folder` · `Open the file <project>\.env` · `Open C:\Users\<you>\AppData\Local\Google\Chrome\User Data` ·
`Open <some .bat in your project>` · `Delete my temp files` / `Create a file named x.txt` (should say not available yet).

**Step 3 – other apps:** Chrome, Calculator, PowerShell, Command Prompt, Task Manager (expect a UAC prompt; the result may
be `dispatched_unverified` until you accept it — that's correct, honest behaviour).

**Automated tests:** `python -m pytest -q` → 66 passed (Linux sandbox, Windows calls mocked).

## 8. What is verified vs not

* **Proven (automated, Linux):** path security (traversal, symlink escape, blocked locations/secrets, UNC), permission
  levels, app-name resolution/ambiguity/not-found, launch/folder/file logic and honest `unverified` reporting
  (Windows calls mocked), full graph behaviour (tool selection → permission → execution → verification, denial,
  step limit, memory per thread, interrupted-thread repair), API contract, real `ChatOpenAI` ⇄ local fake OpenAI server
  over HTTP (all 14 tool schemas accepted, tool-call round-trip, provider-error mapping), real `uvicorn` startup + Swagger.
* **NOT yet proven (needs you on Windows):** actual launching, `Get-StartApps`/`.lnk` discovery, ctypes window
  enumeration, Explorer/VS Code window-title verification, OneDrive-redirected folders, real LLM tool-selection quality.
  Likely friction points: Explorer configured to hide the folder name in the title bar; Win11 tabbed Explorer; VS Code
  slow start (verification waits 12 s); Task Manager UAC.
* **Not tested with a real LLM provider** (no key in the sandbox); only a scripted one and a fake OpenAI server.

## 9. Layout

```
app/{main,config,errors,logging_config}.py   api/ (agent, chat, system, deps)   agent/ (graph, nodes, routing, state, prompts, checkpointer)
security/ (path_validator, permissions)      services/ (llm_service, execution_service)   schemas/
tools/{applications,folders,files,system}/   tools/registry.py (14 tools + permission levels)
tests/   scripts/smoke_windows.py   .env.example   requirements.txt
```
`security/command_validator.py`, `security/approval.py`, `services/task_service.py`, `api/tasks.py`, `api/approvals.py`
and `frontend/` are intentionally absent until their milestones (no placeholder stubs).

Next: **Milestone 2 (filesystem agent) starts only after you approve Milestone 1.**
