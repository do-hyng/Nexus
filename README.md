<div align="center">

<img src="docs/images/prism.svg" width="92" height="92" alt="Nexus" />

<h1 align="center">Nexus</h1>

**English** · [한국어](README.ko.md)

**Switch between Codex, Claude Code and Antigravity in one chat, or put them to work together.**

<a href="https://github.com/do-hyng/Nexus/releases/download/v0.7.2/Nexus-v0.7.2-Setup.msi"><img src="docs/images/windows.svg" height="50" alt="Windows installer" /></a> &nbsp; <a href="https://github.com/do-hyng/Nexus/releases/download/v0.7.2/Nexus-v0.7.2-portable-x64.zip"><img src="docs/images/portable.svg" height="50" alt="Portable ZIP" /></a>

Windows x64 &nbsp;·&nbsp; English and Korean &nbsp;·&nbsp; Unsigned downloads &nbsp;·&nbsp; [SHA-256](https://github.com/do-hyng/Nexus/releases/download/v0.7.2/SHA256SUMS.txt)

[![Nexus v0.7.2](docs/images/version.svg)](https://github.com/do-hyng/Nexus/releases/latest) [![Windows CI](https://github.com/do-hyng/Nexus/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/do-hyng/Nexus/actions/workflows/ci.yml) [![Installation and use only](docs/images/usage.svg)](LICENSE.md)

**[Features](#what-you-can-do-in-nexus) · [Quick start](#quick-start) · [How it works](#how-it-works) · [Switching AIs](#switching-ais) · [User guide](nexus_desktop/README.md) · [Release notes](docs/releases/v0.7.2.md)**

</div>

Nexus is a Windows app that runs the official AI coding clients installed on your PC. Connect one service to get started, or let your **main AI** delegate parts of a task to other services and bring their work together in one answer.

![A sample Nexus chat with grouped commands, file edits, helper reports and token counts](docs/images/workspace.png)

*English interface with sample chats and simulated results. Switch to Korean in **Settings → Display and input → App language**.*

## What you can do in Nexus

| Goal | How it works |
| --- | --- |
| [Ask all three AIs at once](nexus_desktop/README.md#let-all-three-ais-work-together) | Codex, Claude Code and Antigravity propose solutions and review each other’s ideas. You choose which AI leads. |
| [Split a task among AIs](#how-it-works) | The main AI can assign code and documentation to helpers and combine their reports. You can also use different models from the same service. |
| [Continue with another AI](#switching-ais) | Switch from Codex to Claude Code and back. Nexus fills in the turns each one missed, and the main AI can look up an earlier decision in the chat. |
| [Choose who does what](#roles-and-permissions) | Pick a service, model and reasoning effort for each role, or let the main AI choose. Research and review stay read-only. |
| [Reuse a helper](nexus_desktop/README.md#reuse-helper-sessions) | By default, code and documentation helpers can continue in the same open chat, even if you switch the main AI. With full history on, a replacement can pick up work from the same role even after a long gap. |
| [See who did the work](#everyday-use) | Inspect changed lines, commands, time and reported tokens for the main AI and its helpers. Check how much of each subscription remains. |

## Quick start

1. **Install Nexus.** Run the Windows installer, or extract the entire portable ZIP and open `Nexus.exe`. Python and Qt are included.
2. **Choose a folder.** Start with a new, empty folder. The AIs work directly in it.
3. **Connect a service.** Install at least one official client from the table below. Turn it on in **Settings → Connections** and sign in through its own login window.
4. **Try a first task.** Send this request and follow the work in the chat.

> Build a calendar app with a month filter. Add tests, review the changes, and write README.md.

| Official client | Command | Sign in with |
| --- | --- | --- |
| [Codex](https://developers.openai.com/codex/cli/) | `codex` | ChatGPT |
| [Claude Code](https://code.claude.com/docs/en/setup) | `claude` | Claude subscription |
| [Antigravity](https://antigravity.google/docs/cli/) | `agy` | Google account |

Nexus uses these sign-ins and doesn’t accept API keys. A service that works on your task may receive your request, relevant files and instructions from the main AI. If a client asks for approval, check the command or edit before allowing it. Approved changes apply to the files in your folder.

<details>
<summary>Example calendar task with all three services enabled and the initial settings</summary>

Select **Nexus → Auto** below the message box. If **Main AI** is set to **Auto** in Settings, Nexus picks the first enabled service in this order — Codex, Claude Code, Antigravity. Here’s what happens if the main AI delegates the code and documentation.

```mermaid
flowchart TD
    U["Build and test the calendar"] --> M["Main AI · Codex by default"]
    M --> C["Code · Claude Code"]
    M --> D["Documents · Antigravity"]
    C --> F["Main AI checks the results"]
    D --> F
```

</details>

## How it works

**Codex, Claude Code and Antigravity can each lead the work.** Use the menu below the message box to choose how they work.

- **Nexus → Auto** uses the main AI and helper roles in **Settings → Nexus → Auto**. For example, **Nexus · Codex** means Codex leads the team.
- **Nexus → Assemble** requires all three services. Each receives the same request and relevant chat history, proposes a solution independently, reviews the other proposals and responds to objections. The discussion is read-only and uses more of each service’s allowance. Choose one lead and set each service’s model and effort in **Settings → Nexus → Assemble**.
- **Pick a model under Codex, Claude or Antigravity** to use it directly. Nexus helpers stay off, even for roles set to **Always**. The client can still use its own tools and subagents.

Switching modes keeps your chat history, search and permissions. In Assemble, the lead summarizes the discussion and can carry out requested changes using the chat’s permissions and your usual helper assignments.

**The main AI and a helper can use different models from the same service.** For example, choose Claude Code for both the main AI and research, then pick a different model for each. Even if you pick the same model twice, the helper works in a separate session. See [Inside Nexus](#inside-nexus) for the files behind this workflow.

When you ask for two independent checks, the main AI can send the same research question to different services or models. Each returns its own report. Repeating the same request to the same researcher while it is running shares the work.

```mermaid
flowchart TD
    U["Your request"] --> M["Selected main AI<br/>Codex, Claude Code<br/>or Antigravity"]
    K["Nexus chat history<br/>Your instructions and search"] -->|Summary of missed turns| M
    M -->|Work directly| A["Main AI’s own tools<br/>and subagents"]
    M -->|Delegate in Nexus mode| N["Nexus checks access<br/>Code, documents,<br/>research or review"]
    N --> S["Same service<br/>Same or different model"]
    N --> D["Another service<br/>One of its models"]
    S --> H["Nexus helpers<br/>One session per helper"]
    D --> H
    K -->|Your instructions and excerpts| H
    H -->|As needed| B["Helper’s own subagents"]
    H --> R["Helper reports"]
    B --> R
    A --> F["Main AI gathers results"]
    R --> F
    F --> O["Answer and changed files"]
    R -->|One helper finishes the whole request| O
```

When a single code or documentation helper can finish your entire request, the main AI can let that helper answer you directly. The reply shows who wrote it. This works with any of the three services in either role, even when both use the same service. The main AI still handles requests with multiple parts, follow-ups during the work or required review.

Here are three example configurations. A and B stand for different models within a service. Your options depend on the connected services and your accounts.

| Main AI | Code | Documents | Research | Review |
| --- | --- | --- | --- | --- |
| **Codex A** | Claude Code | Antigravity | Codex B | Auto |
| **Claude Code A** | Codex | Antigravity | Claude Code B | Auto |
| **Antigravity A** | Claude Code | Codex | Antigravity A | Auto |

- **Work in parallel.** The main AI can keep testing while helpers edit separate files. Nexus queues writers whose assigned files overlap or are unspecified. Review waits for the relevant edits to finish.
- **Check the result.** Each helper stays folded in one line. Open it at any time to see its model, its messages and every step in full. A completed report tells you the helper finished. The main AI still needs to check the work.
- **Use each client’s own subagents.** The main AI and helpers can use them within their permissions. Only the main AI can assign work to Nexus helpers.

<details>
<summary>How does Nexus connect to the official clients?</summary>

Nexus runs the selected client on your PC. It connects to the main AI through Codex `app-server`, Claude Code `stream-json` or Antigravity `ACP`. Each client manages its sign-in and sessions.

When the main AI calls `delegate` with a role and assignment, Nexus checks the model and permissions and starts a helper in a separate session. The main AI can get the result immediately or keep working and use `collect` later. With `recall`, the main AI can look up earlier parts of this chat.

</details>

## Switching AIs

**One Nexus chat can span several independent client sessions.** Each official client manages its own context limit and summarization. Nexus tracks where each session left off, whatever model, effort, permission or helper settings you change. When you switch to another AI, it gets the turns it missed. When you return, the first one resumes its own session. A handover can include passwords or tokens from recorded messages, even when Nexus masked them in the progress view.

If you sign in with another account for a service, the chat continues with that account. Earlier messages may be shared with it. Nexus clears that service’s old balances and checks the new account. If the client confirms that its copy of the conversation is gone, Nexus starts a new session with the history it still has.

This time, choose **Antigravity as the main AI** to design the calendar. Switch to Claude Code to build it, then to Codex for a review. When you return to Antigravity, it can use the review to fix the bug.

```mermaid
flowchart TD
    C["1 · Antigravity<br/>Design the calendar"] -->|Design turns| L["2 · Claude Code<br/>Add the month filter"]
    L -->|Design and implementation| G["3 · Codex<br/>Find a date bug"]
    G --> H["Nexus collects<br/>turns 2 and 3"]
    C -->|Resume session| M["4 · Antigravity<br/>Fix the date bug"]
    H -->|Changes and review| M
    M -->|Lookup if needed| R["This chat’s history"]
    R -->|Matching passages| M
```

To try it, tell the main AI “Let’s show weekends in blue.” After the reply, select a model from another service below the message box and ask “Which color did we choose for weekends? Check that the calendar uses it.”

<details>
<summary>What gets saved, how much travels and when a client starts a new session</summary>

- **History.** Nexus encrypts saved chat content on this PC using your Windows account. With **Settings → Workspace and chats → Save full chat history** off, only recovery summaries of up to four recent exchanges are available for past turns. Existing records stay on disk.
- **Handover.** Nexus normally passes on missed turns in full up to about 49,500 characters. When you name a file or setting and history search is available, Nexus can use the returning model’s last context estimate to shorten older answers that do not mention it. It keeps your messages and the latest two exchanges intact in this step. Beyond that, Nexus sends a summary of about a third of that size. It gives recent turns more space and lists your older requests. The main AI can look up the rest in the history. A lookup uses more tokens.
- **Helpers.** A helper gets its assignment, your custom instructions and short excerpts from up to two recent exchanges, the current request and completed reports. With full history on, a new code or documentation helper can also receive excerpts from earlier requests, reports for its role and changed paths. The main AI can attach your messages from a specific earlier turn. Only the main AI can search, and only within this chat.
- **Client subagents.** With full history on, Nexus can pass along the counts of completed and unconfirmed tasks and the changed paths a client confirms. Each client keeps its own subagent sessions and private reasoning.
- **Main sessions.** Each service normally keeps one main session per chat. Codex fixes its helper tool when a session starts, so enabling another helper role can start a new Codex session with a handover. Nexus says so when that happens.

See the [guide](nexus_desktop/README.md#switching-ais-in-a-chat) and [session architecture](docs/ARCHITECTURE.md#one-chat-several-ais).

</details>

## Roles and permissions

In **Settings → Nexus → Auto**, choose who handles **code**, **documents**, **research** and **review** in Nexus mode. For each role, select a service, then choose a model and effort where available. Leave the model or effort on **Auto** to let the main AI choose among allowed options. Changes to role assignments during a task apply to the next request.

- **Choose a service.** You can select the main AI’s service for any helper role. Changing the main AI later keeps your saved role assignments.
- **Leave the service on Auto.** Code, documents and research use other services. Review favors a service that didn’t edit the files and can use the main AI’s service in a separate session when eligible.

| Role setting | What happens |
| --- | --- |
| **When needed** (default) | The main AI decides whether to delegate. Small jobs can stay with it. |
| **Always** | Nexus tells the main AI to delegate even small jobs in this role and ask you first if the assigned AI is unavailable. The main AI must still make the call. |
| **Never** | Nexus disables helpers for this role. |

Helpers inherit at most the main AI’s access. **Research and review are always read-only.** They’re the only helper roles available in a read-only chat.

<details>
<summary>How many helpers can run and how permissions work</summary>

Nexus can run up to four helpers at once, one each for Codex and Claude Code and two for Antigravity. A request allows up to six helper jobs, including at most one review. Turn off **Work side by side** to run them one at a time.

| Permission | What it allows |
| --- | --- |
| **Auto** (default) | The client decides when to ask. Some actions, including deletions, may proceed without a prompt. |
| **Ask for approval** | You approve or decline the actions the official client asks about. |
| **Read-only** | Inspect files, answer questions and plan without editing files. |
| **Full access** | Requires separate confirmation. Commands and edits can run outside the project. Some actions may still need approval. |

Each service handles approvals differently. See [Permissions](nexus_desktop/README.md#permissions).

</details>

## Everyday use

| Task | How |
| --- | --- |
| Continue after a service hits its limit | Choose a model from another service below the message box and ask it to continue. Nexus passes along the status and progress of the interrupted task. |
| Change models mid-task | Select the AI, model, effort or permission below the message box. The current task keeps its settings. A message sent with changed settings waits for the next turn. |
| Add instructions | In Assemble, new messages wait for the next turn. In other modes, press **Enter** with the same settings. Codex and Claude Code can take follow-ups during work. Antigravity handles them after its current reply. If you stop first, undelivered follow-ups go with your next message. |
| Add files and pictures | Drop them on the window, or paste a picture with **Ctrl+V**. A picture appears as `[Image #1]` and any other file as its full path. |
| Answer a question | The choices take the place of the message box. Use **↑** and **↓** with **Enter**, a number or a click, or type your own answer if the question allows it. To start an answer with a number, go to the answer line first. Your draft returns afterwards. |
| Use slash commands | Type `/` to choose `/permissions`, `/compact`, `/tokens` or `/model`. Nexus blocks other slash commands. For a review, type “review the code”. |
| Choose a model | Type `/model` and press **Enter**. Under **Nexus**, select **Auto** or **Assemble**. To use a model directly, open **Codex**, **Claude** or **Antigravity** and pick a model. |
| Show or hide live token counts | Type `/tokens` on its own, even during a task. Each use switches the display on or off and confirms the new setting in the chat. Nexus remembers this choice for all chats. The timer and final counts stay visible. |
| Stop and continue | **Esc** ends the task and its helpers. Edits stay on disk. If a permission prompt is open, the first **Esc** declines it and a second one ends the task. |
| [Retry an interrupted step](nexus_desktop/README.md#continue-a-task) | Check the files, then use **Retry interrupted step** above the input. Retry keeps the original mode, main model and effort. It uses current permissions and, in Nexus mode, current helper settings. For Assemble, Nexus reuses completed contributions when the record is available. If saving fails, Nexus retries the save without running the AI again. |
| Set rules for every chat | Write them under **Settings → Nexus → All chats → Custom instructions**. Every main AI and helper follows them, and a change also reaches chats that are already open. |
| Shorten a long chat | Send `/compact` on its own to summarize the selected AI’s conversation and keep any retry. [Text after the command works differently for each AI](nexus_desktop/README.md#shorten-a-long-chat). |
| Work in several chats | Run separate chats in the same project at once. They share the files. For independent edits, open a different folder or an existing Git worktree. |
| Check usage | The timer shows one count at a time. Input starts at ↑ ≈1 as Nexus prepares your message. Output starts at ↓ ≈1 as text arrives. The client’s reported counts replace these estimates and appear together on completion. Point at **Usage** for balances, reset times and the latest breakdown by role. |

![Sample remaining balances and reset times for all three services](docs/images/usage-panel.png)

*Simulated usage data.*

**Your files stay yours.** Deleting a chat keeps its files unless you select them for the Recycle Bin. Updating or removing Nexus keeps your settings and project files. Nexus hides its chats from the chat lists of Codex, the ChatGPT app and Claude Code. Older versions of Codex may still list them.

The [user guide](nexus_desktop/README.md) covers everything else, including shortcuts, permissions and troubleshooting.

<details>
<summary>Verify a download</summary>

The Windows packages are unsigned. Download the installer or ZIP and `SHA256SUMS.txt` from the [same release](https://github.com/do-hyng/Nexus/releases/latest). Open PowerShell in that folder and compare the hash for the file you downloaded with its entry in the checksum list.

```powershell
Get-ChildItem -File -Filter 'Nexus-v*' | Get-FileHash -Algorithm SHA256
Get-Content .\SHA256SUMS.txt
```

</details>

## Inside Nexus

The Windows app includes the [desktop interface and chat manager](nexus_desktop/) and the [local execution engine](nexus_terminal/). The arrows show how information moves through the main modules during a request. Nexus runs the clients selected for that request and its helper assignments.

```mermaid
flowchart TD
    subgraph UI["Windows app"]
        W["Chat and settings<br/>window.py · settings.py"] --> E["Session and task control<br/>engine.py · app.py"]
    end
    subgraph History[" "]
        J["History and pending items<br/>sessions.py · outbox.py"] --> H["Handover and search<br/>handover.py · room.py"]
    end
    subgraph Team[" "]
        T["Role and model selection<br/>team.py"] --> D["Delegation and reports<br/>lead.py · crew.py"]
    end
    E <-->|Save and restore| J
    E -->|Role settings| T
    H -->|Relevant exchanges| X
    D -->|Selected services| X
    subgraph Clients[" "]
        X["Clients and approvals<br/>workers.py · approvals.py"]
        X --> C["Codex · app-server<br/>codex_rpc.py"]
        X --> L["Claude Code · stream-json<br/>workers.py · lead.py"]
        X --> A["Antigravity · ACP<br/>agy_acp.py · bridge.py"]
    end
    subgraph Output[" "]
        F["Replies and activity<br/>providers.py · steps.py"]
        F --> P["Progress and file tracking<br/>timeline.py · outputs.py"]
        F --> V["Tokens and time<br/>engine.py · details.py"]
    end
    C --> F
    L --> F
    A --> F
    style UI fill:#6288c9,fill-opacity:0.08,stroke:#7b95c0
    style History fill:#529a84,fill-opacity:0.1,stroke:#58917f
    style Team fill:#bd7c48,fill-opacity:0.09,stroke:#b68b63
    style Clients fill:#6288c9,fill-opacity:0.08,stroke:#7b95c0
    style Output fill:#529a84,fill-opacity:0.1,stroke:#58917f
```

- **History and delivery.** The [chat engine](nexus_desktop/engine.py) keeps track of each chat’s links to the official sessions. The [outbox](nexus_terminal/outbox.py) keeps pending instructions and reports until delivery.
- **Helpers and access.** [Role settings](nexus_terminal/team.py) determine who can take an assignment. The [scheduler](nexus_terminal/crew.py) decides which jobs can run together. Approval requests appear in the chat.
- **Files and results.** Each client reads and edits project files directly within its permissions. Nexus displays reported activity and changes, then routes helper reports back to the main AI.

The diagram shows the protocols for the main AI. Some Antigravity helpers use `stream-json`. See the [architecture and permission boundaries](docs/ARCHITECTURE.md#permission-boundaries) for service-specific behavior.

## Resources

[Architecture](docs/ARCHITECTURE.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Release process](docs/RELEASING.md) · [Security](SECURITY.md) · [Third-party notices](packaging/notices/Qt-Sources.md)

Nexus is an independent project. The [license](LICENSE.md) permits installation and use only. Modification, redistribution and resale are prohibited, subject to the exceptions in the license.
