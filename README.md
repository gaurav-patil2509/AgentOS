# Windows AI Computer Agent

> A secure, local, LangGraph-powered agent that understands natural language and **actually operates your Windows PC**: opening apps, finding and editing files, running approved commands, driving a browser and interacting with the desktop. Every action is permission-checked, human-approved when risky, and **verified** before the agent claims it worked.

![Python](https://img.shields.io/badge/python-3.12-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-backend-009688)
![LangGraph](https://img.shields.io/badge/LangGraph-orchestration-purple)
![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-0078D6)
![Status](https://img.shields.io/badge/status-milestones%201--2%20complete-yellow)

```text
You:    "Open my VisionOccupancy project and find the file that publishes MQTT messages."

Agent:  -> resolves the project folder          (verified: exists, approved)
        -> searches file contents for mqtt.publish
        -> finds publisher.py, line 42
        -> opens it in VS Code                  (verified: VS Code window observed)
        "publisher.py publishes the occupancy count via client.publish(...). I opened it in VS Code."
```

---

## Table of contents

1. [Why this project](#why-this-project)
2. [Feature overview](#feature-overview)
3. [System architecture](#system-architecture)
4. [How a request flows (LangGraph)](#how-a-request-flows-langgraph)
5. [Human-in-the-loop approvals](#human-in-the-loop-approvals)
6. [Security model](#security-model)
7. [Tool catalogue](#tool-catalogue)
8. [Project structure](#project-structure)
9. [Technology stack](#technology-stack)
10. [Getting started](#getting-started)
11. [Configuration](#configuration)
12. [API reference](#api-reference)
13. [Example conversations](#example-conversations)
14. [Testing strategy](#testing-strategy)
15. [Roadmap and milestone status](#roadmap-and-milestone-status)
16. [Design principles](#design-principles)
17. [Integration readiness](#integration-readiness)
18. [Known limitations](#known-limitations)
19. [License](#license)

---

## Why this project

Most "AI agents" are chatbots with a few Python functions. This project aims to be a serious, portfolio-grade example of **agentic AI done responsibly**:

- **The LLM decides, the code enforces.** The model picks tools via structured tool calling. No keyword routing. But a deterministic security layer validates every call before anything touches your machine.
- **No unrestricted shell, no unrestricted filesystem.** Access is limited to approved directories, allowlisted commands and configured applications.
- **Trust, but verify.** Every tool returns `success` *and* `verified`. A launched app is confirmed by an observed window or process; a written file is confirmed by reading it back. The agent is instructed (and the API reports independently) never to claim success without verification.
- **Humans stay in control.** Risky operations pause the workflow using LangGraph `interrupt()` and resume only after an explicit, action-specific approval.
- **Standalone and integrable.** It runs as a local FastAPI service that can later be plugged into a larger assistant.

---

## Feature overview

| Area | Capabilities |
|---|---|
| **Application control** | Discover installed apps (Start Menu, PATH, configured mappings), launch by name, verify launch, inspect running processes, window discovery, focus and activation, close with confirmation |
| **Folders and files (open)** | Open known folders (Desktop, Documents, Downloads, Projects) and configured projects in Explorer or VS Code, open files with the default or a chosen application |
| **Filesystem agent** | List, recursive search by name or extension, content search, paginated reads of large files, metadata, project tree, create, write, rename, move, copy, delete (Recycle Bin) |
| **Terminal agent** | Allowlisted, structured command execution (`python --version`, `pip list`, `pytest`, `git status`, `nvidia-smi`, scripts) with working-directory limits, timeouts, stdout/stderr capture, exit codes, cancellation |
| **Browser agent** | Playwright with a dedicated, isolated profile: navigate, search, read page content, click, fill forms, screenshots, structured extraction |
| **Desktop agent** | Screenshots, window discovery and activation, UI Automation based element interaction (preferred over coordinates), mouse and keyboard input, verified results |
| **Safety** | Five permission levels, directory allowlist, blocked sensitive locations, symlink/junction-safe path validation, secret redaction, per-action approvals |
| **Orchestration** | LangGraph StateGraph with conditional routing, `ToolNode`, checkpointing, interrupt/resume, step limits, error recovery |
| **Interfaces** | FastAPI with Swagger UI (`/docs`), WebSocket/streaming progress, optional React + Vite frontend |

---

## System architecture

```mermaid
flowchart TB
    subgraph Clients
        SW["Swagger UI /docs"]
        FE["React frontend (optional)"]
        EXT["Future: Smart Workplace Assistant"]
    end

    subgraph API["FastAPI service (localhost only)"]
        R1["/api/agent/execute"]
        R2["/api/tasks/... approve, reject, cancel"]
        R3["/api/system/... tools, permissions, status"]
        MW["Trusted-host middleware, auth, error handling"]
    end

    subgraph Core["Agent core (LangGraph)"]
        SVC["AgentService: runs and resumes tasks"]
        GRAPH["StateGraph: plan, check, approve, execute, verify"]
        CP[("Checkpointer: memory now, SQLite later")]
        LLM["LLM provider: OpenAI-compatible (OpenAI, OpenRouter, Ollama, ...)"]
    end

    subgraph Security["Security layer (deterministic, not LLM-controlled)"]
        PM["Permission manager: levels 1-5"]
        PV["Path validator: allowlist, blocklist, symlink and junction safe"]
        CV["Command validator: allowlist and policy"]
        AP["Approval manager"]
    end

    subgraph Tools["Tool registry (structured, typed tools)"]
        T1["Applications"]
        T2["Folders and Files"]
        T3["Filesystem read/write"]
        T4["Terminal"]
        T5["Browser (Playwright)"]
        T6["Desktop (UI Automation)"]
    end

    subgraph OS["Your Windows PC"]
        APPS["Applications and processes"]
        FS["Approved directories"]
        SHELL["Allowlisted commands"]
        WEB["Dedicated browser profile"]
        DESK["Windows desktop"]
    end

    Clients --> MW --> API
    R1 --> SVC
    R2 --> SVC
    SVC <--> GRAPH
    GRAPH <--> CP
    GRAPH <--> LLM
    GRAPH --> PM
    GRAPH --> AP
    GRAPH --> Tools
    Tools --> PV
    T4 --> CV
    T1 --> APPS
    T2 --> FS
    T3 --> FS
    T4 --> SHELL
    T5 --> WEB
    T6 --> DESK
```

### Layers at a glance

| Layer | Responsibility |
|---|---|
| **API** (`app/api`) | HTTP interface, request/response schemas, error mapping, host protection |
| **Service** (`app/services`) | Builds the LLM client, owns the compiled graph, runs tasks, handles pause/resume, timeouts and thread repair |
| **Agent** (`app/agent`) | LangGraph state, nodes, routing functions, system prompt, checkpointer factory |
| **Security** (`app/security`) | Permission levels, path and command validation, approval logic. Pure code, never delegated to the LLM |
| **Tools** (`app/tools`) | Typed, side-effecting capabilities. Each returns a uniform `ToolResult` |
| **OS** | Real Windows APIs: Start Menu shortcuts, `os.startfile`, `psutil`, Win32 window enumeration, UI Automation, Playwright |

---

## How a request flows (LangGraph)

One primary agent graph with modular tool groups. Multiple agents are only introduced if they bring a clear benefit.

```mermaid
flowchart TD
    S([START]) --> PC["prepare_context: reset per-task counters"]
    PC --> A["agent: LLM understands, plans, selects tools"]
    A -->|"tool calls requested"| PK["permission_check"]
    A -->|"no tool calls"| F["finalize"]
    PK -->|"denied"| RJ["reject_calls"]
    PK -->|"needs approval"| HA["human_approval (interrupt)"]
    PK -->|"allowed"| T["tools (ToolNode executes)"]
    HA -->|"approved"| T
    HA -->|"rejected"| RJ
    RJ --> A
    T --> V["verify_result: audit trail, unverified flags, step budget"]
    V -->|"more steps needed"| A
    V -->|"step limit reached"| F
    F --> E([END])
```

### What each node does

| Node | Purpose |
|---|---|
| `prepare_context` | Resets per-task counters; conversation history is restored automatically by the checkpointer |
| `agent` | Sends the trimmed history plus the system prompt to the LLM with all tools bound. The **LLM** decides which tools to call (or answers directly) |
| `permission_check` | Evaluates every requested call against the permission manager. Outcomes: allow, require approval, deny. Also blocks multiple write operations in a single step to avoid races |
| `human_approval` | Calls LangGraph `interrupt()`. The graph pauses, its state is checkpointed, and the API returns `awaiting_approval`. Resumed with `Command(resume=...)` |
| `reject_calls` | Turns denials or rejections into valid `ToolMessage`s so the LLM can explain and adapt, never retrying a rejected action on its own |
| `tools` | LangGraph's prebuilt `ToolNode`. Executes the approved calls |
| `verify_result` | Records ground-truth outcomes, flags success without verification, enforces the maximum step budget |
| `finalize` | Produces the final natural-language answer (or a safe summary if the step limit was hit) |

### Why LangGraph, and where LangChain fits

- **LangGraph** provides explicit control flow (conditional edges), durable state, checkpointing, and first-class **interrupt/resume**. Those are exactly what a computer-control agent needs for approvals and recovery. A plain ReAct loop cannot pause mid-run in a controlled way.
- **LangChain** is used where it adds real value and nowhere else: message types, `StructuredTool` and tool-calling schemas, the OpenAI-compatible chat model wrapper, and message trimming.

### State

```python
class AgentState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]   # conversation (checkpointed per thread)
    task_id: str
    steps: int
    denials: list[dict]
    pending_approval: dict | None                         # set while waiting for a human
    actions: Annotated[list[dict], operator.add]          # audit trail of tool outcomes
    final_response: str | None
    stop_reason: str | None
```

---

## Human-in-the-loop approvals

```mermaid
sequenceDiagram
    participant U as User (Swagger or UI)
    participant API as FastAPI
    participant G as LangGraph
    participant S as Security
    participant T as Tool

    U->>API: POST /api/agent/execute "Create experiments/test_model.py"
    API->>G: run task
    G->>G: agent selects create_file
    G->>S: permission_check
    S-->>G: REQUIRE_APPROVAL (level 3)
    G->>G: human_approval calls interrupt(), state checkpointed
    G-->>API: paused
    API-->>U: status awaiting_approval, approval_id, exact arguments
    U->>API: POST /api/tasks/{id}/approve {approval_id}
    API->>G: resume with Command(resume=approved)
    G->>T: create_file executes
    T-->>G: verified by reading the file back
    G-->>API: final answer plus audit trail
    API-->>U: status completed
```

Rules:

- An approval is **bound to one specific action** through its `approval_id`. It is single-use and never carries over to later actions.
- The human sees the exact tool and arguments (long text is shortened for display, but the tool receives the full content).
- `delete_file` always requires approval, even if you configure automatic approval for writes.
- Rejecting an action tells the agent, which will not retry it unless asked again.

---

## Security model

### Permission levels

| Level | Name | Examples | Default behaviour |
|---|---|---|---|
| 1 | READ | List, search, read, inspect apps | Automatic (inside approved directories) |
| 2 | APPLICATION_CONTROL | Open apps, folders, files, approved websites | Automatic for configured or discovered apps |
| 3 | WRITE | Create, edit, rename, move, copy, delete | **Requires approval** |
| 4 | COMMAND_EXECUTION | Run tests, scripts, allowlisted commands | **Requires approval** unless the command policy allows it |
| 5 | PRIVILEGED | Admin operations, services, installs | **Disabled.** Never needed for normal operation |

Two settings control this: `ENABLED_MAX_PERMISSION_LEVEL` (hard ceiling, anything above is denied) and `AUTO_APPROVE_MAX_LEVEL` (levels at or below run without asking).

### Defence in depth

1. **Directory allowlist.** Default approved roots: Desktop, Documents, Downloads, `~/Projects` (resolved via Windows known folders so OneDrive-redirected folders work). Add or remove through config.
2. **Blocked locations.** Windows system directories, `.ssh`, `.aws`, `.gnupg`, `.azure`, `.kube`, `.docker`, credential and vault stores, browser profiles, recycle bin.
3. **Protected file names.** `.env`, `.env.*`, `*.pem`, `*.key`, `id_rsa*`, `*.kdbx`, `.npmrc`, `.pypirc`, `.git-credentials` and more are invisible to listings, search and reads.
4. **Path hardening.** Absolute paths only; `..` traversal, UNC and device paths, NTFS alternate data streams, reserved device names are rejected. Paths are resolved through **symlinks and junctions** before the allowlist check. Searches never follow links.
5. **Write guards.** No overwriting by create, rename or move. No creation of executable or script types (`.exe .bat .ps1 .vbs .msi .lnk ...`). `.git` internals are untouchable. Approved roots themselves cannot be renamed, moved or deleted. Deletes go to the Recycle Bin.
6. **Executable safety.** Opening `.exe`, `.bat`, `.ps1`, `.lnk` etc. with the default handler is refused. Shells and script hosts cannot be used as "open with" applications.
7. **Secret redaction.** Obvious credentials in file content (`API_KEY = ...`, `sk-...`, `ghp_...`) are masked before text reaches the LLM.
8. **Bounded operations.** Result limits, pagination, byte and line caps, file-size ceilings, time budgets on searches, copy size limits.
9. **Prompt-injection stance.** Tool output and file contents are treated as data. Only the user instructs the agent. Denials are final and the agent must not work around them.
10. **Network exposure.** Binds to localhost; trusted-host middleware mitigates DNS-rebinding against a local server that can launch programs. Authentication and API hardening arrive in the final milestone.
11. **No admin required.** The agent runs as your normal user.

### Verification

`ToolResult` always carries:

```json
{
  "success": true,
  "verified": true,
  "status": "verified",
  "message": "Opened 'VisionOccupancy' in VS Code (window 'VisionOccupancy - Visual Studio Code' observed).",
  "data": {"verification_method": "window_title"}
}
```

If an action is dispatched but cannot be confirmed, the result is `success=true, verified=false`, and the API reports status `partial` rather than pretending it worked.

---

## Tool catalogue

Permission level in brackets. Tools marked *(planned)* belong to upcoming milestones.

**System and discovery** (L1): `get_system_info`, `list_installed_applications`, `check_application_installed`, `list_running_applications`, `list_configured_projects`, `find_folder_by_name`, `validate_folder_path`, `validate_file_path`, `list_project_files`

**Opening** (L2): `open_application`, `open_folder_in_explorer`, `open_folder_in_vscode`, `open_file`, `open_file_with_application`

**Filesystem read** (L1): `list_directory`, `search_files`, `search_file_content`, `read_file`, `get_file_metadata`, `project_tree`

**Filesystem write** (L3, approval): `create_directory`, `create_file`, `write_file`, `rename_file`, `move_file`, `copy_file`, `delete_file` (always asks)

**Application management** *(planned, M3)*: list windows, window titles, activate/focus, close application with confirmation

**Terminal** *(planned, M4, L4)*: allowlisted structured commands, git status/log, pytest, pip list, nvidia-smi, run script, package install (approval)

**Browser** *(planned, M5)*: open, navigate, search, read page, click, fill form, screenshot, extract structured data

**Desktop** *(planned, M6)*: screenshot, window discovery/activation, UI Automation element inspection and interaction, keyboard and mouse input, verified results

---

## Project structure

```text
windows-ai-agent/
├── app/
│   ├── main.py                      # FastAPI app factory, middleware, error handlers
│   ├── config.py                    # Pydantic settings (everything from .env)
│   ├── errors.py, logging_config.py
│   ├── api/
│   │   ├── agent.py                 # POST /api/agent/execute
│   │   ├── tasks.py                 # pending, approve, reject (cancel planned)
│   │   ├── system.py                # health, tools, applications, permissions, status
│   │   ├── chat.py, deps.py
│   ├── agent/
│   │   ├── graph.py                 # StateGraph assembly
│   │   ├── state.py                 # AgentState
│   │   ├── nodes.py                 # prepare, agent, permission, approval, reject, verify, finalize
│   │   ├── routing.py               # conditional edge functions
│   │   ├── prompts.py               # system prompt
│   │   └── checkpointer.py          # MemorySaver now, SQLite in M7
│   ├── tools/
│   │   ├── registry.py              # typed tool specs, permission levels, uniform execution wrapper
│   │   ├── results.py, context.py
│   │   ├── applications/            # discovery, launcher, processes, Win32 windows
│   │   ├── folders/                 # resolve, open in Explorer / VS Code
│   │   ├── files/                   # open files, fsutil, reader, writer
│   │   ├── system/                  # system info, Windows known folders
│   │   ├── terminal/                # (planned) structured command execution
│   │   ├── browser/                 # (planned) Playwright
│   │   └── desktop/                 # (planned) UI Automation, input, screenshots
│   ├── security/
│   │   ├── permissions.py           # levels and decisions
│   │   ├── path_validator.py        # allowlist, blocklist, link-safe validation
│   │   ├── command_validator.py     # (planned) command policy
│   │   └── approval.py              # (planned) approval history and policy
│   ├── services/
│   │   ├── llm_service.py           # provider-independent chat model and error mapping
│   │   └── execution_service.py     # run, pause, resume, repair, timeouts
│   ├── database/, models/           # (planned) SQLite persistence
│   └── schemas/                     # Pydantic request/response models
├── frontend/                        # (planned) React + Vite
├── tests/                           # pytest suite (mocked OS actions + temp dirs)
├── scripts/smoke_windows.py         # real-Windows smoke test
├── .env.example
├── requirements.txt
└── README.md
```

---

## Technology stack

| Concern | Choice |
|---|---|
| Language | Python 3.12 (3.11 supported) |
| API | FastAPI, Uvicorn, Pydantic v2, pydantic-settings |
| Orchestration | LangGraph (StateGraph, ToolNode, checkpointing, interrupt/resume) |
| LLM abstraction | LangChain Core and `langchain-openai` (OpenAI-compatible endpoints) |
| Windows integration | `os.startfile`, `ctypes` (known folders, Win32 windows), `psutil`; later `pywinauto`, PyAutoGUI, UI Automation |
| Browser | Playwright (dedicated profile) |
| Persistence | SQLite (LangGraph checkpointer, task and approval history) |
| Safe deletion | `send2trash` |
| Testing | pytest, httpx |
| Frontend (optional) | React + Vite |

No Docker: the agent must run on the real Windows desktop.

---

## Getting started

### Prerequisites

- Windows 10 or 11
- Python 3.11 or 3.12
- An LLM endpoint that supports **tool/function calling** (OpenAI, OpenRouter, Ollama with a tool-capable model, or any OpenAI-compatible API)

### Install

```powershell
git clone https://github.com/<your-username>/windows-ai-agent.git
cd windows-ai-agent
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
```

Edit `.env` (see [Configuration](#configuration)): set at least `LLM_MODEL`, `LLM_API_KEY` (not needed for Ollama) and your `PROJECT_DIRECTORIES`.

### Run

```powershell
uvicorn app.main:app --reload
```

Open **http://127.0.0.1:8000/docs** and try `POST /api/agent/execute`:

```json
{ "message": "Open VS Code" }
```

### Run the tests

```powershell
pytest
python scripts/smoke_windows.py   # real Windows interaction
```

---

## Configuration

All configuration comes from environment variables or `.env`. Nothing is hardcoded.

| Variable | Purpose | Default |
|---|---|---|
| `LLM_PROVIDER` | `openai`, `openrouter`, `ollama`, or other compatible | `openai` |
| `LLM_BASE_URL` | Endpoint (provider default if empty) | provider default |
| `LLM_API_KEY` | API key (not required for local providers) | empty |
| `LLM_MODEL` | Model name (must support tool calling) | required |
| `LLM_TEMPERATURE` | Sampling temperature | `0` |
| `ALLOWED_DIRECTORIES` | `;`-separated approved roots | Desktop, Documents, Downloads, `~/Projects` |
| `PROJECT_DIRECTORIES` | JSON map of project name to path | `{}` |
| `APP_MAPPINGS` | JSON overrides for application paths, aliases, process names | `{}` |
| `ENABLED_MAX_PERMISSION_LEVEL` | Hard ceiling (1 to 5) | `3` |
| `AUTO_APPROVE_MAX_LEVEL` | Levels at or below run without asking | `2` |
| `AGENT_MAX_STEPS` | Tool rounds per task | `8` |
| `AGENT_TIMEOUT_SECONDS` | Wall-clock limit per task | `120` |
| `LAUNCH_VERIFY_TIMEOUT_SECONDS` | How long to wait to observe a launch | `8` |
| `FS_*` | Read, search, write and copy limits | see `.env.example` |
| `LOG_LEVEL`, `LOG_FILE` | Logging | `INFO` |

Example project mapping:

```env
PROJECT_DIRECTORIES={"VisionOccupancy": "C:/Users/you/Desktop/VisionOccupancy", "LinkVault": "C:/Users/you/Desktop/LinkVault"}
```

---

## API reference

| Method and path | Description | Milestone |
|---|---|---|
| `POST /api/agent/execute` | Run a natural-language instruction | 1 |
| `GET /api/health` | Liveness | 1 |
| `GET /api/tools` | Tools, permission levels, approval requirement | 1 |
| `GET /api/system/applications` | Discoverable applications | 1 |
| `GET /api/system/projects` | Configured projects and their status | 1 |
| `GET /api/system/permissions` | Levels, approved directories, blocklists | 1 |
| `GET /api/system/status` | Runtime status (never exposes secrets) | 1 |
| `GET /api/tasks/pending` | Actions waiting for approval | 2 |
| `POST /api/tasks/{task_id}/approve` | Approve the waiting action (needs `approval_id`) | 2 |
| `POST /api/tasks/{task_id}/reject` | Reject the waiting action | 2 |
| `GET /api/tasks/{task_id}` | Task details and history | 7 |
| `POST /api/tasks/{task_id}/cancel` | Cancel a running task | 7 |
| `WS /api/ws` or streaming | Live progress | 7 |

### Response shape

```json
{
  "task_id": "…",
  "conversation_id": "…",
  "status": "completed | partial | failed | awaiting_approval",
  "response": "Natural-language answer",
  "actions": [
    {"tool": "open_application", "arguments": {"name": "Notepad"},
     "success": true, "verified": true, "status": "verified", "message": "…"}
  ],
  "approval": null,
  "steps": 1,
  "duration_ms": 1840
}
```

`actions` is a **ground-truth audit trail** independent of the LLM's wording. Reuse `conversation_id` to continue a conversation.

---

## Example conversations

| You say | What happens |
|---|---|
| "Open VS Code." | Resolves the executable or shortcut, launches, verifies the process or window |
| "Open my Downloads folder." | Resolves the known folder, validates it, opens Explorer, verifies the window |
| "Open my VisionOccupancy project in VS Code." | Resolves the configured project, opens it, verifies the window title |
| "Open a Python file from VisionOccupancy." | Lists candidates; if several match, **asks which one** instead of guessing |
| "Find where `mqtt.publish` is used." | Content search with file and line numbers |
| "Explain the structure of my project." | Builds a tree, reads key files, summarises |
| "Create a folder named experiments." | Pauses for approval, creates it, verifies it exists |
| "Delete all temporary files in this folder." | Lists exactly what will be deleted, waits for approval, moves to Recycle Bin |
| "Run pytest in VisionOccupancy." | *(M4)* Runs the allowlisted command with timeout and captures output |
| "Install a Python package." | *(M4)* Shows the exact command, waits for approval, runs, verifies |
| "Open Chrome and go to the LangGraph docs." | *(M5)* Playwright, dedicated profile |
| "Take a screenshot and tell me what is open." | *(M6)* Captures the desktop and describes it |
| "Open an app that does not exist." | Clear "application not found" result with suggestions |

---

## Testing strategy

- **Unit tests** for path validation, permission decisions, filesystem reads and writes (temporary directories only, never your real files).
- **Graph tests** with a scripted fake LLM: tool selection, routing, permission denial, step limits, memory across requests, interrupted-thread repair.
- **Approval tests**: pause before execution, approve, reject, wrong or replayed `approval_id`, per-action approval, delete always asks, one write per step.
- **API tests** through FastAPI's `TestClient`, plus an OpenAI wire-format test against a local fake server.
- **Security tests**: traversal, symlink escape, protected files, executable blocking, secret redaction, copy limits.
- **Manual Windows checklist** per milestone. Mocked tests never replace real launches of VS Code, Notepad or Explorer, and results are reported separately.

---

## Roadmap and milestone status

| # | Milestone | Scope | Status |
|---|---|---|---|
| 1 | **Functional Windows foundation** | FastAPI, LangGraph agent, LLM integration, app/folder/file opening, discovery, verification, permission manager, path validator | ✅ Complete |
| 2 | **Intelligent filesystem agent** | List, search (name, extension, content), paged reads, metadata, project tree, create, write, rename, move, copy, delete, write approvals | ✅ Complete |
| 3 | **Advanced application control** | Running apps, window titles, focus/activate, close with confirmation, open file with specific app | 🔜 Planned |
| 4 | **Terminal agent** | Command allowlist and policy, structured execution, timeouts, cancellation, execution logs, approvals | 🔜 Planned |
| 5 | **Browser agent** | Playwright, dedicated profile, navigation, search, extraction, forms, screenshots | 🔜 Planned |
| 6 | **Desktop interaction agent** | Screenshots, UI Automation, mouse and keyboard, multi-step desktop workflows, verification | 🔜 Planned |
| 7 | **HITL, memory and hardening** | SQLite checkpointing, approval history, resume after restart, auth, structured logging, retries, optional React UI, integration docs | 🔜 Planned |

Each milestone is independently testable, builds on the previous one and keeps backward compatibility.

---

## Design principles

1. **LLM chooses, code enforces.** Structured tool calling, deterministic policy.
2. **Least privilege.** Small allowlists, explicit permission levels, no admin.
3. **Verify, don't assume.** Unverified results are reported honestly.
4. **Ask before changing things.** Approvals are explicit and action-specific.
5. **Bounded everything.** Steps, time, output size, scan size, copy size.
6. **Fail clearly.** Meaningful errors (`folder_not_found`, `outside_allowed_directories`, `app_not_found`) rather than silent guesses.
7. **Ask instead of guessing.** Ambiguous targets return candidates and a clarification question.
8. **Modular and swappable.** LLM provider, checkpointer, tool groups and UI can change independently.

---

## Integration readiness

The agent is designed as a **standalone computer-control service** that another FastAPI application (for example a Smart Workplace Assistant) can call:

- Stable HTTP contract: `POST /api/agent/execute`, task and approval endpoints, tool and permission introspection.
- No shared state or imports with other projects; configuration is entirely environment-based.
- Approvals can be surfaced inside a host application's own UI by calling the approve and reject endpoints.
- A tool registry that can later expose individual tools to a parent agent.

Integration is intentionally **not** implemented yet; interface documentation will be completed in the final milestone.

---

## Known limitations

- Windows only (by design). Tests that touch OS behaviour are mocked on other platforms.
- Pending approvals and conversation memory are in-memory until Milestone 7 adds SQLite persistence.
- Search and file reading target text files; binary formats are skipped.
- Window-title based verification cannot confirm every application (some do not show file names). Those cases are reported as `verified=false`.
- Quality depends on the LLM's tool-calling ability; use a model with reliable function calling.

---

## License

Add a `LICENSE` file (for example MIT) before publishing.

---

*Built as a practical exploration of production-minded Agentic AI: LangGraph orchestration, safe tool use, human-in-the-loop control and verified real-world actions.*