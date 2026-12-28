"""Tests for cleanup.py. Run with: python3 -m unittest discover tests

Each test has its own temp folder, home folder and repository. The process
filter limits every scan to programs started from that folder.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "skills", "session-cleanup", "scripts", "cleanup.py")
OLD = 30 * 86400


class Case(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="cleanup-test-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        for name in ("tmp", "home", "bin", "state"):
            os.mkdir(os.path.join(self.root, name))
        self.repo = os.path.join(self.root, "project")
        self.env = {
            "PATH": os.path.join(self.root, "bin") + ":" + os.environ["PATH"],
            "HOME": os.path.join(self.root, "home"),
            "XDG_STATE_HOME": os.path.join(self.root, "state"),
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "SESSION_CLEANUP_TMP_ROOTS": os.path.join(self.root, "tmp"),
            "SESSION_CLEANUP_PROCESS_FILTER": self.root,
            "SESSION_CLEANUP_SKIP": "docker,simulators",
            "CLAUDE_CODE_SESSION_ID": "this-session",
            "CLAUDE_PID": str(os.getpid()),
        }
        self.git(self.root, "init", "-q", "-b", "main", self.repo)
        self.write("project/.gitignore", "node_modules/\n.env*\nlogs/\n/dist/\n")
        self.write("project/readme.md", "hello\n")
        self.commit(self.repo)

    # -- helpers

    def path(self, *parts):
        return os.path.join(self.root, *parts)

    def write(self, name, text="x", age=0):
        path = self.path(name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(text)
        return path

    def age(self, name, seconds=OLD):
        """Backdate a folder and everything in it."""
        moment = time.time() - seconds
        for base, folders, files in os.walk(self.path(name), topdown=False):
            for entry in files + folders:
                os.utime(os.path.join(base, entry), (moment, moment))
        os.utime(self.path(name), (moment, moment))

    def git(self, folder, *args):
        return subprocess.run(["git", "-C", folder, "-c", "user.name=t", "-c", "user.email=t@example.com"] + list(args),
                              check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=dict(self.env)).stdout.decode()

    def commit(self, folder, message="work"):
        self.git(folder, "add", "-A")
        self.git(folder, "commit", "-q", "-m", message)

    def worktree(self, name, *args):
        path = self.path("trees", name)
        self.git(self.repo, "worktree", "add", "-q", *(args or ("-b", name)), path)
        return path

    def run_script(self, *args, **options):
        done = subprocess.run([sys.executable, SCRIPT] + list(args), cwd=self.repo,
                              env=dict(self.env, **options.get("env", {})), input=options.get("input", "").encode(),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.assertNotIn(b"Traceback", done.stderr, done.stderr.decode())
        return done.returncode, done.stdout.decode()

    def scan(self, only):
        code, out = self.run_script("scan", "--json", "--only", only)
        self.assertEqual(code, 0)
        self.raw = out
        return json.loads(out)["items"]

    def only_item(self, category, text=""):
        found = [i for i in self.scan(category) if text in json.dumps(i)]
        self.assertEqual(len(found), 1, found)
        return found[0]

    def clean(self, *args):
        return self.run_script("clean", *(args + ("--yes",)))


@unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
class Processes(Case):
    def setUp(self):
        super().setUp()
        self.started = []
        self.addCleanup(self.stop_all)
        subprocess.run(["cc", "-o", self.path("fake"), os.path.join(HERE, "fake_process.c")], check=True)
        gone = subprocess.Popen(["true"])
        gone.wait()
        self.ended = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "ended-session", "CLAUDE_PID": str(gone.pid)}
        self.running = dict(self.ended, CLAUDE_CODE_SESSION_ID="other-session", CLAUDE_PID=str(os.getppid()))

    def stop_all(self):
        subprocess.run(["pkill", "-KILL", "-f", self.root], stdout=subprocess.DEVNULL)

    def program(self, name):
        path = self.path(name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if not os.path.exists(path):  # macOS stops a program whose file is replaced
            shutil.copy(self.path("fake"), path)
        return path

    def start(self, command, env, cwd=None):
        """Start a program whose parent exits at once, and return its pid."""
        clean_env = {"PATH": os.environ["PATH"], "HOME": self.env["HOME"]}
        out = subprocess.run("%s >/dev/null 2>&1 & echo $!" % command, shell=True, stdout=subprocess.PIPE,
                             env=dict(clean_env, **env), cwd=cwd or self.root).stdout
        time.sleep(0.4)
        return int(out)

    def browser(self, env, suffix="a1B2c3", flag="--remote-debugging-pipe"):
        profile = self.path("tmp", "playwright_chromiumdev_profile-" + suffix)
        os.makedirs(profile, exist_ok=True)
        program = self.program("browsers/chrome-headless-shell")
        return self.start("%s --headless %s --user-data-dir=%s about:blank" % (program, flag, profile), env)

    def exists(self, pid):
        out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], stdout=subprocess.PIPE).stdout.decode().strip()
        return bool(out) and not out.startswith("Z")

    def test_browser_from_ended_session_is_stopped_with_children_and_profile(self):
        renderer = self.program("browsers/renderer")
        pid = self.browser(dict(self.ended, FAKE_CHILD="exec %s --type=renderer" % renderer))
        entry = self.only_item("processes")
        self.assertEqual((entry["level"], entry["owner"], entry["count"]), ("safe", "ended", 2))
        children = [p for p, _ in entry["tree"]]
        code, out = self.clean("--safe", "--only", "processes")
        self.assertEqual(code, 0, out)
        self.assertFalse(any(self.exists(p) for p in children + [pid]))
        self.assertFalse(os.path.exists(self.path("tmp", "playwright_chromiumdev_profile-a1B2c3")))

    def test_browser_of_running_session_is_refused(self):
        pid = self.browser(self.running)
        entry = self.only_item("processes")
        self.assertEqual(entry["level"], "keep")
        code, out = self.clean(entry["id"])
        self.assertEqual(code, 1)
        self.assertIn("refused", out)
        self.assertTrue(self.exists(pid))

    def test_browser_without_marker_is_not_in_the_safe_set(self):
        pid = self.browser({})
        self.assertEqual(self.only_item("processes")["level"], "review")
        self.clean("--safe", "--only", "processes")
        self.assertTrue(self.exists(pid))

    def test_application_opened_by_an_agent_is_ignored(self):
        """An editor started by an agent inherits the marker and may have a headless helper."""
        app, helper = self.program("Editor.app/Contents/MacOS/Editor"), self.program("tools/dev-server")
        pid = self.start(app, dict(self.ended, FAKE_CHILD="exec %s --headless" % helper))
        self.assertTrue(self.exists(pid))
        self.assertEqual(self.scan("processes"), [])

    def test_everyday_browser_opened_by_an_agent_is_ignored(self):
        pid = self.start(self.program("browsers/google-chrome") + " https://example.com", self.ended)
        self.assertTrue(self.exists(pid))
        self.assertEqual(self.scan("processes"), [])

    def test_browser_with_a_debugging_port_may_still_be_used_by_this_session(self):
        mine = dict(self.ended, CLAUDE_CODE_SESSION_ID="this-session")
        self.browser(mine, "a1B2c3")
        self.browser(mine, "d4E5f6", flag="--remote-debugging-port=9222")
        levels = {i["level"]: i["tree"][0][0] for i in self.scan("processes")}
        self.assertEqual(set(levels), {"safe", "review"})
        command = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(levels["review"])], stdout=subprocess.PIPE).stdout
        self.assertIn(b"9222", command)

    def test_crash_reporters_are_not_listed(self):
        pid = self.start(self.program("browsers/chrome_crashpad_handler") + " --monitor-self", self.ended)
        self.assertTrue(self.exists(pid))
        self.assertEqual(self.scan("processes"), [])

    def test_browser_daemon_of_ended_session_is_safe(self):
        browser = self.program("browsers/chrome-headless-shell")
        self.start(self.program("tools/agent-browser"), dict(self.ended, FAKE_CHILD="exec %s --headless" % browser))
        entry = self.only_item("processes")
        self.assertEqual((entry["level"], entry["count"]), ("safe", 2))

    def test_server_from_this_session_needs_a_decision(self):
        pid = self.start(self.program("tools/dev-server"), dict(self.ended, CLAUDE_CODE_SESSION_ID="this-session"))
        entry = self.only_item("processes")
        self.assertEqual((entry["level"], entry["owner"]), ("review", "this"))
        self.assertEqual(self.clean(entry["id"])[0], 0)
        self.assertFalse(self.exists(pid))

    def test_process_that_ignores_the_request_is_forced(self):
        pid = self.browser(dict(self.ended, FAKE_IGNORE_TERM="1"))
        self.assertIn("stopped by force", self.clean("--safe", "--only", "processes")[1])
        self.assertFalse(self.exists(pid))

    def test_secrets_are_not_printed(self):
        self.start(self.program("tools/dev-server") + " --token=hunter2 --url https://me:hunter2@example.com",
                   dict(self.ended, MY_API_KEY="hunter2"))
        self.assertEqual(len(self.scan("processes")), 1)
        self.assertNotIn("hunter2", self.raw)

    def test_session_end_hook_stops_only_browsers_of_that_session(self):
        owner = subprocess.Popen(["sleep", "60"])
        self.addCleanup(owner.kill)
        mine = dict(self.ended, CLAUDE_CODE_SESSION_ID="closing", CLAUDE_PID=str(owner.pid))
        browser = self.browser(mine, flag="--remote-debugging-port=9222")
        resumed = self.browser(dict(mine, CLAUDE_PID=str(os.getppid())), "g7H8i9")
        server = self.start(self.program("tools/dev-server"), mine)
        other = self.browser(self.ended, "d4E5f6")
        self.assertTrue(all(map(self.exists, (browser, server, other, resumed))))
        code, _ = self.run_script("hook", "session-end", env=mine,
                                  input=json.dumps({"session_id": "closing", "reason": "other", "cwd": self.repo}))
        self.assertEqual(code, 0)
        time.sleep(1)
        self.assertTrue(self.exists(browser), "must wait for the session to exit")
        owner.kill()
        owner.wait()
        end = time.time() + 15
        while time.time() < end and not subprocess.run(["pgrep", "-f", "after-exit closing"],
                                                       stdout=subprocess.DEVNULL).returncode:
            time.sleep(0.2)
        self.assertFalse(self.exists(browser))
        self.assertTrue(self.exists(server))
        self.assertTrue(self.exists(other))
        self.assertTrue(self.exists(resumed), "the same session, resumed in another process")


class Worktrees(Case):
    def level(self, path):
        entry = self.only_item("worktrees", '"path": "%s"' % path)
        self.entry = entry
        return entry["level"]

    def test_clean_worktree_can_be_removed_and_keeps_its_branch(self):
        path = self.worktree("done")
        self.write("trees/done/file.txt")
        self.commit(path)
        self.assertEqual(self.level(path), "review")
        self.clean("--safe")
        self.assertTrue(os.path.isdir(path))
        self.assertEqual(self.clean(self.entry["id"])[0], 0)
        self.assertFalse(os.path.exists(path))
        self.assertIn("done", self.git(self.repo, "branch"))

    def test_uncommitted_changes_are_kept(self):
        path = self.worktree("dirty")
        self.write("trees/dirty/new.txt")
        self.assertEqual(self.level(path), "keep")
        self.assertEqual(self.clean(self.entry["id"])[0], 1)
        self.assertTrue(os.path.exists(os.path.join(path, "new.txt")))

    def test_ignored_env_file_is_kept_unless_it_matches_the_main_checkout(self):
        path = self.worktree("env")
        self.write("trees/env/.env.local", "KEY=1")
        self.assertEqual(self.level(path), "keep")
        self.assertIn(".env.local", " ".join(self.entry["reasons"]))
        self.write("project/.env.local", "KEY=1")
        self.assertEqual(self.level(path), "review")

    def test_other_ignored_files_are_named(self):
        path = self.worktree("logs")
        self.write("trees/logs/logs/run.txt")
        self.assertEqual(self.level(path), "review")
        self.assertIn("logs", self.entry["ignored"])

    def test_commits_on_no_branch_are_kept(self):
        path = self.worktree("detached", "--detach")
        self.assertEqual(self.level(path), "review")
        self.write("trees/detached/file.txt")
        self.commit(path)
        self.assertEqual(self.level(path), "keep")

    def test_missing_folder_is_safe(self):
        path = self.worktree("gone")
        shutil.rmtree(path)
        self.assertEqual(self.level(path), "safe")
        self.assertEqual(self.clean("--safe")[0], 0)
        self.assertNotIn(path, self.git(self.repo, "worktree", "list"))

    def test_locked_worktree_is_kept(self):
        path = self.worktree("locked")
        self.git(self.repo, "worktree", "lock", "--reason", "in use elsewhere", path)
        self.assertEqual(self.level(path), "keep")

    def test_worktree_with_a_running_process_is_kept(self):
        path = self.worktree("busy")
        process = subprocess.Popen(["sleep", "30"], cwd=path)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        self.assertEqual(self.level(path), "keep")

    def test_scan_does_not_write_to_the_repository(self):
        path = self.worktree("quiet")
        os.utime(os.path.join(path, "readme.md"))
        index = self.path("project/.git/worktrees/quiet/index")
        before = os.stat(index).st_mtime_ns, sorted(os.listdir(self.path("project/.git")))
        self.scan("worktrees,builds")
        self.assertEqual(before, (os.stat(index).st_mtime_ns, sorted(os.listdir(self.path("project/.git")))))


class TempAndBuilds(Case):
    def test_old_browser_profile_is_safe_and_new_one_is_not(self):
        self.write("tmp/puppeteer_dev_chrome_profile-aaaaaa/file")
        self.write("tmp/puppeteer_dev_chrome_profile-bbbbbb/file")
        self.age("tmp/puppeteer_dev_chrome_profile-aaaaaa")
        self.assertEqual(sorted(i["level"] for i in self.scan("temp")), ["review", "safe"])
        self.clean("--safe")
        self.assertEqual(os.listdir(self.path("tmp")), ["puppeteer_dev_chrome_profile-bbbbbb"])

    def test_folders_from_project_tests_are_traced_to_their_source(self):
        self.write("project/test/a.test.js", "\n\nconst d = fs.mkdtempSync(path.join(os.tmpdir(), 'shop-cart-'))\n")
        self.commit(self.repo)
        for suffix in ("a1B2c3", "Zz9yX8", "q0W1e2"):
            self.write("tmp/shop-cart-%s/file" % suffix)
            self.age("tmp/shop-cart-%s" % suffix)
        entry = self.only_item("temp")
        self.assertEqual(entry["level"], "safe")
        self.assertEqual(entry["sources"], [{"prefix": "shop-cart-", "source": "test/a.test.js:3", "count": 3}])

    def test_unknown_folders_are_not_in_the_safe_set(self):
        for suffix in ("a1B2c3", "Zz9yX8", "q0W1e2"):
            self.write("tmp/someone-elses-%s/file" % suffix)
            self.age("tmp/someone-elses-%s" % suffix)
        self.assertNotIn("safe", [i["level"] for i in self.scan("temp")])
        self.clean("--safe")
        self.assertEqual(len(os.listdir(self.path("tmp"))), 3)

    def test_folder_in_use_is_not_listed(self):
        name = "tmp/playwright-artifacts-a1B2c3"
        self.write(name + "/file")
        self.age(name)
        with open(self.path(name, "file")) as handle:
            process = subprocess.Popen(["sleep", "30"], stdin=handle)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        self.assertEqual(self.scan("temp"), [])

    def test_symlinks_are_not_followed(self):
        self.write("precious/file")
        os.symlink(self.path("precious"), self.path("tmp/playwright-artifacts-a1B2c3"))
        self.write("tmp/playwright-artifacts-d4E5f6/file")
        os.symlink(self.path("precious"), self.path("tmp/playwright-artifacts-d4E5f6/link"))
        self.age("tmp/playwright-artifacts-d4E5f6")
        os.utime(self.path("precious"))
        self.clean("--safe")
        self.assertTrue(os.path.exists(self.path("precious/file")))

    def test_read_only_folders_are_removed(self):
        self.write("tmp/go-build12345/inner/file")
        self.age("tmp/go-build12345")
        os.chmod(self.path("tmp/go-build12345/inner"), 0o500)
        self.assertEqual(self.clean("--safe")[0], 0)
        self.assertEqual(os.listdir(self.path("tmp")), [])

    def test_only_ignored_build_folders_are_listed_and_never_as_safe(self):
        self.write("project/node_modules/a/index.js")
        self.write("project/packages/web/dist/committed.js")
        self.commit(self.repo)
        self.write("project/dist/out.js")
        items = self.scan("builds")
        self.assertEqual({i["level"] for i in items}, {"review"})
        paths = sorted(p for i in items for p in i["paths"])
        self.assertEqual(paths, [self.path("project/dist"), self.path("project/node_modules")])

    def test_changed_item_is_not_removed(self):
        self.write("tmp/playwright-artifacts-a1B2c3/file")
        self.age("tmp/playwright-artifacts-a1B2c3")
        entry = self.only_item("temp")
        self.write("tmp/playwright-artifacts-a1B2c3/file2")
        self.age("tmp/playwright-artifacts-a1B2c3", 60)
        self.write("tmp/playwright-artifacts-d4E5f6/file")
        code, out = self.clean(entry["id"])
        self.assertEqual(code, 1)
        self.assertIn("scan again", out)
        self.assertEqual(len(os.listdir(self.path("tmp"))), 2)

    def test_clean_without_yes_removes_nothing(self):
        self.write("tmp/playwright-artifacts-a1B2c3/file")
        self.age("tmp/playwright-artifacts-a1B2c3")
        code, out = self.run_script("clean", "--safe")
        self.assertEqual(code, 0)
        self.assertIn("Would remove 1 item", out)
        self.assertEqual(len(os.listdir(self.path("tmp"))), 1)


class DockerAndHooks(Case):
    def docker(self):
        rows = [
            {"ID": "aaa", "Names": "tc", "Image": "postgres", "State": "exited", "Status": "Exited (0) 2 days ago",
             "Labels": "org.testcontainers=true"},
            {"ID": "bbb", "Names": "old", "Image": "app", "State": "exited", "Status": "Exited (1) 2 days ago", "Labels": ""},
            {"ID": "s1", "Names": "shop-db-1", "Image": "db", "State": "exited", "Status": "Exited (0) 2 days ago",
             "Labels": "com.docker.compose.project=shop,com.docker.compose.project.working_dir=" + self.repo},
            {"ID": "s2", "Names": "shop-web-1", "Image": "web", "State": "exited", "Status": "Exited (0) 2 days ago",
             "Labels": "com.docker.compose.project=shop,com.docker.compose.project.working_dir=" + self.repo},
            {"ID": "u1", "Names": "up-web-1", "Image": "web", "State": "running", "Status": "Up 2 days",
             "Labels": "com.docker.compose.project=up,com.docker.compose.project.working_dir=" + self.repo},
            {"ID": "u2", "Names": "up-setup-1", "Image": "web", "State": "exited", "Status": "Exited (0) 2 days ago",
             "Labels": "com.docker.compose.project=up,com.docker.compose.project.working_dir=" + self.repo},
            {"ID": "ccc", "Names": "live", "Image": "app", "State": "running", "Status": "Up 2 days", "Labels": ""},
        ]
        self.write("bin/docker", """#!/bin/sh
