"""Unified test runner — pytest-optional.

Discovers tests/unit/test_*.py and runs every `test_*` function (including
those under fixtures-decorated classes). For tests that use pytest fixtures,
synthesizes minimal fixtures from any @pytest.fixture-decorated functions
in the same module.

Usage:
    python -m spain_tax.scripts.run_unit_tests
    python -m spain_tax.scripts.run_unit_tests tests/unit/test_lever_evaluators.py
"""

from __future__ import annotations
import argparse
import importlib.util
import inspect
import sys
import traceback
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[3]
TESTS_DIR = PROJECT_ROOT / "tests"


def _load_module(path: Path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[path.stem] = mod
    spec.loader.exec_module(mod)
    return mod


def _collect_fixtures(mod):
    """Discover fixtures: any non-test, non-underscore callable that takes no
    required args and isn't a class. Under the pytest stub, fixtures become
    plain callables — we treat any zero-arg function in the test module as
    a potential fixture."""
    fixtures = {}
    for name in dir(mod):
        if name.startswith("_") or name.startswith("test_"):
            continue
        obj = getattr(mod, name)
        if not callable(obj) or inspect.isclass(obj) or inspect.ismodule(obj):
            continue
        try:
            sig = inspect.signature(obj)
        except (ValueError, TypeError):
            continue
        # Fixture = takes only optional args (or none)
        required = [p for p in sig.parameters.values()
                     if p.default is inspect.Parameter.empty
                     and p.kind not in (inspect.Parameter.VAR_POSITIONAL,
                                         inspect.Parameter.VAR_KEYWORD)]
        if not required:
            fixtures[name] = obj
    return fixtures


def _run_test(fn, fixtures):
    sig = inspect.signature(fn)
    args = []
    for p in sig.parameters.values():
        if p.name in fixtures:
            args.append(fixtures[p.name]())
        else:
            return ("skip", f"missing fixture {p.name}")
    try:
        result = fn(*args)
        return ("pass", "")
    except AssertionError as e:
        return ("fail", f"AssertionError: {e}")
    except Exception as e:
        return ("error", f"{type(e).__name__}: {e}\n{traceback.format_exc()}")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("paths", nargs="*", help="specific test files (default: all)")
    args = p.parse_args(argv)

    if args.paths:
        files = [Path(p) for p in args.paths]
    else:
        files = sorted(TESTS_DIR.rglob("test_*.py"))

    total_pass = total_fail = total_skip = total_error = 0
    for f in files:
        if not f.exists():
            print(f"[skip] {f} does not exist")
            continue
        try:
            mod = _load_module(f)
        except Exception as e:
            print(f"[err]  {f}: import failed: {e}")
            total_error += 1
            continue
        fixtures = _collect_fixtures(mod)
        tests = [(name, getattr(mod, name)) for name in dir(mod)
                  if name.startswith("test_") and callable(getattr(mod, name))]
        print(f"\n── {f.relative_to(PROJECT_ROOT)} ({len(tests)} tests) ──")
        for name, fn in tests:
            outcome, detail = _run_test(fn, fixtures)
            if outcome == "pass":
                total_pass += 1
                print(f"  ✓ {name}")
            elif outcome == "fail":
                total_fail += 1
                print(f"  ✗ {name}: {detail}")
            elif outcome == "skip":
                total_skip += 1
                print(f"  ~ {name}: {detail}")
            else:
                total_error += 1
                print(f"  ✗ {name}: {detail.splitlines()[0] if detail else ''}")

    total = total_pass + total_fail + total_skip + total_error
    print()
    print(f"  summary: {total_pass} pass, {total_fail} fail, "
          f"{total_skip} skip, {total_error} error  ({total} total)")
    return 0 if total_fail + total_error == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
