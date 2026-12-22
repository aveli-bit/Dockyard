import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

root = Path(__file__).resolve().parent
print(f"Python {platform.python_version()}, pytest {pytest.__version__}, {platform.system()} {platform.release()}", flush=True)
cases = [
    ("baseline", ["-k", "test_v1_http_each_payload_field"], 1),
    ("v1", ["-k", "not test_v2"], 0),
    ("v2", [], 0),
    ("refactor", [], 0),
]
for stage, selection, expected_exit in cases:
    with tempfile.TemporaryDirectory() as directory:
        shutil.copyfile(root / "checkpoints" / stage / "app.py", Path(directory) / "app.py")
        shutil.copyfile(root / "test_app.py", Path(directory) / "test_app.py")
        args = ["-m", "pytest", "-q", "--tb=short", *selection]
        print(f"\n[{stage}] python {' '.join(args)}", flush=True)
        actual_exit = subprocess.run([sys.executable, *args], cwd=directory).returncode
        print(f"exit={actual_exit}, expected={expected_exit}", flush=True)
        if actual_exit != expected_exit:
            sys.exit(1)
