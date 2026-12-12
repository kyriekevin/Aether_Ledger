# Operations

[简体中文](operations_zh-CN.md)

## Collection scope

The ledger collects daily tokens and API-equivalent cost from local session logs. It no longer
collects Multica and does not query its tasks, issues, agents or comments. Model names and
input/output/cache components remain necessary for pricing and reconciliation.

| Store | Source |
| --- | --- |
| `antigravity.json` | ccusage Antigravity adapter over `~/.gemini/antigravity` conversation databases |
| `claude.json` | ccusage Claude logs, including Trae-launched Claude sessions in the same log tree |
| `codex.json` | ccusage ordinary Codex logs |
| `deepseek.json` | Persona's DeepSeek API calls, read from the `model_usage` lines of its assistant manager log (`~/.persona/managers/assistant/manager.log`) |
| `codex-multica.json` | Historical only: no longer collected, retained for past Multica Codex usage |
| `traex.json` | ccusage Codex parser over the TRAE CLI home, with normalized model names |

Each source retains a separate cumulative store to avoid mixing its high-water mark with another
source. Multica collection is retired: the historical `codex-multica.json` stores are not updated
and still contribute to the dashboard. DSH and OpenCode are no longer collected, and their stores
have been removed.

DeepSeek usage comes only from calls Persona routes to its DeepSeek launcher; calls through the
Claude launcher already reach `claude.json` through Claude Code and are not read again. Persona began
logging `model_usage` on 2026-12-02, so earlier days have no data. The log is re-read in full on every
run and the store keeps the larger value, so repeated runs do not double count. Model names outside the public `deepseek-*` slugs are stored as `unknown`. Calls whose usage
Persona could not report carry no tokens and are skipped. Persona's `input_tokens` and
`cache_read_input_tokens` are stored as separate components, as reported. Persona names the model
`deepseek-flash`, which is priced as `deepseek-v4.1-flash`. Each machine that runs Persona reads its
own log and writes its own role's store.

Antigravity keeps usage in per-conversation SQLite files and prunes them, so its store is written
the same way as the others. The adapter reports no speed or long-context tier, so Antigravity days
are priced at the standard official rate. The pinned ccusage revision resolves Antigravity's
internal model ids; a name it leaves as `model_placeholder_m*` stays visible and unpriced.

No Multica configuration is read. A leftover `~/.config/token-activity/multica.json` and
`MULTICA_*` launchd variables are no longer used; `make health` flags them until you delete the
file and run `make install`. `data/multica.json` remains as historical task metadata and does not
contribute to token totals.

## Setup

Python is pinned to 3.11. On macOS, install dependencies and verify the ccusage runtime:

```sh
brew install uv ccusage gh rust
uv run python scripts/ccusage_runtime.py --install
uv run python scripts/ccusage_runtime.py --check
mkdir -p ~/.config/token-activity
printf 'personal\n' > ~/.config/token-activity/node_name
make install
make health
```

Use the appropriate public role: `work`, `personal`, or `devbox`. Git must have authenticated push
access; the `work` and `personal` writers also need authenticated `gh` for rollover recovery.

<a id="ccusage-runtime-upgrade"></a>

### ccusage runtime

| Item | Current value |
| --- | --- |
| Version | `20.0.50` (v20.0.50, 2026-11-11) |
| Upstream revision | `b71a1aae581b5961655b2cacf4aaf8c402981554` |
| Installed binary | `~/.cache/aether-ledger/ccusage/<revision>/ccusage` |
| Long-context models verified | `ccusage.longContextModels` in `config/official-pricing.json` |

The revision is pinned in `scripts/ccusage_runtime.py` (`REVISION`) and recorded as
`ccusage.verifiedRevision` in the pricing table; a test keeps the two equal. The installer builds it
with `cargo` in a local cache. The revision's models.dev snapshot is generated into the source tree
(`ccusage-pricing-snapshots`), so long-context boundaries are fixed by the revision rather than
fetched at build time. v20.0.51 and later require Rust 1.100, which is why this revision is pinned;
this revision already resolves Antigravity's internal model ids, so no placeholder map is needed.

ccusage takes each model's long-context boundary from that embedded snapshot; pricing overrides
cannot set it, and a model the snapshot lacks falls back to 200K. `--check` and `--install`
therefore probe every model in `longContextModels` below, at, and above the 272K request boundary,
including cached input and Fast mode. A compatible system runner is accepted only if it passes the
same probes. A failed probe stops all ccusage-backed collection while preserving stored data.
Ordinary shell `ccusage` remains unchanged.

