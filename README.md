<div align="center">

<img src="docs/images/prism.svg" width="92" height="92" alt="Nexus" />

<h1 align="center">Nexus</h1>

**English** · [한국어](README.ko.md)

**Codex, Claude Code and Antigravity in one Windows app, with one main AI you choose.**

<a href="https://github.com/do-hyng/Nexus/releases/download/v0.2.6/Nexus-v0.2.6-Setup.msi"><img src="docs/images/windows.svg" height="50" alt="Windows installer" /></a> &nbsp; <a href="https://github.com/do-hyng/Nexus/releases/download/v0.2.6/Nexus-v0.2.6-portable-x64.zip"><img src="docs/images/portable.svg" height="50" alt="Portable ZIP" /></a>

Windows x64 &nbsp;·&nbsp; English and Korean &nbsp;·&nbsp; Unsigned downloads &nbsp;·&nbsp; [SHA-256](https://github.com/do-hyng/Nexus/releases/download/v0.2.6/SHA256SUMS.txt)

[![Nexus v0.2.6](docs/images/version.svg)](https://github.com/do-hyng/Nexus/releases/latest) [![Windows CI](https://github.com/do-hyng/Nexus/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/do-hyng/Nexus/actions/workflows/ci.yml) [![Installation and use only](docs/images/usage.svg)](LICENSE.md)

**[Quick start](#quick-start) · [How it works](#how-it-works) · [Controls](#controls) · [User guide](nexus_desktop/README.md) · [Release notes](docs/releases/v0.2.6.md)**

</div>

Work with your main AI the way you do in its own app, with the same tools, settings and permission prompts. When it helps, the main AI hands part of the job to another service. Codex can lead while Claude Code writes a module and Antigravity drafts the documentation. You can also use just one service.

![A Nexus chat where Codex leads: grouped commands, a changed file with its lines, and one block each for the Claude and Antigravity helpers, with the activity panel open](docs/images/workspace.png)

*English interface with sample chats and simulated results. Switch to Korean in **Settings → Display and input → App language**.*

## Quick start

1. **Install Nexus.** Run the Windows installer or extract the entire portable ZIP and open `Nexus.exe`. Both include Python and Qt.
2. **Choose a folder.** The first screen asks where the AIs should work. Start with a new, empty folder.
3. **Connect a service.** Install at least one official client separately. In **Settings → Connections**, enable it and sign in through its own login window. One is enough.
4. **Send the request below.** The work appears in the chat. Open **Activity** to see who is working and the files each service reports.

> Build a calendar app with a month filter. Add tests, review the changes, and write README.md.

| Official client | Command | Sign in with |
| --- | --- | --- |
| [Codex](https://developers.openai.com/codex/cli/) | `codex` | ChatGPT |
| [Claude Code](https://code.claude.com/docs/en/setup) | `claude` | Claude subscription |
| [Antigravity](https://antigravity.google/docs/cli/) | `agy` | Google account |

Nexus uses your existing client sign-ins. It does not accept API keys. Each service you use may receive your request, relevant files and instructions from the main AI.

## How it works

Your message goes to the main AI exactly as you wrote it. Codex and Claude Code keep your own client settings, apart from the permission mode you pick in Nexus, and gain two extra tools, one for calling a helper and one for collecting its report. Nexus also asks the main AI for a chat title in its first reply. The main AI decides whether to use them, unless you set a role to **Always** or **Never**.

```mermaid
flowchart TD
    U["Your message"] --> M["Main AI · Codex by default"]
    M -->|Does the work itself| O["Answer and changed files"]
    M -->|Hands over a part| N["Nexus · checks role, model and access"]
    N --> C["Code · Claude Code"]
    N --> D["Documents · Antigravity"]
    N --> R["Review · read-only"]
    C --> B["Short report"]
    D --> B
    R --> B
    B --> M
```

Independent parts can run side by side: the main AI keeps working while a helper writes code or looks something up, and helpers can change different files at the same time. A broad search handed to a helper keeps those files out of the main AI’s conversation. Splitting small tasks costs more, because every helper reads files for itself, so the main AI is told to do those itself. Short tasks normally stay with the main AI. For a role left on **Auto**, the main AI picks the service, the size of the model and the effort for each part. A review on **Auto** goes to an AI that didn’t write those files. Whatever you choose yourself stays as you set it.

While the app is being built, send **“Add a Today button.”** Codex and Claude Code can take it in during the turn. Press **Enter** for a follow-up. **Stop** ends the task and keeps your files. You can send another message in the same chat, and the AI still knows what it was doing.

### Switch between the AIs in one chat

Start with Codex, let Claude Code take over and come back later, all in the same chat. Pick another main AI, model, effort or permission below the message box and send your next message. If a task is still running, the message waits for it to end, or press **Ctrl+Enter** to hand it over at once. Each AI remembers its own part. Nexus tells it what it missed: your requests, the answers, the changed files and how far a stopped task came. This also helps when one service reaches its limit.

If the AI asks a question, use ↑ or ↓ to choose an answer and press Enter, or type a reply.

### Your other chat lists stay clean

Each AI keeps its own record of a conversation. Nexus hides the records it creates from the chat lists of Codex, the ChatGPT app and Claude Code. Deleting a chat in Nexus also removes its record in the AI, and leftover records are cleared at startup. Chats you started in an AI yourself are never touched. The [user guide](nexus_desktop/README.md#records-nexus-creates) has the details.

## Controls

| Task | Where to start |
| --- | --- |
| Pick who does the work | **Settings → Main AI and helpers**. **Model** and **Effort** below the message box change the current chat. Point at **Main AI** at the top to see who does what. |
| Follow the work | The chat shows commands with their results, files read, changed lines, to-do lists and thought summaries as they happen. Steps in a row share one line that you can open, and each helper has its own block. What appears depends on what each service reports. |
| Limit which models can run | **Settings → Main AI and helpers → Available models**. Automatic selection respects your list and the levels each model supports. |
| Several chats | Start a new chat while another runs. Green means running, amber means a task needs your answer or approval, and blue marks an unread result. Chats in the same folder take turns. Different folders run together. The main AI names each new chat. Point at a chat for its **⋯** menu, where you can rename it. |
| Permissions | Four modes: **Auto** (default), **Ask for approval**, **Read-only** and **Full access**. Change the project default in **Settings → Permissions**, or the current chat with **Permissions** below the message box or `/permissions`. Changes apply from your next message. Full access requires confirmation. |
| Find your results | In the folder you opened. To save somewhere else, tell the AI where. |
| Check remaining limits | Point at **Usage**. It shows reported balances and local reset times. If limits are unavailable, it shows reported token counts when available. |

![Sample remaining balances and reset times for all three services](docs/images/usage-panel.png)

*Simulated usage data.*

**Deleting a chat keeps its files by default.** You can select tracked files to move to the Recycle Bin. Nexus cleans up its temporary work folders separately. Updating or uninstalling preserves local preferences and project files.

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
