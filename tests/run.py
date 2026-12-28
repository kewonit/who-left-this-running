"""Run every test in its own process, eight at a time."""

import concurrent.futures
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


def names(suite):
    for entry in suite:
        yield from names(entry) if isinstance(entry, unittest.TestSuite) else [entry.id()]


def run(name):
    return name, subprocess.run([sys.executable, "-B", "-m", "unittest", name], cwd=HERE,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


tests = list(names(unittest.defaultTestLoader.discover(HERE)))
with concurrent.futures.ThreadPoolExecutor(8) as pool:
    results = list(pool.map(run, tests))
failed = [(name, done) for name, done in results if done.returncode]
for name, done in failed:
    print("%s\n%s" % (name, done.stdout.decode("utf-8", "replace")))
print("%d tests, %d failed" % (len(results), len(failed)))
sys.exit(bool(failed))
