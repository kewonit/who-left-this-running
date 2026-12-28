# Manual checks

Use this for what `cleanup.py` does not cover. Look first, and remove only what this session created or what the user confirms.

## Contents

- [Remote resources](#remote-resources)
- [Databases and Docker volumes](#databases-and-docker-volumes)
- [Scheduled jobs and tunnels](#scheduled-jobs-and-tunnels)
- [Large files outside the project](#large-files-outside-the-project)
- [Native Windows](#native-windows)
- [If the script cannot run](#if-the-script-cannot-run)

## Remote resources

Sessions can also leave things in cloud accounts, where they cost money. Go through your list of what this session created: preview deployments, cloud sandboxes, database branches, storage buckets, test users, draft pull requests, pushed test branches and cloud agent sessions.

List each one with its name and account, and ask before you delete it. Other people can depend on a remote resource. Do not search an account for things that look unused.

## Databases and Docker volumes

A test database that this session created by name can be dropped once the user agrees. Check the connection first: the host must be local, and the name must be the one you created.

To see what a Docker volume holds before you ask about it:

```bash
docker volume inspect VOLUME
docker ps -a --filter volume=VOLUME
docker run --rm -v VOLUME:/data:ro alpine ls -la /data
```

## Scheduled jobs and tunnels

| Look for | Command |
|---|---|
| Cron jobs | `crontab -l` |
| macOS launch agents | `ls -lt ~/Library/LaunchAgents` |
| systemd user units | `systemctl --user list-units --type=service --type=timer` |
| Tunnels | Look for `ngrok`, `cloudflared` or `ssh -R` in `ps -axo pid,lstart,command` |

A tunnel exposes a local port to the internet. If this session opened one, close it.

## Large files outside the project

To find the largest folders in the home folder:

```bash
du -xhd 2 ~ 2>/dev/null | sort -rh | head -30
```

This can take several minutes. Model files, virtual machine images and simulator runtimes are common results. They are not leftovers, so show them to the user and let them choose.

## Native Windows

`cleanup.py` does not run on native Windows. These PowerShell commands only list things.

```powershell
# Headless browsers and automation drivers, with their parent process
Get-CimInstance Win32_Process |
  Where-Object { $_.CommandLine -match '--headless|--remote-debugging-pipe|chromedriver' } |
  Select-Object ProcessId, ParentProcessId, CreationDate, CommandLine

# Programs that listen on a port
Get-NetTCPConnection -State Listen | Select-Object LocalPort, OwningProcess

# Temp folders that have not changed for a day
Get-ChildItem $env:TEMP -Directory |
  Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-1) } |
  Sort-Object LastWriteTime

# Worktrees
git worktree list --porcelain
```

If `ParentProcessId` does not match a running process, whatever started the program has exited. Windows reuses process numbers, so check that the parent started before the child. Stop one process at a time with `Stop-Process -Id`, never by name.

## If the script cannot run

Check these points before you remove something by hand:

| Item | Check |
|---|---|
| Process | Its full command, start time and parent: `ps -o pid,ppid,lstart,command -p PID` |
| Worktree | `git -C PATH status --porcelain`, then `git -C PATH ls-files -o -i --exclude-standard --directory` for ignored files such as `.env` |
| Worktree with a detached HEAD | `git for-each-ref --contains COMMIT`. If this prints nothing, the commits exist only there. |
| Folder | `lsof +D PATH` prints nothing if no process uses it |

Stop a process with `kill PID`, and use `kill -9` only if it is still there after a few seconds. Remove a worktree with `git worktree remove PATH` without `--force`.
