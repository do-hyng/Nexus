<div align="center">

<img src="docs/images/prism.svg" width="92" height="92" alt="Nexus" />

<h1 align="center">Nexus</h1>

**English** · [한국어](README.ko.md)

**Give one AI a task. Codex, Claude Code and Antigravity share the work.**

<a href="https://github.com/do-hyng/Nexus/releases/download/v0.4.0/Nexus-v0.4.0-Setup.msi"><img src="docs/images/windows.svg" height="50" alt="Windows installer" /></a> &nbsp; <a href="https://github.com/do-hyng/Nexus/releases/download/v0.4.0/Nexus-v0.4.0-portable-x64.zip"><img src="docs/images/portable.svg" height="50" alt="Portable ZIP" /></a>

Windows x64 &nbsp;·&nbsp; English and Korean &nbsp;·&nbsp; Unsigned downloads &nbsp;·&nbsp; [SHA-256](https://github.com/do-hyng/Nexus/releases/download/v0.4.0/SHA256SUMS.txt)

[![Nexus v0.4.0](docs/images/version.svg)](https://github.com/do-hyng/Nexus/releases/latest) [![Windows CI](https://github.com/do-hyng/Nexus/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/do-hyng/Nexus/actions/workflows/ci.yml) [![Installation and use only](docs/images/usage.svg)](LICENSE.md)

**[Quick start](#quick-start) · [How it works](#how-it-works) · [Everyday use](#everyday-use) · [User guide](nexus_desktop/README.md) · [Release notes](docs/releases/v0.4.0.md)**

</div>

Nexus is a Windows app that brings three AI coding tools into one chat. You pick one of them as your **main AI** and talk to it as usual. When it helps, the main AI hands part of the job to the others, collects their reports and gives you one answer. You can also connect just one service.

![A Nexus chat where Codex leads: grouped commands, a changed file with its lines, and one block each for the Claude and Antigravity helpers, with the activity panel open](docs/images/workspace.png)

*English interface with sample chats and simulated results. Switch to Korean in **Settings → Display and input → App language**.*

## Quick start

1. **Install Nexus.** Run the Windows installer, or extract the entire portable ZIP and open `Nexus.exe`. Python and Qt are included.
2. **Choose a folder.** This is where the AIs work. Start with a new, empty one.
3. **Connect a service.** Install at least one official client from the table below. Turn it on in **Settings → Connections** and sign in through its own login window.
4. **Send a request.** For example:

> Build a calendar app with a month filter. Add tests, review the changes, and write README.md.

| Official client | Command | Sign in with |
| --- | --- | --- |
| [Codex](https://developers.openai.com/codex/cli/) | `codex` | ChatGPT |
| [Claude Code](https://code.claude.com/docs/en/setup) | `claude` | Claude subscription |
| [Antigravity](https://antigravity.google/docs/cli/) | `agy` | Google account |

Nexus uses these sign-ins and doesn’t accept API keys. A service that works on your task may receive your request, relevant files and instructions from the main AI.

## How it works

```mermaid
flowchart TD
    U["Your message"] --> M["Main AI · Codex by default"]
    M <-->|Smaller parts| S["Its own subagents"]
    M -->|A part that fits a role| N["Nexus · role, model and permission"]
    N --> C["Code · Claude Code"]
    N --> D["Documents · Antigravity"]
    N --> R["Research and review · read-only"]
    C --> B["Reports"]
    D --> B
    R --> B
    B --> M
    M --> O["One answer and the changed files"]
```

1. **You write to the main AI.** It gets your message exactly as you wrote it and works through its official client, with that client’s own tools.
2. **It decides what to hand over.** Small tasks stay with the main AI, because every extra AI has to read the files again.
3. **Nexus starts the helpers.** Each helper runs in its own client and gets an assignment from the main AI. Helpers that change different files work at the same time, and the main AI can keep working meanwhile.
4. **The reports go back to the main AI.** It puts the results together and answers you. The chat shows who did what.

### Helpers and subagents

Two kinds of assistants can work on a task:

| | Nexus helper | An AI’s own subagent |
| --- | --- | --- |
| What it is | An AI that Nexus starts for a role: code, documents, research or review | A copy that Codex, Claude Code or Antigravity starts for itself |
| Used for | Parts that fit a role you set up, often with another service | Everything else the AI wants to split up |
| Who decides | Your role settings and the main AI | The AI that starts it |
| Can start more | Its own subagents, but no other helpers | Depends on the client, but never Nexus helpers |
| Permissions | Never more than the main AI. Research and review are read-only. | The same as the AI that started it |

For example, Codex can lead while Claude Code writes a module as a helper and splits that work among its own subagents.

In **Settings → Main AI and helpers** you choose for each role:

- **When needed** (default): the main AI decides whether to hand it over.
- **Always**: that role goes to its AI, also for small tasks. If that AI isn’t available, the main AI is told to ask you first.
- **Never**: Nexus starts no helper for it.

A service or model you pick stays as you set it. On **Auto**, the main AI picks the service, model size and effort, and a review goes to an AI that didn’t write those files.

### Change the main AI in the middle of a chat

Pick another AI, model or effort below the message box and send your next message. Nexus gives the new AI a summary of what it missed, including progress on stopped tasks. This also helps when one service reaches its limit.

### Share context in one chat

**Shared chat** is off by default. While the chat is idle, select **Shared chat** below the message box, turn it on and choose **Save**. You can pin an instruction such as “Start each week on Monday.”

Only the selected main AI can search this chat’s available history. Helpers receive the pin and short excerpts when the main AI gives them work. With full history off, only recent summaries are available for past turns. See [Shared chat](nexus_desktop/README.md#shared-chat) for what each service receives when you switch.

## Everyday use

| Task | How |
| --- | --- |
| Add something while it works | Type it and press **Enter**. Codex and Claude Code take it in during the task, Antigravity right after it. |
| Stop | Press **Esc** or the **Stop** square. Changed files stay, and you can go on in the same chat. |
| Run several chats | Chats in different folders run at the same time. Chats that change files in the same folder take turns. |
| Set permissions | **Auto** (default), **Ask for approval**, **Read-only** or **Full access**, for one chat or the project. Full access needs a separate confirmation. |
| Find the results | They are in the folder you chose. |
| Check your limits | Point at **Usage** at the top right. |

![Sample remaining balances and reset times for all three services](docs/images/usage-panel.png)

*Simulated usage data.*

**Your files stay yours.** Deleting a chat keeps its files unless you select them for the Recycle Bin. Updating or removing Nexus keeps your settings and project files. Nexus also hides the records it creates from the chat lists of Codex, the ChatGPT app and Claude Code.

The [user guide](nexus_desktop/README.md) covers everything else, including shortcuts, permissions and troubleshooting.

<details>
<summary>Verify a download</summary>

The Windows packages are unsigned. Download the installer or ZIP and `SHA256SUMS.txt` from the [same release](https://github.com/do-hyng/Nexus/releases/latest). Open PowerShell in that folder and compare the hash for the file you downloaded with its entry in the checksum list.

```powershell
Get-ChildItem -File -Filter 'Nexus-v*' | Get-FileHash -Algorithm SHA256
Get-Content .\SHA256SUMS.txt
```

</details>

## Resources

[Architecture](docs/ARCHITECTURE.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Release process](docs/RELEASING.md) · [Security](SECURITY.md) · [Third-party notices](packaging/notices/Qt-Sources.md)

Nexus is an independent project. The [license](LICENSE.md) permits installation and use only. Modification, redistribution and resale are prohibited, subject to the exceptions in the license.
