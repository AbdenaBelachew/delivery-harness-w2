# WEEK 3 BASELINE (before any Week 3 change)
Date: 2026-12-21. Commit: 52325d3 (clean tree apart from the untracked master prompt).
Command: `PYTHONPATH=src .venv/Scripts/python.exe -m pytest tests -q -p no:cacheprovider --basetemp=<scratch dir>`
Result: **673 passed, 7 skipped, 0 failed, 1 warning in 529.83s.**
Skips: POSIX-only tests in tests/test_execution_boundary.py (Windows host).
Warning: starlette TestClient + httpx deprecation.
Note: `docs/week2/IMPLEMENTATION_STATUS.md` still says 605 passed; the code now has 673 (older figure is stale).
Every Week 3 change must keep this suite green.
