"""Read-only scan of EVERY reachable revision for secret-bearing paths and credential patterns.
Prints only: path, short blob id, pattern NAME, number of matches. Never prints a matched value.
Usage:  py -I docs\\history-rewrite\\scan_history.py [<repo-dir>]      exit code 1 if any hit outside the allow-list."""
import re
import subprocess
import sys

REPO = sys.argv[1] if len(sys.argv) > 1 else "."
PATH_BAD = re.compile(r"(^|/)[^/]*\.sqlite3(-wal|-shm)?$|(^|/)[^/]*\.(db|pem|key)$|(^|/)\.env$")
PATTERNS = {
    "relay-key(swrelay.v1.)": rb"swrelay\.v1\.[A-Za-z0-9_\-]{8,}",
    "webhook-secret(whsec_)": rb"whsec_[A-Za-z0-9+/=]{8,}",
    "factory_token-value": rb"factory_token\W{1,6}[A-Za-z0-9_\-\.]{16,}",
    "app_token-value": rb"app_token\W{1,6}[A-Za-z0-9_\-\.]{16,}",
    "inbound_secret-value": rb"inbound_secret\W{1,6}[A-Za-z0-9_\-\.]{12,}",
    "model-api-key(sk-)": rb"sk-[A-Za-z0-9]{20,}",
    "bearer-token": rb"(?i)bearer\s+[A-Za-z0-9_\-\.]{24,}",
}
# files known to contain only FAKE fixture strings (redaction / token-separation tests; the public Standard Webhooks test vector)
ALLOW = {"tests/test_webhook_security.py", "tests/test_gateway_budget.py", "tests/test_world_contract.py", "docs/week2/SIMHOURS_INTEGRATION.md", "docs/week2/SECURITY.md",
         "docs/SIMHOURS_INTEGRATION.md", "docs/SECURITY.md"}      # old locations (before the docs/week2 move) stay allow-listed: the scan reads every revision
# Exact field-name wording. PLAN.md is not allow-listed; any other inbound_secret value still counts.
DOC_FIELD_NAME_PAIRS = {
    b"inbound_secret`,`webhook_secret",
    b"inbound_secret`, `webhook_secret",
}


def git(*a):
    return subprocess.run(["git", "-C", REPO, *a], capture_output=True).stdout


def pattern_hits(blob):
    hits = []
    for name, pattern in PATTERNS.items():
        found = [match.group(0) for match in re.finditer(pattern, blob)]
        if name == "inbound_secret-value":
            found = [match for match in found if match not in DOC_FIELD_NAME_PAIRS]
        if found:
            hits.append(f"{name} x{len(found)}")
    return hits


def main():
    seen, bad = set(), 0
    for rev in git("rev-list", "--all").decode().split():
        for line in git("ls-tree", "-r", rev).decode().splitlines():
            meta, path = line.split("\t", 1)
            sha = meta.split()[2]
            if (path, sha) in seen:
                continue
            seen.add((path, sha))
            hits = []
            if PATH_BAD.search(path):
                hits.append("secret-bearing PATH")
            if not path.endswith((".png", ".pyc")):
                hits += pattern_hits(git("cat-file", "-p", sha))
            if hits:
                ok = path in ALLOW
                bad += 0 if ok else 1
                print(("ALLOWED(fake) " if ok else "HIT          ") + f"{path} blob={sha[:8]} rev={rev[:7]}: " + "; ".join(hits))
    print(f"scanned {len(seen)} distinct blobs; unexpected hits: {bad}")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