echo "$@" >> %s
case "$1 $2" in
  "ps -a") case "$*" in *"{{json .}}"*) exit 1 ;; esac; cat <<'END'
%s
END
  ;;
  "images --filter") echo sha256:one; echo sha256:needed ;;
  "inspect --format") echo sha256:needed ;;
  "volume ls") echo data ;;
esac
""" % (self.path("docker.log"), "\n".join(map(json.dumps, rows))))
        os.chmod(self.path("bin/docker"), 0o755)
        self.env["SESSION_CLEANUP_SKIP"] = "simulators"

    def test_docker_levels(self):
        self.docker()
        items = self.scan("docker")
        levels = {i["title"]: i["level"] for i in items}
        self.assertEqual(levels, {"container tc (postgres)": "safe", "container old (app)": "review",
                                  "2 containers of Compose project shop": "review", "1 untagged image": "review", "1 volume not attached to a container": "keep"})
        self.clean("--safe", "--only", "docker")
        with open(self.path("docker.log")) as handle:
            changes = [line for line in handle.read().splitlines() if line.split()[0] in ("rm", "rmi", "stop", "volume")
                       and " ls " not in line]
        self.assertEqual(changes, ["rm aaa"])
        self.assertEqual([i["images"] for i in items if "images" in i], [["sha256:one"]])

    def test_low_disk_warning_appears_once_per_session(self):
        low = {"SESSION_CLEANUP_MIN_FREE_GB": "10000000"}
        event = json.dumps({"session_id": "s1", "cwd": self.repo})
        first = json.loads(self.run_script("hook", "stop", env=low, input=event)[1])
        self.assertIn("Low disk space", first["systemMessage"])
        self.assertEqual(self.run_script("hook", "stop", env=low, input=event)[1], "")
        start = json.loads(self.run_script("hook", "session-start", env=low, input=event)[1])
        self.assertEqual(start["hookSpecificOutput"]["hookEventName"], "SessionStart")

    def test_hooks_are_silent_when_disk_is_fine_or_input_is_bad(self):
        fine = {"SESSION_CLEANUP_MIN_FREE_GB": "0"}
        for event in ("session-start", "stop", "session-end"):
            self.assertEqual(self.run_script("hook", event, env=fine, input="not json"), (0, ""))


class Secrets(unittest.TestCase):
    def test_common_forms_are_hidden(self):
        spec = importlib.util.spec_from_file_location("cleanup", SCRIPT)
        cleanup = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cleanup)
        for command in ("s --token=hunter2 --port 80", "s --token hunter2 --port 80", "API_KEY=hunter2 s --port 80",
                        "s --db-password='hunter2 x' --port 80", "s https://me:hunter2@example.com --port 80",
                        "curl -H 'Authorization: Bearer hunter2' --port 80", "s --client-secret \"hunter2\" --port 80",
                        "s --header x-api-key:hunter2 --port 80", "s --header 'X-Auth-Token: hunter2' --port 80"):
            hidden = cleanup.hide_secrets(command)
            self.assertNotIn("hunter2", hidden, command)
            self.assertIn("--port 80", hidden, command)
        self.assertEqual(cleanup.hide_secrets("next dev --port 4327"), "next dev --port 4327")


if __name__ == "__main__":
    unittest.main()
