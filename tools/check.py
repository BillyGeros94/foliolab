"""Every check a code change must pass, in one command (no data is changed).

  1. pyflakes          no undefined names, unused imports or variables
  2. pytest            all tests
  3. regression        the data on disk equals the saved reference (tools/regression.py compare)
  4. sample build      (--sample) 60 fixed companies rebuilt with the current code equal the stored
                       figures; about 5 min. Needed after a change to the build code.

Run from the repo root:  python tools/check.py [--sample]
Prints PASS or FAIL per check; exit code 1 if any fails.
"""

import argparse
import os
import subprocess
import sys
import time


def run(name: str, args: list[str]) -> bool:
    t = time.time()
    env = {**os.environ, "PYTHONPATH": ".", "PYTHONIOENCODING": "utf-8"}
    r = subprocess.run([sys.executable, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env)
    ok = r.returncode == 0
    tail = [s for s in (r.stdout + r.stderr).splitlines() if s.strip() and " INFO " not in s][-15:]
    print(f"{'PASS' if ok else 'FAIL'}  {name} ({time.time() - t:.0f} s)")
    if not ok or name == "pytest":
        print("      " + "\n      ".join(tail[-1:] if ok else tail))
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description="Every check a code change must pass")
    ap.add_argument("--sample", action="store_true", help="also rebuild 60 fixed companies (about 5 min)")
    a = ap.parse_args()
    checks = [("pyflakes", ["-m", "pyflakes", "pipeline", "tools", "tests"]),
              ("pytest", ["-m", "pytest", "-q", "-p", "no:cacheprovider"]),
              ("regression", ["tools/regression.py", "compare"])]
    if a.sample:
        checks.append(("sample build", ["tools/sample_build.py"]))
    results = [run(n, c) for n, c in checks]
    print("ALL PASS" if all(results) else "SOME CHECKS FAILED")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
