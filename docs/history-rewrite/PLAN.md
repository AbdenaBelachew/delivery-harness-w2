# Git history rewrite plan (REVIEW ONLY: nothing in this file has been executed)
Repo `D:\tenx\week2\delivery-harness-w2` · remote `https://github.com/AbdenaBelachew/delivery-harness-w2.git` (PUBLIC, 0 forks, 0 PRs, 0 releases, 0 webhooks, 1 collaborator = owner; no tags; one branch `main`).

## 0. Facts found by inspection (read-only)
| Item | Finding |
|---|---|
| Refs | `refs/heads/main` and `origin/main` only. No tags, no stashes, no worktrees, not shallow, no submodules/LFS. |
| **Remote state (corrects the premise)** | `git ls-remote origin` returns `62aea9e` for `main` and `HEAD`: **62aea9e is already pushed**. There is no "unpushed commit to preserve": all 14 commits are public. |
| Commits | 14. Unchanged by the rewrite: `5436d42 812864d 530ef57 9c0eabe b7c1ce9 9cfb1f8` (they predate the bad commit). Rewritten (new hashes): `154f9a7 0cc3ffd c7b6190 c2a37d6 7161cb9 51bb650 e0f826b 62aea9e` (154f9a7 and every descendant). |
| Introduced by | `154f9a7` added `workdir_run4/5/6/harness.sqlite3-wal` and `-shm`; `0cc3ffd` untracked them (they stay in history). |
| Blobs with credentials | wal: run4 `8e0f0839`, run5 `0cf1c550`, run6 `0a43fef5`. Fields (names only): run4/5 `factory_token`,`app_token`; run6 also `inbound_secret`,`webhook_secret`. The `-shm` files are index files (path-matched, no pattern hits). |
| Other paths added by `154f9a7` (no credential patterns found, scan of all 200 blobs) | `workdir_run6/conversations/*.json` (4), `workdir_run6/products/prod-halden-order-1/decisions.jsonl`, `workdir_run6/world_tools.json`. Contain synthetic client/persona text, not secrets. |
| Not found in any revision | relay key (`swrelay.v1.`), model API keys (`sk-`), bearer tokens. Matches in `tests/test_gateway_budget.py`, `tests/test_world_contract.py`, docs, `tests/test_webhook_security.py` are fake fixtures / the public Standard Webhooks vector (allow-listed in the scanner). |
| Blind spots | the scanner only knows the patterns above. Anything else (e.g. the registration secret, other formats) must be checked by the owner. Untracked local `workdir*/` directories on disk still hold live-format secrets; they are not in git. |
| Author metadata | all commits carry the owner's personal email address publicly. Out of scope; a `--mailmap` pass could change it, but only do that deliberately. |
| Tooling | `git-filter-repo` is **not installed** (git 2.56 on Windows). |
| Branch protection | not checked; a protected `main` rejects force-pushes (check in step 6). |

