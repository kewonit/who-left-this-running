---
name: session-cleanup
description: Finds and removes what coding-agent sessions leave behind, such as headless browsers and dev servers that are still running, leaked temp folders, finished git worktrees, old test containers, stale build output and booted simulators. Checks what is in use or holds unsaved work before it removes anything. Use this at the end of a working session ("wrap up", "clean up after yourself", "we're done here"), and whenever the user says the disk is full, the computer is slow or hot, a port is already taken, Chrome or node processes are piling up, or worktrees, test environments or failed builds are lying around, or asks what an agent left running. Also use it after a run of browser tests, parallel subagents or failed builds, even if the user only says "tidy up".
license: MIT
compatibility: Needs Python 3.9 or later and git on macOS, Linux or WSL. Docker and Xcode are checked if present.
---

# Session cleanup

Leave the machine as it was before the session, apart from the work the user asked for.

Removing something that is still needed is worse than leaving something behind, because it cannot be undone. The user and other agent sessions often work on the same machine at the same time. "It looks like something an agent made" is therefore not a reason to remove it. You need to know that this session made it, or that nothing uses it and it can be recreated.

## 1. List what this session created

Go through the conversation before you scan, and note everything you started or created:

- background commands, dev servers and browsers
- worktrees, clones and temp files
- containers, test databases and simulators
- scheduled jobs and tunnels
- anything remote, such as preview deployments, cloud sandboxes or database branches

The script cannot see the conversation, so this list decides whether an item is yours. Close things with the tool that opened them where you can: stop a background task by its ID, close the browser through the browser tool, run `docker compose down` in the folder it was started from. They then exit cleanly and the scan gets shorter.

## 2. Scan

Run the script from the project folder. It is in the `scripts` folder next to this file. The scan changes nothing.

```bash
python3 SKILL_FOLDER/scripts/cleanup.py scan
```

| Option | Use |
|---|---|
| `--only processes,temp` | Check some categories: `processes`, `temp`, `worktrees`, `builds`, `docker`, `simulators` |
| `--seconds 60` | Allow more time to measure sizes. The default is 15. |
| `--caches` | Also measure shared package caches |
| `--json` | Full details, including every path in a group |

## 3. Decide

**Safe to remove.** Nothing uses the item and it can be recreated. If the user asked for a cleanup, remove these without asking again. If you started the cleanup yourself, show the list first.

**Remove only if no longer needed.** Remove an item if your list from step 1 shows that this session created it and the work is finished. Otherwise describe it to the user and ask. Points to check:

- A worktree you did not create always needs a question. Another session can be editing files in it without any process running there.
- Before you remove a worktree, look at the ignored files it names. Git deletes them without a warning.
- Temp folders that changed in the last hour can belong to a test run that is still going.
- Build output and installed dependencies in the current project only make the next build slower if you remove them. Leave them unless disk space is the problem. Before you remove a build folder, check that the project has a command that creates it. Without one, the folder can be the only copy.
- A browser from this session with a debugging port runs on its own by design. Remove it when you no longer need it.

**Keep.** The item is in use, belongs to a running session or holds work that exists nowhere else. The script refuses to remove it. Do not get around this with `rm -rf`, `kill` or `git worktree remove --force`. If the user wants it gone, deal with the reason first: commit the changes, create a branch for the commits, or copy the files. Then scan again.

## 4. Remove

```bash
python3 SKILL_FOLDER/scripts/cleanup.py clean --safe --yes
python3 SKILL_FOLDER/scripts/cleanup.py clean p-3fa9c12 w-81b0d4e --yes
```

Without `--yes`, the command only lists what it would remove. The script checks every item again before it acts, so an item that changed since the scan is reported and left alone. Scan again to get its new ID.

Use the script for these removals instead of your own `pkill` or `rm` commands. A pattern such as `pkill -f chrome` also matches the user's own browser, editors with headless helpers, and other sessions' tests.

## 5. Look for the cause

The scan names the source line that creates a group of temp folders. If the code has no teardown, the folders come back with every test run. Tell the user the file and line, and offer to fix it, for example by removing the folder in `afterEach` or closing the browser in a `finally` block. Do not change the code if they only asked for a cleanup.

## 6. Report

Scan again to confirm the result, then tell the user:

- what you removed
- the change in free disk space that the script measured. Do not add up item sizes: package managers share files between folders, so removing a folder can free less than its size.
- what is still there and why, including items from other sessions
- what they need to decide, with your recommendation

If nothing needed cleaning, say so in one sentence.

## When the disk is full

Work in this order, and stop when there is enough space:

1. The safe items.
2. Worktrees whose work is finished. These are often the largest. Ask about the ones you did not create, all in one question.
3. Stopped containers and untagged Docker images.
4. Build output of projects that are not in use.
5. Shared caches, from `scan --caches`. Every project uses them and downloads them again, so show the sizes and commands and let the user choose.

Do not use `git clean -fdx`, which deletes `.env` files, or remove Docker volumes, which can hold databases.

## What the script does not cover

Read [references/manual-checks.md](references/manual-checks.md) for native Windows, remote resources, databases, scheduled jobs, or if the script cannot run. The same rules apply: know who made it, check that nothing uses it, and ask if you are not sure.
