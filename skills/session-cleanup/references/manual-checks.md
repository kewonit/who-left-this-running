# Manual checks

This document describes how to check items that `cleanup.py` doesn't support. Remove an item only if this session created it or the user confirms it.

## Contents

- [Remote resources](#remote-resources)
- [Databases and Docker volumes](#databases-and-docker-volumes)
- [Scheduled jobs and tunnels](#scheduled-jobs-and-tunnels)
- [Large files outside the project](#large-files-outside-the-project)
- [Native Windows](#native-windows)
- [If the script cannot run](#if-the-script-cannot-run)

## Remote resources

Sessions can create resources in cloud accounts, and these resources can cost money. Check your list for the following items:

- Preview deployments and cloud sandboxes
- Database branches and storage buckets
- Test users
- Draft pull requests and test branches that were pushed
- Cloud agent sessions

For each resource, tell the user its name and account, and ask before you delete it. Other people can use the same resource. Don't search an account for resources that look unused.

## Databases and Docker volumes

Before you delete a test database, ask the user. Check that the host is local and that the name matches the database that this session created.

To check the contents of a Docker volume, run the following commands:

```bash
docker volume inspect VOLUME
docker ps -a --filter volume=VOLUME
docker run --rm -v VOLUME:/data:ro alpine ls -la /data
```

## Scheduled jobs and tunnels

| Item | Command |
|---|---|
| Cron jobs | `crontab -l` |
| macOS launch agents | `ls -lt ~/Library/LaunchAgents` |
| systemd user units | `systemctl --user list-units --type=service --type=timer` |
| Tunnels | `ps -axo pid,lstart,command`. In the output, look for `ngrok`, `cloudflared` or `ssh -R`. |

A tunnel makes a local port available on the internet. If this session opened a tunnel, close it.

## Large files outside the project

To find the largest folders in the home folder, run the following command:

```bash
du -xhd 2 ~ 2>/dev/null | sort -rh | head -30
```

The command can take several minutes. The largest folders often contain model files, virtual machine images or simulator runtimes. Show the results to the user, and let the user choose what to remove.

## Native Windows

`cleanup.py` doesn't run on native Windows. The following PowerShell commands list items and don't change anything:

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

If `ParentProcessId` doesn't match a running process, the program that started the process has exited. Windows reuses process IDs, so check that the parent process started before the child process. To stop a process, use `Stop-Process -Id`. Don't stop processes by name.

## If the script cannot run

Before you remove an item without the script, do the following checks:

| Item | Check |
|---|---|
| Process | Its full command, start time and parent: `ps -o pid,ppid,lstart,command -p PID` |
| Worktree | `git -C PATH status --porcelain`, then `git -C PATH ls-files -o -i --exclude-standard --directory` for ignored files such as `.env` |
| Worktree with a detached HEAD | `git for-each-ref --contains COMMIT`. If this prints nothing, the commits exist only there. |
| Folder | `lsof +D PATH` prints nothing if no process uses it |

To stop a process, run `kill PID`. If the process is still running after a few seconds, run `kill -9 PID`. To remove a worktree, run `git worktree remove PATH`. Don't use `--force`.
