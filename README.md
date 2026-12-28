# who-left-this-running

This repository contains `session-cleanup`, a skill for coding agents. The skill finds and removes processes, files and containers that agent sessions leave on your computer.

The skill checks for the following items:

- Headless browsers, development servers and MCP servers that are still running
- Temporary folders from test runs
- Git worktrees
- Docker containers that have stopped, and untagged Docker images
- Build output, including Xcode build folders for projects that no longer exist
- iOS simulators that are running

## Requirements

- macOS, Linux or Windows Subsystem for Linux (WSL)
- Python 3.9 or later
- Git
- An agent that supports [Agent Skills](https://agentskills.io), such as Claude Code

## Install the skill

You can install the skill in two ways. The Claude Code plugin includes hooks that run automatically. The skill folder doesn't.

### Install the Claude Code plugin

Run the following commands:

```bash
claude plugin marketplace add kewonit/who-left-this-running
claude plugin install session-cleanup@who-left-this-running
```

### Copy the skill folder

1. Clone this repository:

   ```bash
   git clone https://github.com/kewonit/who-left-this-running
   ```

2. Copy the `session-cleanup` folder to the folder where your agent looks for skills. For Claude Code, run the following commands:

   ```bash
   mkdir -p ~/.claude/skills
   cp -R who-left-this-running/skills/session-cleanup ~/.claude/skills/
   ```

## Use the skill

Ask your agent to clean up. For example:

- "Clean up after this session."
- "My disk is full. Find what the agents left behind."

In Claude Code, you can also enter `/session-cleanup`.

## Run the script without an agent

The skill uses a Python script that you can run yourself. The following commands assume that the skill folder is in `~/.claude/skills`.

1. In the project that you want to check, list the items:

   ```bash
   python3 ~/.claude/skills/session-cleanup/scripts/cleanup.py scan
   ```

   This command doesn't change anything.

2. Remove the items that are safe to remove:

   ```bash
   python3 ~/.claude/skills/session-cleanup/scripts/cleanup.py clean --safe --yes
   ```

3. To remove a specific item, use its ID from the scan:

   ```bash
   python3 ~/.claude/skills/session-cleanup/scripts/cleanup.py clean ITEM_ID --yes
   ```

If you omit `--yes`, the `clean` command lists the items and doesn't remove them.

The following table describes the options for `scan`:

| Option | Description |
|---|---|
| `--only` | Checks only the categories that you list, separated by commas: `processes`, `temp`, `worktrees`, `builds`, `docker`, `simulators`. |
| `--project` | Sets the project folder. The default is the current folder. |
| `--seconds` | Sets the time limit for measuring sizes. The default is 15 seconds. |
| `--caches` | Also measures shared package caches. |
| `--json` | Prints the results as JSON. |

## Item levels

The scan assigns one of three levels to each item:

| Level | Description | Examples |
|---|---|---|
| Safe to remove | No process uses the item, and it can be recreated. | A headless browser from a session that has ended. A temporary folder that your tests created more than a day ago. |
| Remove only if no longer needed | The item can be removed, but you or the agent must decide. | A worktree without uncommitted changes. A development server. A stopped container. |
| Keep | The item is in use, or it contains work that isn't stored anywhere else. | A worktree with uncommitted files. A browser from a session that is still running. |

The script doesn't remove items at the **Keep** level. The script checks each item again before it removes the item.

## How the script checks items

### Processes

Claude Code sets environment variables that contain the session ID on the processes that it starts. The script reads these variables to find the session that started a process and to check whether that session is still running. The script doesn't store or print other environment variables.

Some agents don't set a session ID. The script doesn't mark processes from those agents as safe to remove.

The script ignores applications, databases, shared services and browsers that aren't automated.

### Worktrees

The script keeps a worktree in the following cases:

- It has uncommitted changes.
- It has commits that aren't on a branch.
- It has ignored files, such as `.env.local`, that differ from the main checkout. Git deletes these files when it removes a worktree.
- A process is running in it.
- It's locked.

The script doesn't delete branches.

### Temporary folders

The script searches the project for the code that creates a group of temporary folders. The scan shows the file and line number.

### Docker

The scan groups stopped containers by Docker Compose project. It doesn't list the containers of a project that is running, unless the project's folder no longer exists.

The script lists unused volumes but doesn't remove them, because volumes can contain databases.

## Hooks

The Claude Code plugin includes the following hooks:

| Event | Action |
|---|---|
| A session starts | Shows a warning if less than 10 GB of disk space is free. |
| Claude finishes a response | Shows the same warning, once per session at most. |
| A session ends | Stops the headless browsers that the session left running, and removes their temporary profiles. |

## Configuration

To change the default behavior, set the following environment variables:

| Variable | Description |
|---|---|
| `SESSION_CLEANUP_MIN_FREE_GB` | The amount of free disk space, in GB, below which the hooks show a warning. The default is `10`. |
| `SESSION_CLEANUP_AUTO` | Set to `0` to turn off the cleanup at the end of a session. |
| `SESSION_CLEANUP_SKIP` | The categories that the script doesn't check, separated by commas. |
| `SESSION_CLEANUP_TMP_ROOTS` | The temporary folders to check, separated by colons. The default is `$TMPDIR` and `/tmp`. |

The script records the last 500 removals in `~/.local/state/session-cleanup/history.jsonl`.

## Run the tests

The tests require a C compiler. To run the tests, use the following command:

```bash
python3 tests/run.py
```

The tests create their own processes and folders. They don't change your files.

The `skills/session-cleanup/evals` folder contains evaluation cases for the skill, in the format that `claude plugin eval` uses.

## License

This project is licensed under the [MIT License](LICENSE).
