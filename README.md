# who-left-this-running

`session-cleanup` is an agent skill that finds and removes what coding-agent sessions leave behind on your computer:

- headless browsers, dev servers and MCP servers that keep running
- temp folders from test runs
- git worktrees whose work is finished
- exited containers and untagged Docker images
- build output, including Xcode build folders of deleted projects
- booted iOS simulators

It works with Claude Code and other agents that support [Agent Skills](https://agentskills.io). It runs on macOS and Linux, including WSL, and needs Python 3.9 or later and git. It has no other dependencies.

## Install

### Any agent

Clone this repository and copy the skill folder to the folder where your agent looks for skills. For Claude Code:

```bash
git clone https://github.com/kewonit/who-left-this-running
mkdir -p ~/.claude/skills
cp -R who-left-this-running/skills/session-cleanup ~/.claude/skills/
```

### Claude Code plugin

The plugin contains the skill and three hooks.

```bash
claude plugin marketplace add kewonit/who-left-this-running
claude plugin install session-cleanup@who-left-this-running
```

## Use

Ask your agent to clean up, for example "wrap up and clean up after yourself" or "my disk is full, what did the agents leave behind?". In Claude Code you can also type `/session-cleanup`.

You can run the script without an agent. The scan changes nothing.

```bash
python3 skills/session-cleanup/scripts/cleanup.py scan
python3 skills/session-cleanup/scripts/cleanup.py clean --safe --yes
```

## How it decides

The scan gives each item one of three levels.

| Level | Meaning | Examples |
|---|---|---|
| Safe | Nothing uses it and it can be recreated | A headless browser whose session has ended, a day-old temp folder from your own tests |
| Review | It can be removed if you no longer need it | A worktree with no changes, a dev server, an exited container |
| Keep | It is in use or holds work that exists nowhere else | A worktree with uncommitted files, a browser of a session that is still running |

The script refuses to remove items marked Keep. It checks each item again right before it removes it.

Details that matter:

- **Processes.** Claude Code marks each process that it starts with the session's ID. The script reads this marker to find out which session a process belongs to and whether that session is still running. It reads only the marker variables, never the rest of the environment.
- **Applications.** If an agent opens your editor, the editor inherits the marker and can have a headless helper process. The script ignores applications, your everyday browser, databases and shared services.
- **Worktrees.** `git worktree remove` deletes ignored files such as `.env.local` without a warning. The script keeps a worktree that has such a file if the main checkout does not have the same one. It also keeps commits that are on no branch. It never deletes branches.
- **Temp folders.** The script searches the project for the code that creates a group of folders and shows the file and line, so you can fix the test that leaves them behind.
- **Containers.** Stopped containers are listed per Compose project, with a note if the project's folder still exists. Projects that are running are left out.
- **Docker volumes and package caches.** The script lists them but does not remove them.

Other agents do not all provide a session ID. Their processes are listed for review instead of as safe.

## Hooks

The hooks are part of the Claude Code plugin. If you copy only the skill folder, nothing runs automatically.

| Event | What it does |
|---|---|
| Session start | Warns you and Claude if the disk has less than 10 GB free |
| End of a turn | Shows the same warning, at most once per session |
| Session end | Stops headless browsers that this session left running and removes their temporary profiles |

The session-end hook does not touch servers, worktrees or files outside those profiles.

| Variable | Effect |
|---|---|
| `SESSION_CLEANUP_MIN_FREE_GB` | Free space below which the warning appears. The default is `10`. |
| `SESSION_CLEANUP_AUTO=0` | Turns off the session-end cleanup |
| `SESSION_CLEANUP_SKIP` | Categories that a scan leaves out, such as `docker,simulators` |
| `SESSION_CLEANUP_TMP_ROOTS` | Temp folders to check, separated by colons. The default is `$TMPDIR` and `/tmp`. |

A record of the last 500 removals is in `~/.local/state/session-cleanup/history.jsonl`.

## Development

```bash
python3 tests/run.py
```

The tests need a C compiler, which builds a stand-in for browsers and servers. They use their own temp, home and project folders and do not touch your processes or files.

`skills/session-cleanup/evals` contains test cases for the skill itself, in the format that `claude plugin eval` reads.

## License

[MIT](LICENSE)
