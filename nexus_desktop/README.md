# Nexus v0.1.1

Use Codex, Claude Code and Antigravity in one workspace. Start with one service or let Nexus choose among the ones you’ve connected.

## Get started

1. Open Nexus and choose a project folder. You can switch folders from the top of the window or press **Ctrl+O**.
2. Open **Settings → Connections** and turn on a service. Sign in through its official command-line app if prompted. Nexus uses your existing subscription. The installer doesn’t include the services or their command-line apps.
3. Start a **New chat** and describe what you want to do. Select **+** to add a reference to a file in your project. Press **Shift+Enter** for a new line.
4. Send your message. Nexus starts work right away with the current session’s permissions. If it needs more access, you’ll see a request in the chat.
5. Open **Activity** with **Ctrl+J** to follow the work. Choose **Details** below a reply for elapsed time, reported token usage, file changes and any blocked tools.

**Language** — Nexus starts in English. Go to **Settings → Display and input → App language** to choose English, 한국어 or **Use system language**. The interface, permission requests and this guide change together. Messages, filenames and the original text supplied by a service stay as written. Press **Ctrl+,** to open settings and **F1** to return to this guide.

## Pick a model

Below the message box, **Model · Auto** lets Nexus pick a model. **Effort · Auto** uses your settings and the difficulty of the task to choose a reasoning level. Hover over a service or press the right arrow to see its models. **Use service default** keeps the service’s saved preference. Your model and reasoning effort stay with the chat, including when you reopen it.

- **Reasoning effort** only offers levels available for your selection. With the model set to Auto, a specific effort level limits routing to services that support it. If a saved choice becomes unavailable, pick another level or switch to Auto.
- **Settings → Models and effort** sets defaults for each service. Use **Edit list** to choose which models Nexus can use. **Select all listed** allows the current models. **Allow all models, including new ones** also covers future additions. Nexus checks the list on startup and about every ten minutes when idle. You can also refresh it yourself.
- **Settings → Roles** lets you assign coding, review, documents, research and questions separately. A Claude model listed under Antigravity runs through your Google account.
- **Task options** applies to the next message only. Choose a task type, difficulty, strategy and working folder. **Settings → Tasks and reviews** controls the default strategy, activity panel and timeout.

## Continue a task

When a service sends a progress update, it appears in the chat. If the service only reports a tool call, you may see a brief activity label. You can see the details in **Activity**.

Send a follow-up while the task runs. It appears in the chat as soon as Nexus queues it. The receipt means Nexus has the message. The service may still be working on your previous request. Codex and Claude Code can accept changes during a turn. Antigravity handles follow-ups in the next turn of the same chat. If a change arrives during review, the original writer can apply it before review restarts.

Select **Stop** or press **Esc** to end the task. You can send another message in the same chat. Changes already made to your files stay in place. Nexus won’t automatically send any remaining follow-ups. If a permission request is open, **Esc** declines it. Use **Stop** to end the whole task.

Nexus reuses compatible sessions. If a task is interrupted unexpectedly, check your files before choosing **Resume**. Select **End task** to keep chatting without retrying the interrupted step.

## Review access requests

Use **Settings → Permissions → Project default** to set a default for Codex, Claude and Antigravity in this project. Before your first message or between tasks, select **Permissions** next to **Effort** below the message box. You can also type `/` and choose **`/permissions`**. Both controls change the same session setting and offer the same five modes as Settings. A check mark shows the active mode in the slash menu. **Default** marks what you’ll get when you start a new chat or reopen one.

In the slash menu, pick a mode with the mouse, the arrow keys and Enter, or a number from 1 to 5. Esc closes the menu. Nexus handles the command locally. Switching chats or closing Nexus clears your session choice, even if you reopen the same conversation.

**Ask for approval** lets you decide in chat when an agent needs extra access. **Approve for me** is the default. For file tasks, each service reviews actions automatically when available. It may allow actions such as deleting a file without a separate prompt. Your client, account and organization settings can affect these decisions.

If a service asks you to decide, check the action and the files it may affect. Open **Details** to see the original request. You can draft your next message while deciding.

- Choose **Allow once** or **Allow this turn** for the scope shown. Choose **Deny** or press **Esc** to decline.
- **Always allow in this chat**, when available, covers matching requests from the same service in the same folder. A repeated command can have different effects if files change. Select **Revoke** to stop allowing it. Changing models or leaving the chat also clears the approval.
- In **Settings → Permissions**, choose **Read-only** to prevent edits and exports. **Deny extra access** blocks requests for more access. Actions already allowed by the client can still run.
- Turning off any access category disables automatic review for file tasks. Nexus denies extra requests in that category and shows the others in chat. The client’s existing permissions still apply.
- **Full access** can allow commands and changes outside the workspace, including file deletion. Check whether the warning says **this session** or **the default**. Click the confirmation button or press Enter to allow full access. Choose Cancel or press Esc to keep your current permissions. To remove a saved full-access default, change it in Settings. Reviews stay read-only.

## Find and save files

For new work, Nexus creates a folder like `Nexus-YYYYMMDD-xxxxxxxx/output` in your workspace. Existing projects and attached files normally use the current folder. Before the first file task, use **Task options → Work in** to choose a different approach. Open the folder menu to find the chat’s output. Moving or replacing this folder can prevent the chat from resuming.

Ask Nexus to save a copy to your desktop, set **Task options → Save files**, or open **⋯ → Save files…** on a previous chat. Check the destination and selected files before approving. If a name is taken, Nexus adds a number. Folder approvals cover new copies from this project only. Executables and multiple files still require selection.

## Usage and limits

Open **Usage** at the top right. The percentage shows how much of your limit is **left**. Reset times use your PC’s time zone. Nexus checks connected services at startup and about every five minutes. Use the refresh button to check sooner.

When available, Claude Code’s built-in usage command supplies a local reading. Nexus accepts it only if the client reports no model calls, tokens or charges. An asterisk marks an earlier reading retained briefly after a failed refresh. If the service doesn’t provide a limit, you’ll see the tokens it reported during this app session or **No usage yet**.

## Chats and storage

Use **Ctrl+K** to search and **Ctrl+N** for a new chat. The folder button creates a group. Use **⋯** to rename, pin, move or delete a chat. Choose what reopens at startup under **Settings → Workspace and history**.

Deleting a chat keeps your files by default. To move outputs to the Recycle Bin, choose the file removal option, then review paths and sizes. **Select all** includes eligible external copies and files that may need confirmation. **Verified only** narrows the selection. You can’t select protected files or crossed-out items. Nexus removes only tracked folders that are empty. Files in the Recycle Bin still take up space.

Nexus keeps temporary worker files in a hidden `.nexus-tmp` folder or separate `Temp/NexusWork/runs` folders. It retries cleanup on startup. Each service manages its own data.

Settings and local recovery records live in `%LOCALAPPDATA%\nexus-terminal`. The app and terminal can share this history. Uninstalling Nexus leaves the local profile and project files in place. For client updates, open **Settings → Updates and about**.
