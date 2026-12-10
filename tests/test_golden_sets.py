import subprocess
import sys


def test_golden_sets_are_consistent():
    for script in ("eval/check_judge_set.py", "eval/check_other_sets.py"):
        r = subprocess.run([sys.executable, script], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
