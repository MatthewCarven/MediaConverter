"""Run every test, split over a few processes, since most of the time goes on starting ffmpeg.

    python tests/run.py            all of them
    python tests/run.py nvidia     only those with "nvidia" in the name
"""

import os
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SHARDS = 6


def names(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from names(item)
        else:
            yield item.id()


def main():
    sys.path.insert(0, HERE)
    found = sorted(names(unittest.defaultTestLoader.discover(HERE)))
    wanted = [n for n in found if not sys.argv[1:] or any(w in n for w in sys.argv[1:])]
    if not wanted:
        sys.exit("No test matches.")
    began = time.time()
    running = []
    for shard in (wanted[i::SHARDS] for i in range(SHARDS)):
        if shard:
            log = tempfile.TemporaryFile()
            env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
            running.append((len(shard), log, subprocess.Popen(
                [sys.executable, "-m", "unittest", *shard], cwd=HERE, env=env, stdout=log, stderr=log)))
    failed = 0
    for count, log, process in running:
        if process.wait():
            failed += 1
            log.seek(0)
            sys.stdout.buffer.write(log.read() + b"\n")
    sys.stdout.flush()
    print(f"{len(wanted)} tests in {time.time() - began:.0f} s: " + ("FAILED" if failed else "all passed"))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
