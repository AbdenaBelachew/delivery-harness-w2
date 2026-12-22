"""Verify the memory snapshot manifests: python scripts/verify_manifest.py [memory_dir]
Compares the SHA-256 and byte size of every snapshot file with its MANIFEST.json, on the file's raw bytes (no newline normalisation, so integrity is
not weakened). A mismatch caused only by CRLF line endings is reported as such: .gitattributes marks these files `-text` so a checkout keeps LF."""
import hashlib
import json
import sys
from pathlib import Path


def verify(root: Path) -> list[str]:
    problems = []
    manifests = sorted(root.glob("week_*/MANIFEST.json"))
    if not manifests:
        problems.append(f"no manifests under {root}")
    for mf in manifests:
        meta = json.loads(mf.read_text(encoding="utf-8"))
        for name, m in meta["files"].items():
            f = mf.parent / name
            if not f.exists():
                problems.append(f"{f}: missing"); continue
            raw = f.read_bytes()
            if hashlib.sha256(raw).hexdigest() != m["sha256"] or len(raw) != m["bytes"]:
                hint = " (file has CRLF line endings: re-checkout with .gitattributes in place)" if b"\r\n" in raw and hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest() == m["sha256"] else ""
                problems.append(f"{f}: SHA-256/size does not match the manifest{hint}")
    return problems


if __name__ == "__main__":
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "memory"
    bad = verify(root)
    print("OK: all manifest hashes match the raw bytes" if not bad else "\n".join(bad))
    sys.exit(1 if bad else 0)