To upgrade:

1. Pick an upstream revision whose models.dev snapshot gives each new long-context model its
   official boundary.
2. Update `REVISION` and `VERSION` in `scripts/ccusage_runtime.py`, `verifiedRevision` and
   `minimumVersion` in the pricing table, this table, and the Chinese copy.
3. Add the models to `longContextModels`, then run `--install` and `--check`. An
   `update_pricing.py` model reported as `UNSUPPORTED` for long-context pricing is not covered yet.
4. Run `--install` on every writing device before the new code reaches its writer. The binary
   cache is keyed by revision, so a writer that picks up the new revision without that binary
   fails its probe and stops ccusage-backed collection until the install runs.

## Scheduled sync

The launchd agent runs at minutes 0, 15, 30, and 45. `make install` creates or reuses a dedicated
linked worktree at `~/.cache/aether-ledger/writer`, renders its path and private environment into
the agent, and reloads it. Use `--writer-worktree PATH` with `scripts/install_launchd.py` to override
the location. Development branch changes do not change the writer's code.

The writer takes a Git lock, catches up its daily branch, reads each source, merges cumulative
stores, and publishes data-only commits. A source failure preserves that source's data, lets other
sources publish, and returns 1. An empty source is not necessarily a failure: it may be idle,
unconfigured, or missing logs. Inspect `latest_day` and `today_tokens` as well as the status.

Code reaches the writer through the next daily branch. Switching days ends the current tick;
the following tick runs the new code. A merge to `main` does not update today's running writer.
Old `--include-statistics` and `--include-multica-tasks` arguments are accepted as no-ops so existing
schedules keep collecting tokens. Reinstall to remove them; `make health` reports stale arguments.

Logs are `~/Library/Logs/aether-ledger/sync.log` and `sync.err.log`. Health checks inspect binaries,
configuration, the installed script path, and source discovery. They do not prove a successful
pricing probe or remote publication.

### Manual sync

A terminal does not inherit launchd's private source settings. To run with the installed command,
writer path and environment:

```sh
uv run python - <<'PYTHON'
import plistlib
import subprocess
from pathlib import Path

plist = Path.home() / "Library/LaunchAgents/com.kyriekevin.aether-ledger.plist"
with plist.open("rb") as stream:
    agent = plistlib.load(stream)
command = agent["ProgramArguments"]
script = next(Path(arg) for arg in command if Path(arg).name == "sync_usage.py")
result = subprocess.run(command, cwd=script.parent.parent, env=agent["EnvironmentVariables"])
raise SystemExit(result.returncode)
PYTHON
```

This writes and attempts publication. `--no-push` still writes local stores, but skips branch
switching, commits and pushes. It is not a dry run. `--help`, `make health`, logs and `git status`
are suitable for read-only inspection. `--reconcile-since YYYY-MM-DD` accepts lower observations
from that date and is reserved for intentional corrections.

### Linux workers

