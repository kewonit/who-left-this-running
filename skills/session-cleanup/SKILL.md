---
name: session-cleanup
description: Finds and removes what coding-agent sessions leave behind, such as headless browsers and dev servers that are still running, leaked temp folders, finished git worktrees, old test containers, stale build output and booted simulators. Checks what is in use or holds unsaved work before it removes anything. Use this at the end of a working session ("wrap up", "clean up after yourself", "we're done here"), and whenever the user says the disk is full, the computer is slow or hot, a port is already taken, Chrome or node processes are piling up, or worktrees, test environments or failed builds are lying around, or asks what an agent left running. Also use it after a run of browser tests, parallel subagents or failed builds, even if the user only says "tidy up".
license: MIT
compatibility: Needs Python 3.9 or later and git on macOS, Linux or WSL. Docker and Xcode are checked if present.
---

# Session cleanup

This skill removes processes, files and containers that agent sessions created and that nobody needs anymore. It doesn't change the work that the user asked for.

Deleted files can't be restored, and the user and other agent sessions can use the same computer at the same time. Remove an item only in one of the following cases:

- This session created the item, and the work is finished.
- No process uses the item, and it can be recreated.
- The user confirms that you can remove it.

An item that looks like agent output can belong to another session.

## 1. List what this session created

Before you scan, go through the conversation. List everything that you started or created:

- Background commands, development servers and browsers
- Worktrees, clones and temporary files
- Containers, test databases and simulators
- Scheduled jobs and tunnels
- Remote resources, such as preview deployments, cloud sandboxes and database branches

The script can't read the conversation. Use this list to decide whether this session created an item.

If possible, close each item with the tool that opened it. For example:

- Stop a background task by its ID.
- Close a browser with the browser tool.
- Run `docker compose down` in the folder where you started the containers.

## 2. Scan

Run the script from the project folder. The script is in the `scripts` folder next to this file. The scan doesn't change anything.

```bash
python3 SKILL_FOLDER/scripts/cleanup.py scan
```

| Option | Description |
|---|---|
| `--only processes,temp` | Checks only these categories. The categories are `processes`, `temp`, `worktrees`, `builds`, `docker` and `simulators`. |
| `--seconds 60` | Sets the time limit for measuring sizes. The default is 15 seconds. |
| `--caches` | Also measures shared package caches. |
| `--json` | Prints all details, including every path in a group. |

## 3. Decide what to remove

The scan assigns one of three levels to each item.

### Safe to remove

No process uses the item, and it can be recreated. If the user asked for a cleanup, remove these items without asking again. If the user didn't ask for a cleanup, show the list first.

### Remove only if no longer needed

If your list from step 1 shows that this session created the item and the work is finished, remove it. Otherwise, describe the item to the user and ask.

Check the following:

- **Worktrees that you didn't create:** Always ask. Another session can edit files in a worktree without running a process in it.
- **Ignored files in worktrees:** Before you remove a worktree, check the ignored files that the scan lists. Git deletes them without a warning.
- **Temporary folders that changed in the last hour:** A test run that is still in progress can use them.
- **Build output and installed dependencies in the current project:** Keep them unless the user needs disk space. If you remove them, the next build takes longer. Before you remove a build folder, check that the project has a command that creates it. If it doesn't, the folder can be the only copy.
- **Browsers with a debugging port that this session started:** Remove them when you no longer need them.

### Keep

The item is in use, belongs to a session that is running, or contains work that isn't stored anywhere else. The script doesn't remove it. Don't use `rm -rf`, `kill` or `git worktree remove --force` to remove it.

If the user wants to remove the item, first commit the changes, create a branch for the commits, or copy the files. Then scan again.

## 4. Remove the items

To remove all items that are safe to remove, run the following command:

```bash
python3 SKILL_FOLDER/scripts/cleanup.py clean --safe --yes
```

To remove specific items, use their IDs from the scan:

```bash
python3 SKILL_FOLDER/scripts/cleanup.py clean p-3fa9c12 w-81b0d4e --yes
```

If you omit `--yes`, the command lists the items and doesn't remove them.

The script checks each item again before it removes the item. If an item changed after the scan, the script reports it and doesn't remove it. To get the new ID, scan again.

Don't use your own `pkill` or `rm` commands for these items. A pattern such as `pkill -f chrome` also matches the user's browser, editors with headless helper processes, and tests from other sessions.

## 5. Find the cause

The scan shows the file and line number of the code that creates a group of temporary folders. If the code doesn't delete the folders, each test run creates more of them.

Tell the user the file and line number, and offer to fix the code. For example, delete the folder in `afterEach`, or close the browser in a `finally` block. If the user asked only for a cleanup, don't change the code.

## 6. Report the result

Scan again to confirm the result. Then tell the user the following:

- What you removed.
- The change in free disk space that the script measured. Don't add the sizes of the items. Package managers share files between folders, so the free space can increase by less than the size of a folder.
- What you didn't remove and why, including items from other sessions.
- What the user needs to decide, and what you recommend.

If there was nothing to remove, tell the user in one sentence.

## Free up space on a full disk

Remove items in the following order. Stop when there is enough free space.

1. Items that are safe to remove.
2. Worktrees with finished work. These are often the largest items. Ask about all worktrees that you didn't create in one question.
3. Stopped containers and untagged Docker images.
4. Build output of projects that aren't in use.
5. Shared caches. To list them, run `scan --caches`. All projects use these caches and download them again after you remove them. Show the user the sizes and commands, and let the user choose.

Don't run `git clean -fdx`, because it deletes `.env` files. Don't remove Docker volumes, because they can contain databases.

## Check items that the script doesn't support

For native Windows, remote resources, databases and scheduled jobs, or if you can't run the script, see [references/manual-checks.md](references/manual-checks.md). Use the same rules to decide what to remove.
