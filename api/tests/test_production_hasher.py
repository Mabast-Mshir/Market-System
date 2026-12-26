"""The suite signs in with a cheap hasher (conftest); the application must not."""

import subprocess
import sys

from argon2 import extract_parameters
from argon2.low_level import Type


def test_the_application_hashes_with_strong_parameters() -> None:
    # A fresh interpreter: conftest's cheap hasher is not in it.
    code = "from supermarket.auth import passwords as p; print(p.hash_password('x' * 12))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    p = extract_parameters(out.stdout.strip())
    assert p.type is Type.ID
    assert p.time_cost >= 3
    assert p.memory_cost >= 65536  # KiB
    assert p.parallelism >= 4