launchd, `make install`, and `make health` are macOS-only. On Linux, `make health` reports the
missing launchd agent; that is expected.
Install uv, Rust, and Git push access, then build and check the ccusage runtime as in
[Setup](#setup). `gh` is needed only by `work` and `personal` writers.

A Linux worker writes as the `devbox` role: `printf 'devbox\n' > ~/.config/token-activity/node_name`.
Run one writer per role at a time. A replacement worker reuses the same role, so a worker change
needs no identity migration; restore `node_name` before the first sync if the home directory was
lost. Usage recorded before the change is kept, because stores only accept higher observations.

Create the writer worktree from today's branch, or from `main` when that branch does not exist yet:

```sh
day="usage/$(TZ=Asia/Shanghai date +%F)"
git fetch origin
git worktree add --track -b "$day" ~/.cache/aether-ledger/writer "origin/$day" \
  || git worktree add --detach ~/.cache/aether-ledger/writer origin/main
```

Run the writer in a loop that matches the launchd schedule. The lock keeps one loop per worker, so
the starter is safe to call repeatedly:

```sh
#!/usr/bin/env bash
export TZ=Asia/Shanghai
LOG_FILE="${LOG_FILE:-$HOME/.local/state/aether-ledger/sync.log}"
mkdir -p "$(dirname "$LOG_FILE")" ~/.cache/aether-ledger
exec 9>~/.cache/aether-ledger/loop.lock
flock -n 9 || exit 0
cd ~/.cache/aether-ledger/writer || exit 1
while true; do
  timeout 1200 uv run --script scripts/sync_usage.py >> "$LOG_FILE" 2>&1
  sleep $(( 900 - $(date +%s) % 900 + 5 ))
done
```

Start it detached, for example with `setsid nohup bash loop.sh >/dev/null 2>&1 &`. The loop must
see the same `CLAUDE_CONFIG_DIR` and `CODEX_HOME` as the agents it measures, because ccusage reads
those variables to find their logs; otherwise those sources come back empty rather than failing.
Set `GIT_SSH_COMMAND` too if pushes use a dedicated key. A worker that is reclaimed kills the loop,
so call the starter again from something that runs on each new worker, such as a shell profile or
an agent session-start hook.

## Pricing and stores

Stores are date-keyed JSON objects under `data/{work,personal,devbox}/`.
Each day contains `totalTokens`, `totalCost`, and model-level token components where available.
Pricing provenance marks incomplete or unpriced observations. Only the four canonical token
store names contribute to the heatmap; other retained data is still audited.

Rates come from `config/official-pricing.json`. ccusage runs offline with generated overrides,
while retaining request-level Fast and long-context classification for correct prices. Missing
official prices contribute tokens with provisional zero cost (`costSource: "unpriced"`). A later
applicable rate can repair that amount even if tokens are unchanged. For an unpriced snapshot,
the dashboard uses the model token breakdown and standard rates as a minimum estimate.
For historical observations listed in `historicalUnpricedModels`, it also adds the newly priced
models to the stored cost, preserving any existing premiums. The lookup matches the original
store, date, token counts and cost so an updated observation does not receive the old adjustment.
TRAE routing prefixes are resolved
before looking up a model's price. Models marked `ccusageStandardOnly` use short-context
standard estimates until ccusage's request-level pricing is verified for them. The DeepSeek Flash
estimate uses the published peak rate. The dashboard reports API-equivalent estimates, separate
from subscription billing.

```sh
uv run --script scripts/update_pricing.py
uv run --script scripts/update_pricing.py --apply --effective-from YYYY-MM-DD
```

Normal cumulative merging protects stored observations against missing or rotated logs. Keep the
model components, source separation, price provenance, and reconciliation behavior when changing
collectors. Never hand-edit generated stores.

A day that carries the same call under two model names (a routed alias and the true name) is
folded on its next merge: one row survives, whichever the official table prices higher, and the
duplicate tokens are subtracted from the day total when that total was exactly the breakdown sum.
This also cleans a store written before the alias skip existed, so a stale writer copy cannot
republish the pair.

## Branches and verification

High-frequency commits go to `usage/YYYY-MM-DD`, using Asia/Shanghai dates. The daily workflow
squash-merges completed days, regenerates `assets/token-activity.svg`, validates and pushes `main`,
then deletes completed branches and creates today's branch. Preserve this ordering: a failed
publication must leave recoverable source branches. Writers can request missed-rollover recovery.
After the squash and before pushing `main`, the workflow runs the test suite against the merged
tree; the first validation step only sees the `main` the job started from, so this is what stops a
bad day branch from being published and breaking every later run.

Human changes go through pull requests with Conventional Commit subjects and no-reply commit
emails. Run `make verify` before handoff: tests, public-data audit, heatmap freshness, Python
compilation, and whitespace checks. CI also audits the whole incoming commit range and author emails.
Keep GitHub's email privacy enabled for squash merges. Only the daily workflow pushes to `main`.

Regenerate the heatmap with `uv run --script scripts/render_dashboard.py`. It sums all canonical
stores, uses the latest active day as its endpoint, and displays daily activity plus token/cost
summaries. `--check` verifies freshness without writing.

For intraday consumers, read the dedicated writer's canonical stores or the current remote daily
branch. `main` contains completed days. Compare with the actual remote tip to verify publication;
a local upstream ref, exit 0, or completed source read alone is insufficient evidence.

## Recovery

Before reconciliation, preserve a copy of the stores and confirm source completeness. Reported
collection failures abort reconciliation before writes, but empty sources
can still omit data. Absent dates retain their values; present dates can be lowered. The option
affects all collected stores and cannot reconstruct missing logs.

A failed push keeps a local commit for retry; dirty files block day switching. A failed rollover
keeps completed branches. Malformed canonical JSON stops heatmap generation. Check the installed
writer's branch, revision, source summaries and stderr before retrying.

The repository is public. Never commit prompts, session exports, repository names, hostnames,
usernames, absolute user paths, session identifiers or private journals. Public-data validators
remain in place for all retained snapshots.
