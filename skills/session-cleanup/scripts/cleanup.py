#!/usr/bin/env python3
"""Find and remove what coding-agent sessions leave behind.

    cleanup.py scan                    list leftovers, change nothing
    cleanup.py clean --safe            show what the safe set would remove
    cleanup.py clean --safe --yes      remove the safe set
    cleanup.py clean ID [ID...] --yes  remove specific items from the scan

Every item gets one of three levels:

    safe    nothing is using it and it can be recreated
    review  removable, but only if you know it is no longer needed
    keep    holds unsaved work or is in use; this script refuses to remove it

Runs on macOS and Linux with Python 3.9 or later and no other packages.
"""

import argparse
import collections
import concurrent.futures
import hashlib
import json
import os
import plistlib
import re
import shutil
import signal
import stat
import subprocess
import sys
import time

MAC = sys.platform == "darwin"
LINUX = sys.platform.startswith("linux")
MINUTE, HOUR, DAY = 60, 3600, 86400
SAFE, REVIEW, KEEP = "safe", "review", "keep"
CATEGORIES = ("processes", "temp", "worktrees", "builds", "docker", "simulators")

BROWSER_PROFILE_IDLE = HOUR
TEMP_IDLE = DAY
LARGE_TEMP = 100 * 1024 * 1024
SIZE_SECONDS = 15

# Only these variables are ever read from another process. Its environment can
# hold secrets, so nothing else from it is stored or printed.
SESSION_VARS = ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID")
OWNER_VARS = ("CLAUDE_PID",)
MARKER_VARS = ("CLAUDECODE", "AI_AGENT", "GEMINI_CLI", "CURSOR_AGENT", "OPENCODE")
ENV_RE = re.compile(
    r"(?:^|\s)(%s)=(\S*)" % "|".join(SESSION_VARS + OWNER_VARS + MARKER_VARS)
)

AGENT_NAMES = {
    "claude", "codex", "cursor-agent", "gemini", "opencode", "aider", "goose",
    "amp", "crush", "copilot",
}
AGENT_PACKAGES = ("@anthropic-ai/claude-code", "@openai/codex", "@google/gemini-cli")

BROWSER_NAMES = re.compile(
    r"^(google[ -]chrome.*|chrome|chromium.*|chrome-headless-shell|headless_shell|"
    r"microsoft[ -]edge.*|msedge|firefox.*|nightly|camoufox.*)$",
    re.I,
)
AUTOMATION_FLAGS = re.compile(
    r"\s--?(headless(=\S+)?|enable-automation|remote-debugging-pipe|juggler-pipe|marionette)(\s|$)"
)

# Programs that run in the background on purpose and drive a browser.
AUTOMATION_DAEMONS = re.compile(
    r"agent-browser|playwright[-/]cli|playwright(-core)?/.*(run-driver|run-server|daemon)|"
    r"(chrome|gecko|safari|msedge)driver\b"
)
MULTIPLEXERS = re.compile(r"^(tmux.*|screen|zellij)$", re.I)

# Shared services and programs that hold state. An agent may have been the first
# thing to start one, but other work can depend on it.
SHARED_NAMES = re.compile(
    r"^(tmux.*|screen|zellij|ssh-agent|gpg-agent|scdaemon|docker.*|com\.docker.*|"
    r"colima|limactl|containerd.*|podman.*|adb|watchman|postgres|mysqld|mariadbd|"
    r"redis-server|mongod|ollama.*|bazel.*|buck2d|sccache|ccache|launchd|systemd|"
    r"dbus-daemon|caffeinate|code|cursor|zed|nvim|vim|emacs)$",
    re.I,
)
SHARED_COMMANDS = re.compile(r"GradleDaemon|KotlinCompileDaemon|/\.vscode(-server)?/|\.cursor-server/")

BROWSER_TEMP = re.compile(
    r"^(playwright_\w+dev_profile-|playwright-artifacts-|puppeteer_dev_\w+profile-|"
    r"\.?org\.chromium\.Chromium\.|lighthouse\.|rust_mozprofile)"
)
TOOL_TEMP = [
    (re.compile(r"^(jest_|vitest-|pytest-of-)"), "test runner"),
    (re.compile(r"^pip-(install|build|unpack|req-build|ephem|wheel|download|metadata)"), "pip"),
    (re.compile(r"^(npm-\d+-|yarn--\d+|bunx-)"), "JavaScript package manager"),
    (re.compile(r"^(go-build\d+|cargo-install|rustc)"), "compiler"),
]
TEMP_PROTECTED = re.compile(
    r"^(claude|codex|cursor|com\.apple\.|com\.docker|com\.google\.Chrome|\.com\.google\.Chrome|"
    r"ssh-|tmux-|gpg|systemd-private|snap|vscode|\.X|\.ICE|\.font|runtime-|dbus-)"
)
MKDTEMP = re.compile(r"mkd?s?temp|tmp_?dir|temp_?dir|tempfile|TemporaryDirectory|/tmp\b", re.I)
GENERIC_PREFIXES = {"tmp", "temp", "test", "tests", "build", "output", "data", "cache", "work"}

BUILD_KINDS = [
    ("test reports", "run the tests again",
     re.compile(r"^(test-results|playwright-report|blob-report|coverage|htmlcov|\.nyc_output)$")),
    ("tool caches", "the next run is slower",
     re.compile(r"^(\.turbo|\.vite|\.parcel-cache|\.cache|__pycache__|\.pytest_cache|\.mypy_cache|"
                r"\.ruff_cache|\.tox|\.nox|\.eslintcache|\.angular|\.gradle)$")),
    ("build outputs", "build again",
     re.compile(r"^(\.next|\.nuxt|\.output|\.svelte-kit|\.build|DerivedData|target|"
                r"(dist|build|out|cmake-build)([-_.].*)?)$")),
    ("installed dependencies", "install again", re.compile(r"^(node_modules|\.venv|venv)$")),
]
# Ignored files that usually exist nowhere else.
PRECIOUS = re.compile(
    r"(^|/)(\.env(\..+)?|\.dev\.vars|.*\.(db|sqlite3?|pem|key|p12|jks|keystore|mobileprovision)|"
    r"credentials.*|secrets?(\..+)?|.*\.local\.\w+|local\.properties)$",
    re.I,
)
RECREATED = re.compile(r"(\.tsbuildinfo|\.pyc|\.DS_Store|\.generated\.\w+)$")
CACHES = [
    ("npm", ["~/.npm"], "npm cache clean --force"),
    ("pnpm", ["~/Library/pnpm/store", "~/.local/share/pnpm/store"], "pnpm store prune"),
    ("Yarn", ["~/Library/Caches/Yarn", "~/.cache/yarn"], "yarn cache clean"),
    ("Bun", ["~/.bun/install/cache"], "bun pm cache rm"),
    ("uv", ["~/.cache/uv"], "uv cache prune"),
    ("pip", ["~/Library/Caches/pip", "~/.cache/pip"], "pip cache purge"),
    ("Hugging Face", ["~/.cache/huggingface"], "hf cache prune"),
    ("Go build", ["~/Library/Caches/go-build", "~/.cache/go-build"], "go clean -cache"),
    ("Cargo registry", ["~/.cargo/registry"], "cargo cache is refetched after you delete ~/.cargo/registry/cache"),
    ("Gradle", ["~/.gradle/caches"], "delete ~/.gradle/caches with no Gradle daemon running"),
    ("Playwright browsers", ["~/Library/Caches/ms-playwright", "~/.cache/ms-playwright"],
     "npx playwright uninstall --all"),
    ("Puppeteer browsers", ["~/.cache/puppeteer"], "npx @puppeteer/browsers clear"),
    ("Homebrew", ["~/Library/Caches/Homebrew"], "brew cleanup"),
    ("Xcode simulators", ["~/Library/Developer/CoreSimulator"], "xcrun simctl delete unavailable"),
]


