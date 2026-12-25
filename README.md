<div align="center">

<img src="docs/images/prism.svg" width="92" height="92" alt="Nexus" />

<h1 align="center">Nexus</h1>

**English** · [한국어](README.ko.md)

**Coordinate Codex, Claude Code and Antigravity in one Windows app.**

<a href="https://github.com/do-hyng/Nexus/releases/download/v0.1.1/Nexus-v0.1.1-Setup.msi"><img src="docs/images/windows.svg" height="50" alt="Windows installer" /></a> &nbsp; <a href="https://github.com/do-hyng/Nexus/releases/download/v0.1.1/Nexus-v0.1.1-portable-x64.zip"><img src="docs/images/portable.svg" height="50" alt="Portable ZIP" /></a>

Windows x64 &nbsp;·&nbsp; English and Korean &nbsp;·&nbsp; Unsigned downloads &nbsp;·&nbsp; [SHA-256](https://github.com/do-hyng/Nexus/releases/download/v0.1.1/SHA256SUMS.txt)

[![Nexus v0.1.1](docs/images/version.svg)](https://github.com/do-hyng/Nexus/releases/latest) [![Windows CI](https://github.com/do-hyng/Nexus/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/do-hyng/Nexus/actions/workflows/ci.yml) [![Installation and use only](docs/images/usage.svg)](LICENSE.md)

**[Quick start](#quick-start) · [How it works](#how-it-works) · [Controls](#controls) · [User guide](nexus_desktop/README.md) · [Release notes](docs/releases/v0.1.1.md)**

</div>

Nexus keeps your task, files and progress in one conversation. Ask Claude Code to build a feature, let Codex review the changes and have Antigravity write the documentation. You can also use just one service.

![The Nexus workspace showing a calendar request, a pinned chat and the model, effort and permission menus](docs/images/workspace.png)

*English interface with sample chats and simulated connections. Switch to Korean in **Settings → Display and input → App language**.*

## Quick start

1. **Install Nexus.** Run the Windows installer or extract the entire portable ZIP and open `Nexus.exe`. Both include Python and Qt.
2. **Connect a service.** Install at least one official client separately. In **Settings → Connections**, enable it and sign in through its own login window.
3. **Choose an empty folder** and send the request below. Open **Activity** to see the steps and the files each service reports.

> Build a calendar app with a month filter. Add tests, review the changes, and write README.md.

| Official client | Command | Sign in with |
| --- | --- | --- |
| [Codex](https://developers.openai.com/codex/cli/) | `codex` | ChatGPT |
| [Claude Code](https://code.claude.com/docs/en/setup) | `claude` | Claude subscription |
| [Antigravity](https://antigravity.google/docs/cli/) | `agy` | Google account |

Nexus uses your existing client sign-ins. It does not accept API keys. Each service you use may receive your request, relevant files and results from earlier steps.

## How it works

Nexus plans the work locally and runs one step at a time. A question may need just one answer. With all three clients available, the calendar example follows this path.

```mermaid
flowchart TD
    N["Nexus · choose roles and models"] --> W["Claude Code · build and test"]
    W --> R["Codex · read-only review"]
    R -->|Pass| D["Antigravity · write README"]
    R -->|Changes requested| F["Claude Code · fix once"]
    F --> V["Codex · recheck"]
    V -->|Pass| D
    R -->|Inconclusive| S["Stop for inspection"]
    V -->|No clear pass| S
    D --> O["Nexus · show results and usage"]
```

While the app is being built, send **“Add a Today button.”** Nexus passes the update to the writer when the client can accept it. If the review has started, the writer handles your change before a fresh review. **Stop** ends the task and keeps your files. You can send another message in the same chat.

## Controls

| Task | Where to start |
| --- | --- |
| Pick who does the work | **Roles** to assign each step. **Model** and **Effort** below the message box to change the conversation settings. |
| Limit which models can run | **Settings → Models and effort**. Automatic selection respects your list and the levels each model supports. |
| Permissions | Choose a project default in **Settings → Permissions**. Use **Permissions** below the message box or type `/permissions` to change the current session. All five modes are available in both places. Full access requires confirmation. |
| Find your results | The folder menu. New work gets a chat folder by default. Existing projects can be edited in place. Use **Task options** to change the location or save a copy. |
| Check remaining limits | **Usage** shows reported balances and local reset times. If limits are unavailable, it shows reported token counts when available. |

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
