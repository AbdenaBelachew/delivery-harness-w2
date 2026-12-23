#!/usr/bin/env python3
"""Zip a checked scenario for the Author page's "Import & check". Needs Python 3.9+ and PyYAML.

    python3 scripts/pack.py [FOLDER] [--out NAME.zip] [--force]

Runs scripts/check.py first and refuses to pack while it reports errors (--force packs anyway, for
when you want the engine's own verdict). The zip holds scenario.yaml, sealed.yaml, rubric.yaml and,
if present, world.yaml, and nothing else. It is named after the scenario id.

The zip contains the SEALED half. Upload it only to the Author page; never attach it to a chat
log, an issue or a PR.
"""

from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import check  # noqa: E402 - this skill's own checker, next to this file

FILES = ("scenario.yaml", "sealed.yaml", "rubric.yaml", "world.yaml")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("folder", nargs="?", default=".")
    parser.add_argument("--out", default=None)
    parser.add_argument("--force", action="store_true", help="pack even if check.py reports errors")
    args = parser.parse_args(argv)
    folder = Path(args.folder)

    status = check.main([str(folder)])
    if status == 2 or (status == 1 and not args.force):
        print("\nNot packed: fix the errors above (or pass --force to get the engine's verdict anyway).")
        return status

    text = (folder / "scenario.yaml").read_text(encoding="utf-8")
    found = re.search(r"^id:\s*([a-z0-9][a-z0-9._-]*)\s*$", text, re.MULTILINE)
    out = Path(args.out) if args.out else folder / f"{found.group(1) if found else 'scenario'}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in FILES:
            path = folder / name
            if path.is_file():
                zf.write(path, arcname=name)
    print(f"\nPacked {out}. Upload it on the Author page (Import & check).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
