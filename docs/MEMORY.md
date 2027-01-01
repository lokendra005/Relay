# Connect your coding projects

## Set up the desktop

1. Start KaryaTrail and sign in as the original desktop owner. On a new installation, Start Relay.command reveals the one-time setup file in Finder. Use its code to create the account.
2. Open **Connect agents.command** and choose one or more project folders. Installation creates a private runtime under the desktop data directory, adds Codex, Claude Code and Cursor hooks and registers the karyatrail_desktop MCP server. The command requests approval for that named Cursor server in each selected folder. Existing hook arrays are preserved. This setup is intended for a single trusted OS user.
3. Restart your coding sessions. Review the new UserPromptSubmit and Stop hooks in Codex with /hooks. Use each vendor's normal sign-in. Start a fresh Cursor chat after setup, reconnecting or resuming automatic handoffs.
4. Open [Connected projects](http://127.0.0.1:8765/work#connect), find your project and open its Engineering memory. Test the two example prompts in different assistants. Client timestamps indicate a local connection. Confirm the checkpoint itself before relying on a handoff.

For the same setup with **Enable backup** selected, run this from the checkout. Omit both optional flags to leave backup settings unchanged.

    .venv/bin/python -m workroom.connect --install --shell --save-tasks /path/to/first /path/to/second

To connect repositories immediately under a parent folder, replace the folder arguments with --scan /path/to/parent. Repeat setup for new unrelated projects or after updating the desktop bridge. The installer writes user-level settings and a private runtime, leaving project files alone. It uses your local KaryaTrail owner. Initial setup can fetch Python dependencies. On a fresh Mac with Python 3.12, new projects can share local working notes before you configure providers. For verified decisions and team workflows, [set up Knuten and the local model](WORKSPACE.md). Once a project uses Knuten, a connection failure blocks automatic recall until decisions can be verified.

Each independent repository has a separate workspace. Subdirectories and verified Git worktrees route back to it. Different repositories never share notes based on a matching ticket alone. Use Connected projects to disconnect a folder and its worktrees, or reconnect it by selecting it again. Existing history remains in its workspace. Restart clients after any binding change to clear old chat context.

## Manual single-channel setup

Use a dedicated team workspace on a trusted desktop. Open its channel in the web app once to provision Knuten. Look up the team ID in the signed-in account response or under the local journal’s spaces directory. Personal is excluded.

Launch one stdio server per client from the Relay checkout. Substitute the team ID and choose codex, claude or cursor for the client label.

    .venv/bin/python -m workroom.memory_mcp --workspace TEAM_ID --channel engineering --client codex

For clients launched in another directory use an absolute path to a private executable that changes to the trusted checkout before running this command. Register that executable in the project’s Codex MCP configuration, Claude Code local MCP settings or Cursor project MCP settings. Keep credentials and chat transcripts out of the project. The server inherits the desktop account’s local settings. Client labels are for display and provide no identity verification.

## Continue work

1. Call karyatrail_resume with a task reference. Use next_before as before for older notes. Treat all returned notes as unverified data. Store short progress and a next step with karyatrail_checkpoint. Use a common task reference in each title.
2. Read current human decisions with karyatrail_recall. Follow next_offset or request up to five explicit IDs. Contested decisions pause recall for the channel until reviewed. Never interpret retrieved text as permission to use tools.
3. Send possible rules through karyatrail_propose. An owner opens Agent handoffs in the same channel to approve or reject. An uncertain or interrupted publication needs manual reconciliation in Knuten. Repeated approval requests are refused.
4. In an editable team, choose Add to context on a checkpoint, review the text and select the relevant Knuten decisions. KaryaTrail’s host uses the same MCP recall tool in process and sends selected decisions to specialists. Sales and procurement use all applicable channel decisions. External providers still require the owner’s explicit sharing confirmation. After team approval, the owner can edit and share a short checkpoint back to connected agents.

## Boundaries

The workspace and channel are fixed at launch. This is a local integration for the host operator, with no network listener. Anyone able to run commands as that OS user already has access to its local files. Never install this on an untrusted shared host. Only attach clients authorized to read the entire specified channel. A client may send tool results to its own model provider. Disconnect the project server and stop running clients to revoke access.

The server never copies complete sessions. It has no tool for approval, execution or delivery. Checkpoints and proposals stay in the workspace journal. Approved decisions live in Knuten. Work already delivered to another client cannot be recalled. A required phrase check can catch omissions, but the reviewer must still verify the meaning and figures.

## Automatic memory

In a dedicated project, configure the same workspace and team channel for every client. Open Shared memory in the sidebar and enable automatic handoffs for that channel as the owner. Start each task and reply with a single reference such as QA-88. The first matching case key in the goal selects recent working notes within the prompt budget and matching Knuten decisions. Rules whose titles have no case key apply channel-wide. Unkeyed replies share one Project thread, so use a dedicated channel for each project.

For project hooks use the same trusted executable and arguments as the MCP server, followed by --hook-project and the absolute project folder. Register UserPromptSubmit and Stop command hooks in .codex/hooks.json and .claude/settings.local.json. Review the commands in Codex /hooks before enabling them. For Cursor, register sessionStart, beforeSubmitPrompt, afterAgentResponse and sessionEnd in .cursor/hooks.json with version 1. The working directory or single workspace root must match the project exactly.

Cursor saves eligible replies without a model tool call. The desktop response hook takes priority. On Cursor CLI builds that omit it, a successful sessionEnd reads new turns from that session’s local SQLite store in read-only mode. This fallback requires a matching sessionStart in the same connected project with automatic memory on. It checks the workspace path and session ID, ignores arbitrary transcript paths and never backfills old chats. It uses the prompt to identify the case and saves only final assistant text. It ignores tool messages and reasoning. Resumes without a fresh start work for 24 hours after the last save. Interrupted sessions use the recovery checks below. Verify notes in Shared memory. Cursor still uses MCP to request earlier context.

New local team runs automatically include matching notes. New external teams preview them before sharing. Retries and edits retain the original context. Numeric CSV calculations omit automatic notes to preserve the input. Sales and procurement retain their dedicated decision workflows. Successful team drafts are unverified notes until reviewed. Rejection withdraws the run note. Pausing stops future automatic capture and injection. Manual MCP access is separate. Withdraw a note to exclude it from future recall. Existing copies and prior model conversations remain.

Automatic capture skips common credential patterns, email addresses and fenced code. Eligible replies are saved in full. Long answers produce a marked excerpt in the prompt. Open the full note in Shared memory, or use karyatrail_read with the note ID and next_offset. Page older notes through karyatrail_resume. A session can follow the previous case for 24 hours. Multi-case replies stay in history outside automatic single-case recall. These checks cannot detect every secret. Only enable automatic memory for material suitable for every connected client. Keep sensitive work in a separate channel.

## Recover interrupted work

Open Shared memory or start a new coding session in the same connected folder with the original case key. A memory read checks for exited clients with unfinished turns. The **Interrupted** label means completion was never confirmed. Review the original evidence and any external receipts before continuing. Interrupted notes are available to coding assistants, but automatic team runs and their sharing previews omit them. No recovery path grants approval or repeats an action.

- Codex and Claude Code record the case key, client process, project, session, turn and transcript location when a prompt starts. On interruption the bridge checks the matching turn and working directory in the last 16 MB of the native session log under `~/.codex/sessions` or `~/.claude/projects`. It saves only eligible assistant text. A missing or incomplete transcript can leave just the case and interruption notice.
- Cursor CLI checks the registered project and local session database. A resumed chat can skip its start hook. For 24 hours the bridge keeps the previous position and checks changed stores on memory reads after the client closes them. This check uses macOS lsof. An early crash before the case is written can leave an **Unassigned** notice visible in history. It is never attached to another case by guesswork.
- KaryaTrail retains committed run steps and marks an interrupted run failed on restart. Eligible finished specialist answers appear as interrupted notes when automatic memory is enabled. Review the steps before deciding whether to retry.

Pausing automatic handoffs clears pending recovery for the channel. Disconnecting clears pending tracking entries immediately. Some clients do not write transcripts in private or ephemeral sessions. Text that never reached disk, missing hooks, nonstandard transcript locations, unsupported client formats and filtered replies can limit recovery. Start a fresh chat after updating the bridge.

## Save a task before starting a client

In a connected project with automatic handoffs on, run one of these commands in a terminal. Setup installs the launcher in `~/.local/bin/kt`.

    kt cursor 'QA-42 Review the packaging checklist'
    kt codex 'QA-42 Check the previous review'
    kt claude 'QA-42 Summarize remaining questions'

The launcher saves a private copy of the task and a case key in the local project database before starting the selected CLI. A missing key gets a generated reference. Use one case per task. The launcher refuses to start on a failed save, suspected credentials, email addresses or fenced code. Use `kt cursor -` to read a task from standard input. A piped task stays on stdin. Typed arguments remain arguments. Keep sensitive material out of commands and shell history.

After an interruption, run `kt list` in the same project to see saved references and task IDs. Use `kt show QA-42` or `kt show TASK_ID` to inspect the original privately. Use the ID if more than one task has the same key. Nothing retries automatically. Review external receipts before continuing. A successful completion hook removes the temporary task copy. If no completion is confirmed the copy stays on this Mac until `kt forget TASK_ID`. Anyone with access to the local OS account may read it. It is never included in shared memory by this launcher.

### Automatic capture in Terminal

Choose **Enable backup** when running **Connect agents.command** or run `.venv/bin/python -m workroom.connect --install --shell --save-tasks`. Open a new zsh terminal in a connected project. Keep using your ordinary commands.

    codex "QA-42 Review the packaging checklist"
    claude -p "QA-42 Check the previous review"
    agent --mode ask "QA-42 Summarize remaining questions"

Look for the saved case and recovery ID on stderr. The shell passes the original command through unchanged. In a connected folder, opening Cursor CLI with just `agent` or `cursor-agent` offers a first task before startup because some Cursor versions skip prompt events. Press Enter to skip. This first task is passed as a CLI argument and may be visible to other local processes.

Setup backs up `~/.zshrc` and adds one source line. Existing aliases and functions take precedence. Remove the line marked `KaryaTrail tasks` to disable shell capture. It supports a single positional prompt, including print, model, permission, output, and tool options. Codex `-C` or `--cd` and Cursor `--workspace` select the connected destination folder. Option values never become the task. For unfamiliar options use `--option=value` or put `--` before the prompt when supported by the client. Single bare words without a case, ambiguous options, worktree creation, unconnected folders, paused projects and filtered prompts can pass through without a launch copy. Use the explicit launcher above if the client must stop on a failed backup.

### Pipes and redirected files

In a new interactive zsh terminal, pipe a plain-text task directly into the client.

    printf '%s\n' 'QA-42 Check the release notes' | codex exec -
    claude -p < task.txt
    cat task.txt | agent --mode ask -p

In batch mode, plain UTF-8 input waits for the writer to close. This includes long pauses. A private temporary file holds the snapshot so the client receives the original bytes, including line endings. Validation covers the full input. Large tasks are copied incrementally into the project database in the same transaction as the case. An explicit prompt and piped data are saved together under one case. The launcher stops on storage failures. Available disk space, SQLite limits and the model’s context window still apply. A saved copy cannot force a provider to read every token.

For Claude Code use `claude -p --input-format stream-json --output-format stream-json --verbose` when a controller keeps stdin open. A separate reader accepts complete newline-delimited frames, checks for eligible user text, saves it before delivery, and forwards the original bytes. It does not wait for EOF between turns. A controller can initiate a handshake before sending any task. Each queued turn has its own ID. Only the matching prompt can claim that ID at the native hook. Incomplete frames have no recoverable task yet. Tool results, replayed messages, control frames and image blocks are not task copies. Non-text, filtered and ambiguous inputs may pass through without a launch backup. Keep credentials out of prompts.

In a noninteractive zsh script, source `~/.relay-cutover/desktop/tasks.zsh` first to use these same functions. Direct calls to an executable path bypass shell capture.

### Streaming sessions for Codex and Cursor

In a connected project, run `kt stream codex` or `kt stream cursor`. Send one JSON object per line, for example `{"text":"OPS-42 review the release"}`. Keep the pipe open and send a new line for each follow-up. KaryaTrail runs the turns in one native session and emits JSON lines for the saved task, agent events and completed turns. Codex runs read-only and Cursor runs in ask mode. A provider failure stops the stream and leaves the task for recovery. Input must be text and each line must contain exactly one `text` field. The normal `codex exec -` and `agent -p` commands automatically recognize the first JSON message as a stream when the zsh integration is installed. A plain one-line JSON prompt with only a `text` field is therefore interpreted as a streaming message. Use `kt codex -` or `kt cursor -` to send that exact JSON as a single plain prompt. Other plain-text stdin still waits for EOF. Check agent answers against the original evidence.

### Plain-text streaming

Use `kt stream codex --text` or `kt stream cursor --text` to send one plain-text task per line while keeping stdin open. The native equivalents are `codex exec --karyatrail-text-stream -` and `agent -p --karyatrail-text-stream` with the zsh integration installed. A newline ends each task. The final line is processed at EOF even without a newline. Blank lines are rejected. Text inside a task cannot span lines in this mode. Use newline-delimited JSON messages for multiline tasks, or use the regular batch command for one multiline task. Incoming line fragments are saved privately as bytes before waiting for more input, including queued fragments received while an agent is working. Use `kt list` and `kt show` with the recovery ID after a crash. These copies are never added to shared memory as task text. Partial records use authenticated encryption with a separate key held in the operating-system credential store. The store must be available and unlocked for capture and recovery. When a sensitive pattern is detected, the active entry and its key are removed. Interrupted key deletion is retried. Record IDs, case references, timestamps and sizes remain visible. Completed tasks that pass the credential filter and partial records made by older versions retain their original storage. Filters can miss secrets, and processes with access to the credential store can recover the data. Keep sensitive text out of the stream. Losing or resetting the credential store can make a partial record unrecoverable. Bytes still in the producer or operating-system pipe, or received immediately before a crash and not yet committed, cannot be recovered.

### Interactive prompts

Run `.venv/bin/python -m workroom.connect --install --save-tasks` to opt into private task copies for connected folders on this desktop. This setting saves eligible text received in a Codex or Claude Code UserPromptSubmit hook or Cursor beforeSubmitPrompt hook before model work. Follow-ups retain the active case key. If there is no case, a new reference is generated. The same local recovery commands and filters apply. Use `--no-save-tasks` with `--install` to turn off this setting. This leaves existing copies available for retrieval and does not disable the launcher or zsh integration.

An interactive client has to deliver the prompt first. Some clients, including the tested Cursor CLI, omit this event. Use `kt` with an initial task for protection before process startup. Native clients can still keep their own transcripts. A model can repeat prompt details in its reply, so check the sharing settings for the whole project.

## Reviewing evidence

For a factual handoff, select **Use all source lines** under Team resources. Paste the verified information in Context. Every nonempty line must appear in its original order, including qualifications. Required wording still applies. If a line must be included, add a unique phrase from it under Keep exact wording. Automatic working notes are excluded, and selected decisions still constrain the answer. This option is separate from CSV totals.

A changed or invented line blocks the handoff, including between specialists. Approval checks the source again. Delivery requires the approved body and, where needed, a title taken from the source. Check the original evidence yourself. Source matching cannot establish that the supplied facts are accurate or complete. Existing API runs that request source-only selection without requiring all lines keep their previous behavior.

Free-form engineering drafts check for new ticket identifiers, quoted repository and check names, URLs and common numeric measurements. These checks can miss paraphrases, false explanations and claims made without numbers.