## 1. Decisions the owner must make
1. **Scope of removal.** *Option B (recommended, surgical):* remove only `workdir_run*/harness.sqlite3-wal` and `-shm`. Everything else (conversations, decisions.jsonl, world_tools.json) stays, and the **new HEAD tree will be byte-identical to today's HEAD tree**, which gives a strong verification (step 5). *Option A:* remove the whole `workdir_run4/5/6` directories (also drops the run-6 conversations/decisions evidence from history and changes the HEAD tree).
2. **Credentials come first.** A rewrite does not un-leak anything: the repo has been public and anyone may have cloned it. Revocation is the real remediation (section 8). The rewrite only removes the files from the public history.
3. **Window.** Nobody else pushes to this repo during steps 2-7. Today that is only the owner (and anything auto-syncing as the owner, e.g. an editor's auto-push: turn it off).
4. GitHub keeps old objects reachable by commit SHA / cached views until its garbage collection. After the force-push the owner should ask GitHub Support to purge cached views and unreachable objects for this repository (there are no forks or PRs to purge).

## 2. Variables (PowerShell)
```powershell
$Repo    = 'D:\tenx\week2\delivery-harness-w2'
$Backup  = 'D:\tenx\week2\backups\harness-pre-rewrite-20261217'   # OUTSIDE the repo, not in a synced/shared folder
$Work    = 'D:\tenx\week2\rewrite-work\delivery-harness-w2'        # fresh clone used for the rewrite
$Remote  = 'https://github.com/AbdenaBelachew/delivery-harness-w2.git'
$OldMain = '62aea9e6c952dc439c04876cdef2af224c3987c5'              # what the remote has now (verified with git ls-remote)
```

## 3. Preconditions and full backup (safe: read-only on the repo)
```powershell
# 3.1 install the tool (the only thing that changes the machine; needs the owner's OK)
py -m pip install git-filter-repo
git filter-repo --version

# 3.2 confirm the remote is what this plan assumes
git -C $Repo ls-remote origin            # expect refs/heads/main = $OldMain and nothing else
git -C $Repo status -sb                  # expect clean tree (untracked workdir*/ is fine), main...origin/main

# 3.3 backups. NOTE: they contain the leaked files, so they are secrets themselves: keep offline, delete after the rewrite is accepted
New-Item -ItemType Directory -Force $Backup | Out-Null
git clone --mirror $Remote "$Backup\mirror.git"                      # exact copy of what GitHub has (all refs)
git -C $Repo bundle create "$Backup\local-all.bundle" --all          # everything local, incl. reflog-reachable branch tips
git -C $Repo bundle verify "$Backup\local-all.bundle"
Copy-Item -Recurse -Force $Repo "$Backup\working-tree-copy"          # includes untracked workdir*/ run state
Get-FileHash "$Backup\local-all.bundle" -Algorithm SHA256 | Format-List
git -C "$Backup\mirror.git" rev-parse refs/heads/main                # must equal $OldMain
```

## 4. The rewrite (in a FRESH clone, never in the working repo)
```powershell
New-Item -ItemType Directory -Force (Split-Path $Work) | Out-Null
git clone --no-local $Repo $Work          # filter-repo insists on a fresh clone; this one has no GitHub credentials in use
Set-Location $Work

# Option B (recommended): only the database WAL/SHM files, in every commit, every ref
git filter-repo --force --invert-paths `
  --path-glob 'workdir_run*/harness.sqlite3-wal' `
  --path-glob 'workdir_run*/harness.sqlite3-shm'

# Option A instead (whole run directories):
# git filter-repo --force --invert-paths --path workdir_run4 --path workdir_run5 --path workdir_run6

# Defence in depth for the future (committed AFTER verification, as a normal commit):
#   .gitignore already has: workdir*/  *.sqlite3*  !conversations/
```
What this does: rewrites all 14 commits; drops only the matching paths; keeps messages, authors, dates and trailers (`Co-Authored-By`); commits that become empty are pruned (none expected: `0cc3ffd` also edits `.gitignore`, so it survives with only that change; expect **14 commits**). It also expires the reflog and gc's the fresh clone. Hashes change from `154f9a7` onward.

## 5. Verify the rewritten history BEFORE touching the remote
```powershell
Set-Location $Work
git rev-list --all --count                                    # expect 14 (Option B / A)
git log --oneline --all                                       # all 14 subjects present; 154f9a7's replacement no longer adds any workdir_run*/harness.sqlite3-* file
git log --all --oneline -- 'workdir_run4/harness.sqlite3-wal' 'workdir_run5/harness.sqlite3-wal' 'workdir_run6/harness.sqlite3-wal' `
                          'workdir_run4/harness.sqlite3-shm' 'workdir_run5/harness.sqlite3-shm' 'workdir_run6/harness.sqlite3-shm'   # expect NO output
git rev-list --objects --all | Select-String 'sqlite3'        # expect NO output
foreach ($b in '0a43fef5','8e0f0839','0cf1c550') { git cat-file -e $b 2>$null; "$b present: $($LASTEXITCODE -eq 0)" }   # expect False x3
# Option B only: the final tree must be IDENTICAL to the tree you have today (nothing legitimate lost)
$new = git rev-parse 'HEAD^{tree}'; $old = git -C $Repo rev-parse '62aea9e^{tree}'; "trees equal: $($new -eq $old)"   # expect True
# per-commit sanity: the list of commit subjects must be unchanged
(git log --format='%s' | Sort-Object) -join "`n" | Out-File "$Backup\new-subjects.txt"
(git -C $Repo log --format='%s' | Sort-Object) -join "`n" | Out-File "$Backup\old-subjects.txt"
Compare-Object (Get-Content "$Backup\old-subjects.txt") (Get-Content "$Backup\new-subjects.txt")     # expect no difference
# credential-pattern scan of every revision (prints path/pattern names/counts only, never values)
py -I "$Repo\docs\history-rewrite\scan_history.py" $Work            # expect: "unexpected hits: 0" and exit code 0 (run it against the CURRENT repo first: it reports 6 hits = the 3 wal + 3 shm paths)
# tests still pass on the rewritten HEAD
$env:PYTHONPATH = "$Work\src"; py -m pytest -q -p no:cacheprovider --basetemp=.pt_tmp; Remove-Item -Recurse -Force .pt_tmp
```
Stop here if ANY expectation fails. Nothing has changed on GitHub yet.

## 6. Force-push (needs the owner's explicit go-ahead; do not run before sections 3 and 5 pass)
```powershell
# 6.1 is main protected? (a protected branch rejects force-pushes; unprotect temporarily only if it is)
gh api repos/AbdenaBelachew/delivery-harness-w2/branches/main/protection 2>&1 | Select-Object -First 3
# 6.2 re-check nobody pushed since the backup
git ls-remote $Remote refs/heads/main            # must still equal $OldMain
# 6.3 filter-repo removes the 'origin' remote on purpose: add it back
Set-Location $Work
git remote add origin $Remote
# 6.4 push ONLY main, only if the remote is still exactly $OldMain (the lease is pinned to that SHA, so a concurrent push aborts it)
git push --force-with-lease=refs/heads/main:$OldMain origin main
# 6.5 verify the public side
git ls-remote $Remote                             # main must equal: git -C $Work rev-parse HEAD
git clone --mirror $Remote "$Backup\post-push-check.git"
py -I "$Repo\docs\history-rewrite\scan_history.py" "$Backup\post-push-check.git"     # expect unexpected hits: 0
git -C "$Backup\post-push-check.git" cat-file -e 0a43fef5 2>$null; "wal blob present in fresh public clone: $($LASTEXITCODE -eq 0)"   # expect False
```
Use `--force-with-lease` with the explicit SHA (a bare `--force-with-lease` is meaningless in the fresh clone, which has no remote-tracking ref). Never `--force`. Never `--mirror` push (it would also delete refs). No tags/branches exist, so `--all`/`--tags` are not needed.
**Rollback** (only if the push produced something unexpected): `git -C "$Backup\mirror.git" push --force-with-lease=refs/heads/main:<new-sha> $Remote "$OldMain`:refs/heads/main"`: restores the old history (and the leak) exactly.

## 7. Who and what is affected, and how to re-sync
* Rewritten hashes: `154f9a7`...`62aea9e` (8 commits, all survive with new ids). Older 6 commits keep their hashes.
* Refs affected: `main` only. No branches, tags, PRs, forks or releases exist (checked via `gh api`: 0 pulls, 0 forks, 0 releases, 0 hooks, 1 collaborator).
* People/machines: the owner's working clone `D:\tenx\week2\delivery-harness-w2`; any other machine, CI, or editor auto-sync using this repo; anyone who cloned while it was public (cannot be recalled). Course staff who may have pulled the repo for grading should be told the history was rewritten and the commit hashes in earlier submissions/links changed. If a submission was made pointing at a hash >= `154f9a7`, re-submit/notify with the new hash.
* Re-sync the owner's working clone (after the push is verified), keeping untracked `workdir*/` run state:
```powershell
Set-Location $Repo
git fetch origin
git status -sb                                    # make sure there is nothing unpushed/uncommitted you care about (new work: commit to a temp branch first)
git branch backup/pre-rewrite-main                # keeps the old commits reachable locally (they hold the leaked files! delete this branch after acceptance)
git reset --hard origin/main                      # DESTRUCTIVE to local tracked changes: only after the line above looks right
git branch -D backup/pre-rewrite-main             # when satisfied
git reflog expire --expire=now --all; git gc --prune=now --aggressive
```
  Simpler and safer alternative: leave `$Repo` alone, `git clone $Remote D:\tenx\week2\delivery-harness-w2-clean`, and continue from the clean clone.
* Any other collaborator: do NOT `git pull` / merge (it would re-introduce the old history). Re-clone, or `git fetch origin; git reset --hard origin/main`, and re-apply unpushed work with `git cherry-pick` from a backup branch.

## 8. Credentials (manual; nothing here is automated)
| Credential | State | Owner action |
|---|---|---|
| Sim Hours world tokens (`factory_token`, `app_token`) of runs 4, 5, 6 | all `expires_at` values in the leaked files are in the past (2026-01-05, 2026-12-16T13:07Z, 2026-12-16T13:19Z); one token was seen refused as `run_ended` | confirm in the Sim Hours console that those runs are ended/revoked; if the console offers revocation, use it |
| `inbound_secret`, `webhook_secret` (run 6) | scoped to that run's world | confirm revoked with the run; they are useless once the run is over, unverified |
| **Relay key** | was pasted into chat; **not** in git history | **rotate it** in the Sim Hours console, put the new value only in the environment (`HARNESS_RELAY_KEY`), never in a file or chat |
| Registration secret / model keys | not found in history; the scanner is pattern-based | owner to check where they were ever written; rotate if in doubt |
After the rewrite also delete: `$Backup` (it contains the leaked files), the local untracked `workdir_run*/` directories once no longer needed, and the stale `-wal/-shm` files.

## 9. Approval gates
1. Owner approves scope (Option A or B) and the `pip install`.
2. Owner confirms credential steps in section 8 are done or scheduled (the rewrite does not replace them).
3. Backups (section 3) exist and verify.
4. Section 5 passes in full.
5. **Owner says "push"** → section 6. Nothing before step 5 changes GitHub.