# ---------------------------------------------------------------- helpers

def run(args, timeout=10, cwd=None):
    """Return stdout, or None if the command is missing, fails or is too slow."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["LC_ALL"] = "C"
    try:
        done = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=timeout, cwd=cwd, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None


def git(path, *args, **kwargs):
    # No optional locks and no fsmonitor, so that a scan writes nothing and
    # starts no daemon of its own.
    return run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", path] + list(args), **kwargs)


def human_size(count):
    if count is None:
        return "size not measured"
    for unit in ("B", "KB", "MB", "GB"):
        if count < 1000 or unit == "GB":
            return ("%.1f %s" if unit == "GB" else "%d %s") % (count, unit)
        count /= 1000.0


def human_time(seconds):
    if seconds < HOUR:
        return "%d min" % max(0, seconds // MINUTE)
    if seconds < 2 * DAY:
        return "%d h" % (seconds // HOUR)
    return "%d days" % (seconds // DAY)


def make_id(category, *identity):
    digest = hashlib.sha1("\0".join(str(part) for part in identity).encode()).hexdigest()
    return "%s-%s" % (category[0], digest[:7])


def is_under(path, parent):
    return path == parent or path.startswith(parent.rstrip("/") + "/")


def plural(count, word, many=None):
    return "%d %s" % (count, word if count == 1 else many or word + "s")


def item(category, level, title, identity, reasons, **extra):
    entry = {"id": make_id(category, *identity), "category": category, "level": level,
             "title": title, "reasons": [r for r in reasons if r], "size": None}
    entry.update(extra)
    return entry


def fill_sizes(items, seconds=SIZE_SECONDS):
    """Measure item paths in parallel, within one shared time limit."""
    end = time.time() + seconds

    def measure(paths):
        total = 0
        for start in range(0, len(paths), 200):
            left = end - time.time()
            out = run(["du", "-sk"] + paths[start:start + 200], timeout=left) if left > 0 else None
            if out is None:
                return None
            total += sum(int(line.split(None, 1)[0]) for line in out.splitlines()) * 1024
        return total

    wanted = [i for i in items if i["size"] is None and i.get("paths")]
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        for entry, size in zip(wanted, pool.map(lambda i: measure(i["paths"]), wanted)):
            entry["size"] = size


# ---------------------------------------------------------------- processes

class Process:
    __slots__ = ("pid", "ppid", "rss", "start", "command", "exe", "env", "cwd", "ports")

    def __init__(self, pid, ppid, rss, start, command):
        self.pid, self.ppid, self.rss, self.start, self.command = pid, ppid, rss, start, command
        self.exe, self.env, self.cwd, self.ports = command.split(" ")[0], {}, None, []

    @property
    def name(self):
        return os.path.basename(self.exe)

    @property
    def session(self):
        return next((self.env[v] for v in SESSION_VARS if self.env.get(v)), None)

    @property
    def is_agent(self):
        return self.name in AGENT_NAMES or any(p in self.command for p in AGENT_PACKAGES)

    @property
    def is_automation_browser(self):
        if "--type=" in self.command or not BROWSER_NAMES.match(self.name):
            return False
        return bool(AUTOMATION_FLAGS.search(self.command)
                    or BROWSER_TEMP.match(os.path.basename(self.profile or "")))

    @property
    def is_shared(self):
        """An application or service that must outlive the session."""
        if self.is_agent or SHARED_NAMES.match(self.name) or SHARED_COMMANDS.search(self.command):
            return True
        if self.is_automation_browser or "--type=" in self.command:
            return False
        return ".app/Contents/" in self.exe or bool(BROWSER_NAMES.match(self.name))

    @property
    def profile(self):
        match = re.search(r"--user-data-dir=(.+?)(?= --|$)", self.command) \
            or re.search(r"\s-profile (\S+)", self.command)
        if not match:
            return None
        # The command line does not show where an argument with spaces ends, so
        # drop words from the end until the folder exists.
        path = match.group(1).strip("\"' ")
        while " " in path and not os.path.isdir(path):
            path = path.rsplit(" ", 1)[0]
        return os.path.realpath(path)


class System:
    """One consistent reading of processes, open files and sessions."""

    def __init__(self):
        self.uid = os.getuid()
        self.processes = self._read_processes()
        self.available = bool(self.processes)
        self.children = collections.defaultdict(list)
        for process in self.processes.values():
            self.children[process.ppid].append(process.pid)
        self.my_chain = self._ancestors(os.getpid())
        self.my_session = next((os.environ[v] for v in SESSION_VARS if os.environ.get(v)), None)
        self.my_owner = self._my_owner()
        self.session_start = self.processes[self.my_owner].start if self.my_owner else None
        self._open_paths = None

    def _read_processes(self):
        out = run(["ps", "-axww", "-o", "pid=,ppid=,uid=,rss=,lstart=,command="], timeout=15)
        found = {}
        for line in (out or "").splitlines():
            parts = line.split(None, 9)
            if len(parts) < 10 or not parts[0].isdigit() or int(parts[2]) != self.uid:
                continue
            try:
                start = time.mktime(time.strptime(" ".join(parts[4:9])))
            except ValueError:
                continue
            found[int(parts[0])] = Process(int(parts[0]), int(parts[1]), int(parts[3]) * 1024, start, parts[9])
        if MAC:
            self._read_mac_details(found)
        else:
            for process in found.values():
                self._read_proc_details(process)
        return found

    @staticmethod
    def _read_mac_details(found):
        for line in (run(["ps", "-axww", "-o", "pid=,comm="]) or "").splitlines():
            pid, _, name = line.strip().partition(" ")
            if pid.isdigit() and int(pid) in found:
                found[int(pid)].exe = name.strip()
        for line in (run(["ps", "-axEww", "-o", "pid=,command="]) or "").splitlines():
            pid, _, text = line.strip().partition(" ")
            process = found.get(int(pid)) if pid.isdigit() else None
            if process and text.lstrip().startswith(process.command):
                process.env = dict(ENV_RE.findall(text.lstrip()[len(process.command):]))

    @staticmethod
    def _read_proc_details(process, proc="/proc"):
        base = "%s/%d/" % (proc, process.pid)
        try:
            with open(base + "cmdline", "rb") as handle:
                argv = handle.read().decode("utf-8", "replace").split("\0")
            if argv[0]:
                process.exe = argv[0] if " --" not in argv[0] else argv[0].split(" --")[0]
            with open(base + "environ", "rb") as handle:
                pairs = (p.partition("=") for p in handle.read().decode("utf-8", "replace").split("\0"))
                names = SESSION_VARS + OWNER_VARS + MARKER_VARS
                process.env = {k: v for k, _, v in pairs if k in names}
        except OSError:
            pass

    def _ancestors(self, pid):
        chain = []
        while pid in self.processes and pid not in chain:
            chain.append(pid)
            pid = self.processes[pid].ppid
        return chain

    def _my_owner(self):
        for name in OWNER_VARS:
            value = os.environ.get(name, "")
            if value.isdigit() and int(value) in self.processes:
                return int(value)
        return next((p for p in self.my_chain if self.processes[p].is_agent), None)

    def tree(self, pid):
        found, queue = [], [pid]
        while queue:
            current = queue.pop(0)
            if current in self.processes and current not in found:
                found.append(current)
                queue.extend(self.children[current])
        return found

    def is_detached(self, process):
        """True if whatever started the process has exited."""
        if process.ppid == 1:
            return True
        # On Linux, orphans can also go to a user service manager or a container init.
        try:
            with open("/proc/%d/comm" % process.ppid) as handle:
                return handle.read().strip() in ("systemd", "init", "tini", "dumb-init", "docker-init")
        except OSError:
            return False

    def holder(self, process):
        """Return the nearest agent, application or service above a process."""
        for pid in self._ancestors(process.ppid):
            if self.processes[pid].is_agent or self.processes[pid].is_shared:
                return self.processes[pid]
        return None

    def owner(self, process):
        """Return "this", "running", "ended", "agent" or "unknown"."""
        holder = self.holder(process)
        if holder and not holder.is_agent:
            # The marker was inherited through a program that people also use
            # by hand, so it does not show who started this process.
            return "unknown"
        if process.session and process.session == self.my_session:
            return "this"
        pid = next((int(process.env[v]) for v in OWNER_VARS if process.env.get(v, "").isdigit()), None)
        if pid:
            if pid == self.my_owner:
                return "this"
            agent = self.processes.get(pid)
            # A later start time means the number was reused by something else.
            return "running" if agent and agent.start <= process.start + 1 else "ended"
        if holder:
            return "this" if holder.pid == self.my_owner else "running"
        return "agent" if process.env else "unknown"

    def other_agents(self):
        return [p for p in self.processes.values() if p.is_agent and p.pid not in self.my_chain
                and not (p.ppid in self.processes and self.processes[p.ppid].is_agent)]

    @property
    def open_paths(self):
        """Files and working directories in use, as a set of real paths."""
        if self._open_paths is None:
            self._open_paths = set()
            if MAC or not os.path.isdir("/proc/self/fd"):
                self._read_lsof()
            else:
                self._read_proc_files()
        return self._open_paths

    def _read_lsof(self):
        # lsof exits 1 when it cannot read some files, so check the output only.
        try:
            out = subprocess.run(["lsof", "-nPw", "-u", str(self.uid), "-F", "pfn"], stdout=subprocess.PIPE,
                                 stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30).stdout
        except (OSError, subprocess.TimeoutExpired):
            out = b""
        process, descriptor = None, ""
        for line in out.decode("utf-8", "replace").splitlines():
            kind, value = line[:1], line[1:]
            if kind == "p":
                process = self.processes.get(int(value))
            elif kind == "f":
                descriptor = value
            elif kind == "n" and value.startswith("/"):
                self._open_paths.add(value)
                if descriptor == "cwd" and process:
                    process.cwd = value
        if not self._open_paths:
            raise SystemExit("Cannot list open files (lsof gave no output), so nothing can be called unused. Stopped.")

    def _read_proc_files(self):
        for process in self.processes.values():
            base = "/proc/%d/" % process.pid
            try:
                process.cwd = os.readlink(base + "cwd")
                self._open_paths.add(process.cwd)
                for descriptor in os.listdir(base + "fd"):
                    try:
                        target = os.readlink(base + "fd/" + descriptor)
                    except OSError:
                        continue
                    if target.startswith("/"):
                        self._open_paths.add(target)
            except OSError:
                continue

    def user_of(self, path):
        """Describe a process that works in or refers to path, or return None."""
        self.open_paths
        short = path[len("/private"):] if path.startswith("/private/") else path
        for process in self.processes.values():
            if process.cwd and is_under(process.cwd, path):
                return "%s (pid %d) is running in it" % (process.name, process.pid)
        for process in self.processes.values():
            if process.pid not in self.my_chain and re.search(re.escape(short) + r"(?![\w.-])", process.command):
                return "%s (pid %d) was started with it" % (process.name, process.pid)
        if any(is_under(opened, path) for opened in self.open_paths):
            return "a process has files open in it"
        return None

    def read_ports(self):
        try:
            out = subprocess.run(["lsof", "-nPw", "-a", "-u", str(self.uid), "-iTCP", "-sTCP:LISTEN", "-F", "pn"],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                 timeout=15).stdout.decode("utf-8", "replace")
        except (OSError, subprocess.TimeoutExpired):
            return False
        process = None
        for line in out.splitlines():
            if line[:1] == "p":
                process = self.processes.get(int(line[1:]))
            elif line[:1] == "n" and process:
                port = line.rsplit(":", 1)[-1]
                if port.isdigit() and int(port) not in process.ports:
                    process.ports.append(int(port))
        return True


OWNER_TEXT = {
    "this": "started by this session",
    "running": "belongs to another session that is still running",
    "ended": "its session has ended",
    "agent": "started by an agent, session unknown",
    "unknown": "the owner is unknown",
}


def scan_processes(system, context):
    if not system.available:
        context["skipped"].append("processes (ps gave no output)")
        return []
    if not system.read_ports():
        context["skipped"].append("listening ports (lsof is missing)")
    system.open_paths
    only = os.environ.get("SESSION_CLEANUP_PROCESS_FILTER")
    candidates = {}
    for process in system.processes.values():
        if process.pid in system.my_chain or __file__ in process.command:
            continue
        if "crashpad" in process.name:  # exits together with its browser or application
            continue
        if only and only not in process.command:
            continue
        detached = system.is_detached(process)
        in_project = process.ports and process.cwd and is_under(process.cwd, context["project"])
        orphan_mcp = detached and re.search(r"\bmcp\b|[-_/]mcp", process.command, re.I)
        if process.is_automation_browser or process.env or in_project or orphan_mcp:
            candidates[process.pid] = process

    items = []
    for pid, process in candidates.items():
        holder = system.holder(process)
        in_multiplexer = holder and MULTIPLEXERS.match(holder.name)
        if process.is_shared or (holder and not holder.is_agent and not in_multiplexer):
            continue
        # Report only the top of each tree.
        if any(a in candidates and not candidates[a].is_shared for a in system._ancestors(process.ppid)):
            continue
        tree = [system.processes[p] for p in system.tree(pid)]
        owner, detached = system.owner(process), system.is_detached(process)
        browsers = [p for p in tree if p.is_automation_browser]
        automation = process.is_automation_browser or AUTOMATION_DAEMONS.search(process.command)
        ports = sorted({port for p in tree for port in p.ports})
        holds_other = any(p.is_agent or p.is_shared or p.pid in system.my_chain for p in tree[1:])

        # A browser with a debugging port is detached by design, so this
        # session may still be connected to it.
        idle = process.is_automation_browser and "--remote-debugging-port" not in process.command
        if owner == "running" or holds_other:
            level = KEEP
        elif detached and automation and (owner == "ended" or (owner == "this" and idle)):
            level = SAFE
        else:
            level = REVIEW

        profiles = [p.profile for p in browsers if p.profile and os.path.isdir(p.profile)
                    and os.path.dirname(p.profile) in temp_roots()
                    and BROWSER_TEMP.match(os.path.basename(p.profile))]
        others = sorted({p.profile for p in browsers if p.profile} - set(profiles))
        items.append(item(
            "processes", level, "automated browser" if process.is_automation_browser else short_command(process),
            (pid, process.start),
            [OWNER_TEXT[owner],
             "runs inside %s, which may hold your own terminals" % holder.name if in_multiplexer else None,
             "whatever started it has exited" if detached else None,
             "has a debugging port, so this session may still use it" if owner == "this" and browsers and not idle else None,
             "contains an automated browser" if browsers and not process.is_automation_browser else None,
             "contains an application or another agent" if holds_other else None,
             "listening on port %s" % ", ".join(map(str, ports)) if ports else None,
             "running in %s" % process.cwd if process.cwd not in (None, "/") else None,
             "profile folder: %s" % ", ".join(others) if others else None,
             "its temporary profile is removed too" if profiles and level != KEEP else None],
            pid=pid, start=process.start, owner=owner, count=len(tree), age=time.time() - process.start,
            memory=sum(p.rss for p in tree), profiles=profiles, tree=[(p.pid, p.start) for p in tree]))
    return items


def hide_secrets(text):
    text = re.sub(r"(?i)\b(bearer|basic)\s+[^\s'\"]+", r"\1 ...", text)
    text = re.sub(r"(?i)((?:token|secret|passw(?:or)?d|passphrase|api[-_]?key|credential)[^\s=:]*\s*[=:\s]\s*)"
                  r"(\"[^\"]*\"|'[^']*'|[^\s'\"]+)", r"\1...", text)
    return re.sub(r"//[^/@\s]+@", "//...@", text)


def short_command(process):
    text = hide_secrets(process.command)
    shell = re.search(r"eval '(.+?)'", text)
    return (shell.group(1) if shell else text.replace(os.path.expanduser("~"), "~"))[:110]


# ---------------------------------------------------------------- temp folders

def temp_roots():
    configured = os.environ.get("SESSION_CLEANUP_TMP_ROOTS")
    roots = configured.split(":") if configured else [os.environ.get("TMPDIR", "/tmp"), "/tmp"]
    return list(dict.fromkeys(os.path.realpath(r) for r in roots if r and os.path.isdir(r)))


def last_change(path, info):
    """Newest modification time in the top two levels, which is enough to spot use."""
    newest = info.st_mtime
    try:
        for count, entry in enumerate(os.scandir(path)):
            newest = max(newest, entry.stat(follow_symlinks=False).st_mtime)
            if count > 200:
                break
    except OSError:
        pass
    return newest


def temp_prefix(name, counts=None):
    """Split "my-test-a1B2c3" into its fixed part, for the usual random suffixes."""
    options = [name[:-k] for k in (6, 8, 10)
               if len(name) > k + 1 and name[-k - 1] in "-_." and re.match(r"^\w+$", name[-k:])]
    number = re.match(r"^(.*[-_.])\d{5,}$", name)
    if number:
        options.append(number.group(1))
    if counts is None:
        return options
    return max(options, key=lambda p: (counts[p], len(p)), default=None)


def find_sources(project, prefixes):
    """Find the project code that creates temp folders with these prefixes."""
    usable = [p for p in prefixes if len(p) >= 6 and p.strip("-_.").lower() not in GENERIC_PREFIXES]
    if not usable:
        return {}
    args = ["grep", "-n", "-I", "-F", "--untracked"]
    for prefix in usable:
        args += ["-e", prefix]
    found = {}
    for line in (git(project, *args, timeout=15) or "").splitlines():
        file, number, text = (line.split(":", 2) + ["", ""])[:3]
        for prefix in usable:
            if prefix in found or prefix not in text or not number.isdigit():
                continue
            try:
                with open(os.path.join(project, file), errors="replace") as handle:
                    lines = handle.readlines()
            except OSError:
                continue
            near = "".join(lines[max(0, int(number) - 4):int(number) + 3])
            if MKDTEMP.search(near):
                found[prefix] = "%s:%s" % (file, number)
    return found


def scan_temp(system, context):
    now, items, loose, unknown = time.time(), [], [], []
    for root in temp_roots():
        busy = set()
        for path in system.open_paths:
            if path.startswith(root + "/"):
                busy.add(path[len(root) + 1:].split("/", 1)[0])
        forms = {root, root[len("/private"):] if root.startswith("/private/") else root}
        pattern = re.compile("(?:%s)/([^/\\s\"'=:,]+)" % "|".join(map(re.escape, forms)))
        for process in system.processes.values():
            busy.update(pattern.findall(process.command))

        entries = []
        for entry in os.scandir(root):
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if (info.st_uid == system.uid and stat.S_ISDIR(info.st_mode) and entry.name not in busy
                    and not TEMP_PROTECTED.match(entry.name) and not os.path.ismount(entry.path)):
                entries.append((entry.name, entry.path, now - last_change(entry.path, info), info))

        counts = collections.Counter(p for name, *_ in entries for p in temp_prefix(name))
        groups = collections.defaultdict(list)
        for name, path, idle, info in entries:
            tool = "browser automation" if BROWSER_TEMP.match(name) else next(
                (label for regex, label in TOOL_TEMP if regex.match(name)), None)
            prefix = temp_prefix(name, counts)
            if tool:
                groups[("tool", tool)].append((path, idle))
            elif prefix and counts[prefix] >= 3 and prefix not in ("tmp.", "tmp-"):
                groups[("prefix", prefix)].append((path, idle))
            else:
                loose.append((name, path, idle, info))

        sources = find_sources(context["project"], [key for kind, key in groups if kind == "prefix"])
        ours = {True: [], False: []}
        for (kind, key), members in sorted(groups.items()):
            limit = BROWSER_PROFILE_IDLE if key == "browser automation" else TEMP_IDLE
            for old in (True, False):
                chosen = sorted((p, idle) for p, idle in members if (idle >= limit) == old)
                if not chosen:
                    continue
                if key in sources:
                    ours[old].append({"prefix": key, "source": sources[key], "folders": chosen})
                    continue
                paths, newest = [p for p, _ in chosen], min(idle for _, idle in chosen)
                recent = any(system.session_start and os.lstat(p).st_ctime >= system.session_start for p in paths)
                group = item(
                    "temp", SAFE if kind == "tool" and old else REVIEW,
                    "%s %s" % (plural(len(paths), "temp folder"), "from " + key if kind == "tool" else "named %s*" % key),
                    paths, ["last changed %s ago" % human_time(newest), "no process uses them",
                            "the code that creates them is not in this project" if kind == "prefix" else None],
                    paths=paths, age=newest, recent=recent)
                (items if kind == "tool" else unknown).append(group)
        for old, found in ours.items():
            if not found:
                continue
            found.sort(key=lambda g: -len(g["folders"]))
            paths = [p for g in found for p, _ in g["folders"]]
            newest = min(idle for g in found for _, idle in g["folders"])
            items.append(item(
                "temp", SAFE if old else REVIEW, "%s created by this project's code" % plural(len(paths), "temp folder"),
                paths, ["last changed %s ago" % human_time(newest), "no process uses them"] +
                ["%d named %s* from %s" % (len(g["folders"]), g["prefix"], g["source"]) for g in found[:4]] +
                ["%s in the JSON output" % plural(len(found) - 4, "more name") if len(found) > 4 else None],
                paths=paths, age=newest,
                sources=[{"prefix": g["prefix"], "source": g["source"], "count": len(g["folders"])} for g in found]))

    fill = [item("temp", REVIEW, path, (path, info.st_ino),
                 ["last changed %s ago" % human_time(idle), "no process uses it",
                  "created after this session started" if born_after(info, system.session_start) else None,
                  "contains a git repository; check it for unpushed work" if has_repository(path) else None],
                 paths=[path], age=idle, recent=born_after(info, system.session_start))
            for name, path, idle, info in loose] + unknown
    # Most unknown folders are small and belong to other programs, so list
    # only the large ones and those that appeared during this session.
    fill_sizes(fill)
    items += [i for i in fill if i["recent"] or (i["size"] or 0) >= LARGE_TEMP]
    return items


def born_after(info, moment):
    return bool(moment and getattr(info, "st_birthtime", info.st_ctime) >= moment)


def has_repository(path):
    try:
        return os.path.exists(os.path.join(path, ".git")) or any(
            os.path.exists(os.path.join(e.path, ".git")) for e in os.scandir(path) if e.is_dir(follow_symlinks=False))
    except OSError:
        return False


# ---------------------------------------------------------------- worktrees

def scan_worktrees(system, context):
    listing = git(context["project"], "worktree", "list", "--porcelain")
    if listing is None:
        context["skipped"].append("worktrees (not a git repository)")
        return []
    trees = []
    for block in listing.strip().split("\n\n"):
        fields = {}
        for line in block.splitlines():
            key, _, value = line.partition(" ")
            fields[key] = value
        trees.append(fields)
    main = trees[0].get("worktree", "")
    base = default_branch(main)
    system.open_paths
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        return list(pool.map(lambda t: inspect_worktree(system, context, main, base, t), trees[1:]))


def default_branch(repository):
    head = git(repository, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    options = [head.strip()] if head else []
    for name in options + ["origin/main", "origin/master", "main", "master"]:
        if git(repository, "rev-parse", "--verify", "--quiet", name + "^{commit}"):
            return name
    return None


def inspect_worktree(system, context, main, base, fields):
    path, head = fields["worktree"], fields.get("HEAD", "")
    branch = fields.get("branch", "").replace("refs/heads/", "", 1)
    missing = not os.path.isdir(path)
    keep, notes = [], []

    if "locked" in fields:
        keep.append("locked%s" % (": " + fields["locked"] if fields["locked"] else ""))
    if not branch and head and not (git(main, "for-each-ref", "--count=1", "--contains", head) or "").strip():
        keep.append("its commits are on no branch; run: git branch NAME %s" % head[:12])
    if missing:
        removable_media = re.match(r"^/(Volumes|mnt|media|run/media)/", path)
        notes.append("the folder no longer exists; only git's record of it is left")
        if removable_media:
            notes.append("the path is on a separate drive that may not be connected")
        level = KEEP if keep else REVIEW if removable_media else SAFE
        return item("worktrees", level, path, (path, head), keep + notes, path=path, main=main, size=0)

    status = git(path, "status", "--porcelain", timeout=30)
    if status is None:
        keep.append("git status failed or was too slow")
    elif status.strip():
        keep.append("has %s" % plural(len(status.splitlines()), "uncommitted change"))
    user = system.user_of(path)
    if user:
        keep.append(user)
    if is_under(context["project"], path):
        keep.append("this is the folder being scanned")

    ignored = (git(path, "ls-files", "-o", "-i", "--exclude-standard", "--directory", "-z", timeout=30) or "").split("\0")
    ignored = [name.rstrip("/") for name in ignored if name]
    unique = [n for n in ignored if PRECIOUS.search(n) and not same_file(os.path.join(path, n), os.path.join(main, n))]
    if unique:
        keep.append("has ignored files that differ from the main checkout: %s" % ", ".join(unique[:5]))
    other = [n for n in ignored if n not in unique and not build_kind(n) and not PRECIOUS.search(n)
             and not RECREATED.search(n)]
    if other:
        notes.append("removing it also deletes %s, such as %s" % (
            plural(len(other), "ignored file or folder", "ignored files or folders"), ", ".join(other[:3])))

    if branch:
        ahead = git(path, "rev-list", "--count", "HEAD", "--not", "--remotes")
        merged = base and run(["git", "-C", path, "merge-base", "--is-ancestor", "HEAD", base]) is not None
        notes.append("branch %s stays in the repository (%s)" % (
            branch, "merged into %s" % base if merged
            else "%s not on a remote" % plural(int(ahead), "commit") if ahead and int(ahead) else "pushed"))
    else:
        notes.append("detached HEAD at %s, which other branches contain" % head[:9])

    git_dir = (git(path, "rev-parse", "--absolute-git-dir") or "").strip()
    used = [os.path.getmtime(os.path.join(git_dir, f)) for f in ("HEAD", "index", "logs/HEAD")
            if git_dir and os.path.exists(os.path.join(git_dir, f))]
    age = time.time() - max(used) if used else None
    if age is not None:
        notes.append("last git activity %s ago" % human_time(age))
    return item("worktrees", KEEP if keep else REVIEW, path, (path, head), keep + notes,
                path=path, main=main, paths=[path], age=age, ignored=other)


def same_file(first, second):
    try:
        if os.path.isdir(first) or os.path.getsize(first) != os.path.getsize(second):
            return False
        with open(first, "rb") as a, open(second, "rb") as b:
            return a.read() == b.read()
    except OSError:
        return False


# ---------------------------------------------------------------- build output

def build_kind(name):
    return next((k for k in BUILD_KINDS if k[2].match(os.path.basename(name))), None)


def scan_builds(system, context):
    items, project = [], context["project"]
    listing = git(project, "ls-files", "-o", "-i", "--exclude-standard", "--directory", "-z", timeout=30)
    if listing is None:
        context["skipped"].append("build output (not a git repository)")
    kinds = collections.defaultdict(list)
    for name in (listing or "").split("\0"):
        kind = build_kind(name.rstrip("/")) if name.endswith("/") else None
        if kind:
            kinds[kind[:2]].append(os.path.join(project, name.rstrip("/")))
    for (label, cost), paths in kinds.items():
        folders = sorted(paths)
        used = [p for p in system.open_paths if is_under(p, project)]
        busy = [f for f in folders if any(is_under(p, f) for p in used)]
        items.append(item(
            "builds", KEEP if busy else REVIEW,
            "%s in this project (%s)" % (label, plural(len(folders), "folder")), folders,
            ["in use: %s" % os.path.relpath(busy[0], project) if busy else None,
             "ignored by git", "to get it back: %s" % cost],
            paths=folders))

    derived = os.path.expanduser("~/Library/Developer/Xcode/DerivedData")
    stale = []
    for name in sorted(os.listdir(derived)) if MAC and os.path.isdir(derived) else []:
        folder = os.path.join(derived, name)
        try:
            with open(os.path.join(folder, "info.plist"), "rb") as handle:
                workspace = plistlib.load(handle).get("WorkspacePath", "")
        except Exception:
            continue
        if workspace and not os.path.exists(workspace) and not workspace.startswith("/Volumes/") \
                and not system.user_of(folder):
            stale.append((folder, workspace))
    if stale:
        examples = list(dict.fromkeys(os.path.basename(w) for _, w in stale))
        items.append(item("builds", SAFE, plural(len(stale), "Xcode build folder") + " with no project",
                          [f for f, _ in stale],
                          ["the projects no longer exist at their recorded paths, such as %s" % ", ".join(examples[:4]),
                           "Xcode builds them again if needed"], paths=[f for f, _ in stale]))
    return items


# ---------------------------------------------------------------- Docker and simulators

def scan_docker(system, context):
    if not shutil.which("docker"):
        return []
    # Name the fields: "{{json .}}" also measures sizes, which is slow and fails
    # if a single container is damaged.
    fields = ",".join('"%s":{{json .%s}}' % (f, f) for f in ("ID", "Names", "Image", "State", "Status", "Labels"))
    listing = run(["docker", "ps", "-a", "--no-trunc", "--format", "{%s}" % fields], timeout=8)
    if listing is None:
        context["skipped"].append("Docker (not running, or it returned an error)")
        return []
    projects = collections.defaultdict(list)
    for line in listing.splitlines():
        row = json.loads(line)
        row["labels"] = dict(part.partition("=")[::2] for part in row.get("Labels", "").split(","))
        row["running"] = row.get("State") in ("running", "paused", "restarting")
        projects[row["labels"].get("com.docker.compose.project") or row["ID"]].append(row)

    items = []
    for name, rows in projects.items():
        first = rows[0]
        running = [row["ID"] for row in rows if row["running"]]
        testing = first["labels"].get("org.testcontainers") == "true"
        folder = first["labels"].get("com.docker.compose.project.working_dir")
        gone = folder and not os.path.isdir(folder)
        # In a running project, a stopped container is often a finished setup step.
        if running and not testing and not gone:
            continue
        compose = "com.docker.compose.project" in first["labels"]
        items.append(item(
            "docker", SAFE if testing and not running else REVIEW,
            "%s of Compose project %s" % (plural(len(rows), "container"), name) if compose
            else "container %s (%s)" % (first.get("Names"), first.get("Image")),
            sorted((row["ID"], row.get("State")) for row in rows),
            [first.get("Status"), "%d of them running" % len(running) if running and compose else None,
             "created by Testcontainers for a test" if testing else None,
             "its folder no longer exists: %s" % folder if gone else None,
             "its folder still exists, so this can be a project you use: %s" % folder if folder and not gone else None,
             None if testing else "files written inside a container are deleted with it; named volumes stay"],
            containers=[row["ID"] for row in rows], running=running, size=0))

    images = run(["docker", "images", "--filter", "dangling=true", "--no-trunc", "--format", "{{.ID}}"], timeout=8)
    everything = [row["ID"] for rows in projects.values() for row in rows]
    needed = run(["docker", "inspect", "--format", "{{.Image}}"] + everything, timeout=15) if everything else ""
    if needed is None:
        context["skipped"].append("untagged images (cannot tell which ones containers need)")
    ids = sorted(set((images or "").split()) - set((needed or "").split())) if needed is not None else []
    if ids:
        items.append(item("docker", REVIEW, plural(len(ids), "untagged image"), ids,
                          ["no container needs them", "left by builds that failed or were replaced",
                           "to get them back: build again"], images=ids))
    volumes = run(["docker", "volume", "ls", "--filter", "dangling=true", "--format", "{{.Name}}"], timeout=8)
    if volumes and volumes.split():
        items.append(item("docker", KEEP, plural(len(volumes.split()), "volume") + " not attached to a container",
                          volumes.split(), ["volumes can hold databases; inspect and remove them by hand"]))
    return items


def scan_simulators(system, context):
    if not MAC or run(["xcode-select", "-p"], timeout=5) is None:
        return []
    listing = run(["xcrun", "simctl", "list", "devices", "booted", "-j"], timeout=15)
    if listing is None:
        return []
    return [item("simulators", REVIEW, "iOS simulator %s" % device["name"], (device["udid"],),
                 ["running; it is shut down, not erased"], udid=device["udid"], size=0)
            for devices in json.loads(listing).get("devices", {}).values() for device in devices]


# ---------------------------------------------------------------- scan

SCANNERS = {"processes": scan_processes, "temp": scan_temp, "worktrees": scan_worktrees,
            "builds": scan_builds, "docker": scan_docker, "simulators": scan_simulators}


def project_root(path):
    path = os.path.realpath(path)
    return (git(path, "rev-parse", "--show-toplevel") or path).strip()


def scan(project, only=None, seconds=SIZE_SECONDS):
    system, context = System(), {"project": project_root(project), "skipped": []}
    skip = set(filter(None, os.environ.get("SESSION_CLEANUP_SKIP", "").split(",")))
    items = []
    for name in CATEGORIES:
        if (not only or name in only) and name not in skip:
            items += SCANNERS[name](system, context)
    if seconds:
        fill_sizes(items, seconds)
    order = {SAFE: 0, REVIEW: 1, KEEP: 2}
    items.sort(key=lambda i: (order[i["level"]], CATEGORIES.index(i["category"]), -(i["size"] or 0)))
    return system, context, items


def scan_caches(seconds):
    found = [{"title": name, "paths": [p for p in map(os.path.expanduser, paths) if os.path.isdir(p)],
              "size": None, "command": command} for name, paths, command in CACHES]
    found = [entry for entry in found if entry["paths"]]
    fill_sizes(found, seconds)
    return sorted(found, key=lambda e: -(e["size"] or 0))


def describe(entry):
    if entry["category"] == "processes":
        # Shared memory is counted once per process, so this is an upper limit.
        amount = "up to %s memory, %s, running %s" % (
            human_size(entry["memory"]), plural(entry["count"], "process", "processes"), human_time(entry["age"]))
    elif entry["size"] or entry.get("paths"):
        amount = human_size(entry["size"])
    else:
        amount = ""
    return "%s  %s%s\n      %s" % (entry["id"], entry["title"], " [%s]" % amount if amount else "",
                                   "; ".join(entry["reasons"]))


def print_scan(system, context, items, caches, project):
    usage = shutil.disk_usage(project)
    print("Disk: %s free of %s" % (human_size(usage.free), human_size(usage.total)))
    if system.session_start:
        print("This session's agent process started %s ago" % human_time(time.time() - system.session_start))
    others = len(system.other_agents())
    if others:
        print("Other agent sessions running: %d. Items you do not recognize may be theirs." % others)
    headings = {SAFE: "Safe to remove", REVIEW: "Remove only if no longer needed", KEEP: "Keep"}
    for level, heading in headings.items():
        chosen = [i for i in items if i["level"] == level]
        if chosen:
            total = sum(i["size"] or 0 for i in chosen)
            print("\n%s (%s%s)" % (heading, plural(len(chosen), "item"), ", " + human_size(total) if total else ""))
            for entry in chosen:
                print("  " + describe(entry))
    if not items:
        print("\nNothing found.")
    if caches is not None:
        print("\nShared caches (this script does not remove them)")
        for entry in caches:
            print("  %s: %s. Command: %s" % (entry["title"], human_size(entry["size"]), entry["command"]))
    if context["skipped"]:
        print("\nNot checked: %s" % "; ".join(context["skipped"]))


# ---------------------------------------------------------------- clean

def alive(pid, start):
    out = run(["ps", "-o", "stat=,lstart=", "-p", str(pid)])
    parts = (out or "").split(None, 1)
    if len(parts) < 2 or parts[0].startswith("Z"):
        return False
    return abs(time.mktime(time.strptime(parts[1].strip())) - start) < 2


def stop_tree(entry):
    """Ask the process to exit, then its leftovers, then force what remains."""
    if not alive(entry["pid"], entry["start"]):
        return "already gone"
    blocked = set(System().my_chain) | {0, 1}
    members = [(pid, start) for pid, start in entry["tree"] if pid not in blocked]
    forced = False
    for targets, number, wait in ((members[:1], signal.SIGTERM, 5), (members, signal.SIGTERM, 2),
                                  (members, signal.SIGKILL, 2)):
        left = [pid for pid, start in targets if alive(pid, start)]
        for pid in left:
            try:
                os.kill(pid, number)
            except ProcessLookupError:
                pass
        forced = forced or bool(left and number == signal.SIGKILL)
        end = time.time() + wait
        while time.time() < end and any(alive(pid, start) for pid, start in targets):
            time.sleep(0.2)
        if not any(alive(pid, start) for pid, start in members):
            break
    else:
        raise RuntimeError("some processes did not exit")
    for profile in entry["profiles"]:
        if os.path.isdir(profile):
            remove_folder(profile, temp_roots())
    return "stopped by force" if forced else "stopped"


def remove_folder(path, parents=None):
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or os.path.ismount(path):
        raise RuntimeError("not a plain folder you own: %s" % path)
    if os.path.realpath(path) != path or (parents and os.path.dirname(path) not in parents):
        raise RuntimeError("the path changed: %s" % path)

    try:
        shutil.rmtree(path)
    except PermissionError:
        # Some tools, such as the Go module cache, write read-only folders.
        os.chmod(path, 0o700)
        for base, folders, _ in os.walk(path):
            for name in folders:
                if not os.path.islink(os.path.join(base, name)):
                    os.chmod(os.path.join(base, name), 0o700)
        shutil.rmtree(path)


def remove(entry):
    category = entry["category"]
    if category == "processes":
        return stop_tree(entry)
    if category == "worktrees":
        # Without --force, git itself refuses if the worktree has changes.
        done = subprocess.run(["git", "-C", entry["main"], "worktree", "remove", entry["path"]],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if done.returncode:
            raise RuntimeError(done.stderr.decode("utf-8", "replace").strip())
        return "removed"
    if category == "docker":
        if "containers" in entry:
            command = ["docker", "rm"] + entry["containers"]
            if entry["running"]:
                subprocess.run(["docker", "stop"] + entry["running"], stdout=subprocess.DEVNULL, timeout=120)
        else:
            command = ["docker", "rmi"] + entry["images"]
        done = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=300)
        if done.returncode:
            raise RuntimeError(done.stderr.decode("utf-8", "replace").strip().splitlines()[0])
        return "removed"
    if category == "simulators":
        subprocess.run(["xcrun", "simctl", "shutdown", entry["udid"]], check=True, timeout=60)
        return "shut down"
    for path in filter(os.path.lexists, entry["paths"]):
        remove_folder(path, temp_roots() if category == "temp" else None)
    return "removed"


def clean(args):
    categories = [c for c in CATEGORIES if args.safe or any(i.startswith(c[0] + "-") for i in args.ids)]
    only = [c for c in categories if not args.only or c in args.only]
    # Scan again so that every decision uses the current state, not the state
    # at the time of the earlier scan.
    _, _, items = scan(args.project, only)
    by_id = {i["id"]: i for i in items}
    chosen, problems = [], []
    for wanted in args.ids:
        entry = by_id.get(wanted)
        if not entry:
            problems.append("%s: not found. It is gone or has changed; scan again." % wanted)
        elif entry["level"] == KEEP:
            problems.append("%s: refused. %s: %s" % (wanted, entry["title"], "; ".join(entry["reasons"])))
        elif entry not in chosen:
            chosen.append(entry)
    if args.safe:
        chosen += [i for i in items if i["level"] == SAFE and i not in chosen]

    if not args.yes:
        print("Would remove %s. Add --yes to do it." % plural(len(chosen), "item"))
        for entry in chosen:
            print("  " + describe(entry))
    else:
        before = shutil.disk_usage(args.project).free
        for entry in chosen:
            try:
                outcome = remove(entry)
                print("  %s  %s: %s" % (entry["id"], entry["title"], outcome))
                record(entry, outcome)
            except Exception as error:
                problems.append("%s: failed. %s" % (entry["id"], error))
        print("Free disk space went from %s to %s." % (
            human_size(before), human_size(shutil.disk_usage(args.project).free)))
    for problem in problems:
        print("  " + problem)
    return 1 if problems else 0


# ---------------------------------------------------------------- history and hooks

def state_file(name):
    folder = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "session-cleanup")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, name)


def record(entry, outcome, by="command"):
    try:
        path = state_file("history.jsonl")
        lines = open(path).readlines()[-499:] if os.path.exists(path) else []
        lines.append(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "by": by, "category": entry["category"],
                                 "title": entry["title"], "outcome": outcome, "size": entry["size"]}) + "\n")
        with open(path, "w") as handle:
            handle.writelines(lines)
    except OSError:
        pass


def low_disk(path):
    minimum = float(os.environ.get("SESSION_CLEANUP_MIN_FREE_GB", "10")) * 1e9
    free = shutil.disk_usage(path).free
    return free if free < minimum else None


def hook(event):
    """Claude Code hooks. A failure here must never disturb the session."""
    try:
        data = json.load(sys.stdin)
    except ValueError:
        data = {}
    cwd = data.get("cwd") if os.path.isdir(data.get("cwd") or "") else os.getcwd()
    session = str(data.get("session_id") or "")

    if event == "session-end":
        # Claude Code allows plugin hooks 1.5 seconds here, so a separate
        # process does the work after the session has exited.
        owner = System().my_owner
        if session and owner and data.get("reason") not in ("clear", "resume") \
                and os.environ.get("SESSION_CLEANUP_AUTO", "1") != "0":
            subprocess.Popen([sys.executable, os.path.abspath(__file__), "after-exit", session, str(owner)],
                             start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, cwd="/")
        return

    free, message = low_disk(cwd), None
    if free is not None:
        path = state_file("warned.json")
        try:
            with open(path) as handle:
                warned = json.load(handle)
        except (OSError, ValueError):
            warned = []
        if event == "session-start" or session not in warned:
            message = "Low disk space: %s free. The session-cleanup skill can find leftovers to remove." % human_size(free)
            with open(path, "w") as handle:
                json.dump([s for s in warned if s != session][-49:] + [session], handle)
    if message:
        output = {"systemMessage": message}
        if event == "session-start":
            output["hookSpecificOutput"] = {"hookEventName": "SessionStart", "additionalContext": message}
        print(json.dumps(output))


def after_exit(session, owner):
    """Stop automated browsers that the ended session left running. Nothing else."""
    owner = int(owner)
    # Without its own session ID, this process treats the session as ended and
    # leaves browsers alone if the same session was resumed in the meantime.
    for name in SESSION_VARS:
        os.environ.pop(name, None)
    started = System().processes.get(owner)
    end = time.time() + 30
    while started and alive(owner, started.start):
        if time.time() > end:
            return
        time.sleep(0.5)
    time.sleep(1)
    system, _, items = scan("/", ["processes"], seconds=0)
    for entry in items:
        if entry["level"] == SAFE and system.processes[entry["pid"]].session == session:
            try:
                record(entry, stop_tree(entry), by="session end")
            except Exception as error:
                record(entry, "failed: %s" % error, by="session end")


# ---------------------------------------------------------------- command line

def category_list(text):
    names = [n.strip() for n in text.split(",") if n.strip()]
    unknown = [n for n in names if n not in CATEGORIES]
    if unknown:
        raise argparse.ArgumentTypeError("unknown: %s. Choose from: %s" % (", ".join(unknown), ", ".join(CATEGORIES)))
    return names


def main():
    if not (MAC or LINUX):
        raise SystemExit("cleanup.py supports macOS and Linux. On Windows, run it in WSL or follow "
                         "references/manual-checks.md.")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("scan", "clean"):
        sub = commands.add_parser(name)
        sub.add_argument("--project", default=os.getcwd(), help="project folder (default: current folder)")
        sub.add_argument("--only", type=category_list, help="comma-separated: %s" % ", ".join(CATEGORIES))
        if name == "scan":
            sub.add_argument("--json", action="store_true", help="print JSON")
            sub.add_argument("--caches", action="store_true", help="also measure shared caches")
            sub.add_argument("--seconds", type=float, default=SIZE_SECONDS,
                             help="time limit for measuring sizes (default: %(default)s)")
        else:
            sub.add_argument("ids", nargs="*", help="item IDs from the scan")
            sub.add_argument("--safe", action="store_true", help="include every item marked safe")
            sub.add_argument("--yes", action="store_true", help="remove the items instead of listing them")
    commands.add_parser("hook").add_argument("event", choices=["session-start", "stop", "session-end"])
    late = commands.add_parser("after-exit")
    late.add_argument("session")
    late.add_argument("owner")
    args = parser.parse_args()

    if args.command == "hook":
        try:
            hook(args.event)
        except Exception as error:
            print("session-cleanup: %s" % error, file=sys.stderr)
        return 0
    if args.command == "after-exit":
        after_exit(args.session, args.owner)
        return 0
    if args.command == "clean":
        if not args.ids and not args.safe:
            parser.error("give item IDs or --safe")
        return clean(args)
    system, context, items = scan(args.project, args.only, args.seconds)
    caches = scan_caches(args.seconds) if args.caches else None
    if args.json:
        print(json.dumps({"project": context["project"], "free_bytes": shutil.disk_usage(args.project).free,
                          "session_started": system.session_start, "skipped": context["skipped"],
                          "items": items, "caches": caches}, indent=2))
    else:
        print_scan(system, context, items, caches, args.project)
    return 0


if __name__ == "__main__":
    sys.exit(main())
