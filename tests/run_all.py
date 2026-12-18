#!/usr/bin/env python3
"""Run every test file in this folder with the standard library alone.

    python3 tests/run_all.py

Each test module also runs standalone (`python3 tests/test_traps.py`) and works
under pytest.
"""

import importlib
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))


def main():
    modules = sorted(name[:-3] for name in os.listdir(HERE)
                     if name.startswith("test_") and name.endswith(".py"))
    failures = []
    total = 0
    for name in modules:
        module = importlib.import_module(name)
        tests = [(key, getattr(module, key)) for key in sorted(dir(module))
                 if key.startswith("test_") and callable(getattr(module, key))]
        for key, fn in tests:
            total += 1
            try:
                fn()
            except Exception:
                failures.append((name, key, traceback.format_exc()))
            else:
                print("ok   %s.%s" % (name, key))
    for module_name, key, trace in failures:
        print("\nFAIL %s.%s\n%s" % (module_name, key, trace))
    print("\n%d tests, %d failed" % (total, len(failures)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
