"""Run the whole suite, one process per file, several at a time, and print a summary.

    python tests/run_all.py            unit tests + mock-mode app checks
    python tests/run_all.py --unit     unit tests only (almost nothing appears on screen)
    python tests/run_all.py --live     also types and clicks for real, in a window of its own (hands off)
"""
import concurrent.futures as cf
import glob
import os
import re
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
# These open real windows and watch the real screen/focus, so they run one after another, after the rest.
ON_SCREEN = {"test_guide", "test_overlay_bind", "test_perf_ui", "test_perf_pc"}
APP_CHECKS = ["guide_timing_check.py"]      # whole app in mock mode
TIMEOUT = 150


def run(path: str) -> dict:
    name = os.path.splitext(os.path.basename(path))[0]
    with tempfile.TemporaryDirectory(prefix="cb_test_", ignore_cleanup_errors=True) as appdata:
        env = {**os.environ, "APPDATA": appdata, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": ROOT}
        t0 = time.monotonic()
        try:
            p = subprocess.run([sys.executable, path], cwd=ROOT, env=env, capture_output=True, timeout=TIMEOUT)
            out, rc = (p.stdout + p.stderr).decode("utf-8", "replace"), p.returncode
        except subprocess.TimeoutExpired as e:
            out, rc = ((e.stdout or b"") + (e.stderr or b"")).decode("utf-8", "replace") + "\nTIMED OUT", -1
    m = re.search(r"^Ran (\d+) tests?", out, re.M)
    n = int(m.group(1)) if m else len(re.findall(r"^(?:PASS|FAIL)\b", out, re.M))
    sk = re.search(r"skipped=(\d+)", out)
    ok = rc == 0 and n > 0 and not re.search(r"^FAIL\b", out, re.M)
    return {"name": name, "ok": ok, "n": n, "skipped": int(sk.group(1)) if sk else 0,
            "secs": time.monotonic() - t0, "out": out}


def main() -> int:
    files = sorted(glob.glob(os.path.join(HERE, "test_*.py")))
    stem = lambda f: os.path.splitext(os.path.basename(f))[0]  # noqa: E731
    par = [f for f in files if stem(f) not in ON_SCREEN]
    ser = [f for f in files if stem(f) in ON_SCREEN]
    if "--unit" not in sys.argv:
        ser += [os.path.join(HERE, c) for c in APP_CHECKS]
    if "--live" in sys.argv:
        ser.append(os.path.join(HERE, "live_window_check.py"))
    t0 = time.monotonic()
    with cf.ThreadPoolExecutor(max_workers=min(4, max(1, (os.cpu_count() or 2) // 2))) as ex:
        res = list(ex.map(run, par))
    res += [run(f) for f in ser]
    for r in res:
        extra = f", {r['skipped']} skipped" if r["skipped"] else ""
        print(f"{'PASS' if r['ok'] else 'FAIL'}  {r['name']:<24} {r['n']:>4} tests{extra}  {r['secs']:.1f}s")
        if not r["ok"]:
            print("\n".join("      " + ln for ln in r["out"].splitlines()[-40:]))
    bad = [r["name"] for r in res if not r["ok"]]
    print(f"\n{sum(r['n'] for r in res)} tests in {len(res)} files, {time.monotonic() - t0:.0f}s: "
          + (f"FAILED: {', '.join(bad)}" if bad else "all passed"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
