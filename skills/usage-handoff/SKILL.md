---
name: usage-handoff
description: >-
  Automatic Antigravity quota guard (PreInvocation hook via `agy usage --json`) and
  structured session handoff workflow. Automatically stops work and writes HANDOFF.md
  when the active model group's quota drops to <= 5% (5-hour) or <= 3% (weekly), and
  hard-blocks at <= 2% (5-hour) or <= 1% (weekly). Also use whenever the user manually
  asks to write handoff notes ("寫交接筆記", "handoff", "幫我收尾交接"), resume from
  HANDOFF.md, or check/adjust usage-handoff thresholds.
---

# Usage Handoff Guard & Session Continuity

Combines an automatic `PreInvocation` lifecycle hook (`hooks.json` + `usage_guard.py`) with a structured `HANDOFF.md` continuity protocol so long sessions stop gracefully before hitting 0% quota.

## How the Automatic Guard Works

1. **`PreInvocation` Hook** runs `usage_guard.py`:
   - Queries `agy usage --json` (cached in `/tmp/antigravity-usage-handoff-<uid>/usage_cache.json`: 90s TTL normally, 30s TTL when within 5% of any soft threshold).
   - Matches the current conversation's `modelName` to its quota group (`Gemini Models` vs. `Claude and GPT models`; falls back to all groups if unrecognized) and evaluates per-window thresholds:

     | Quota Window | Soft Stop (Write `HANDOFF.md` & Stop) | Hard Stop (Terminate Execution) |
     | :--- | :---: | :---: |
     | **5-Hour (`5h`)** | **≤ 5%** | **≤ 2%** |
     | **Weekly (`weekly`)** | **≤ 3%** | **≤ 1%** |

   - **Soft Stop**: Injects a one-time `systemMessage` per conversation/reset window instructing the agent to stop starting new work, write the handoff note, and finish the turn cleanly.
   - **Hard Stop**: Returns `terminationBehavior: "terminate"` with an `errorMessage` to prevent burning the last remaining quota.
   - **Fail-Open**: If `agy` is missing, unauthenticated, or times out, the hook outputs `{}` and never blocks the agent loop.

## Handoff File Location

- **Active workspace open**: Write to `<workspace_root>/HANDOFF.md` (if the workspace is a Git repository, remind the user to keep `HANDOFF.md` in `.gitignore` if they do not want to commit it).
- **No active workspace**: Write to `~/.gemini/handoffs/<YYYY-MM-DD>-<short-topic>.md`.

## Standard `HANDOFF.md` Format

When triggered automatically by `USAGE_HANDOFF_SOFT_STOP` or requested manually by the user, immediately stop starting new tasks, finish any tiny in-flight atomic step only if safe, and write `HANDOFF.md` with these sections:

```markdown
# Session Handoff — <Short Title>

- **Updated**: <YYYY-MM-DD HH:MM TZ>
- **Workspace**: `<workspace path or none>`
- **Trigger**: Quota low (<model group> <bucket> remaining <X>%, resets <reset_time>) / Manual handoff

## 1. Current Goal
One-sentence summary of what the user is trying to accomplish.

## 2. Completed
- Concrete completed items with file paths and verification status.

## 3. In Progress & Remaining Tasks
- [ ] Exact next task to do first
- [ ] Subsequent tasks in priority order

## 4. Key Decisions & Context
- Important architectural/design decisions, constraints, or user preferences agreed on so far.
- Avoid pasting huge logs; reference file paths instead.

## 5. Modified / Relevant Files
- `path/to/file` — brief description of change or role

## 6. Next Session First Step
Exact command, file to read, or prompt the next agent should execute immediately upon resuming.

## 7. Known Risks / Blockers
- Any failing tests, uncommitted changes, pending external inputs, or gotchas.
```

After writing the file:
1. Give the user a concise summary (remaining quota, reset time if known, and clickable link to the handoff file).
2. Stop immediately without starting further work.

## Resuming in a New Session

When the user asks to resume from `HANDOFF.md`:
1. Read `HANDOFF.md` (and check `git status` if in a repo).
2. Confirm the next priority task briefly and continue from **Section 6 (Next Session First Step)**.

## Managing & Troubleshooting

- **Check current quota status manually**:
  ```bash
  /usr/bin/python3 ~/.gemini/config/skills/usage-handoff/scripts/usage_guard.py --check
  ```
- **Simulate thresholds without touching real quota**:
  ```bash
  /usr/bin/python3 ~/.gemini/config/skills/usage-handoff/scripts/usage_guard.py --simulate 0.025 weekly
  /usr/bin/python3 ~/.gemini/config/skills/usage-handoff/scripts/usage_guard.py --simulate 0.04 5h
  /usr/bin/python3 ~/.gemini/config/skills/usage-handoff/scripts/usage_guard.py --simulate 0.008 weekly
  ```
- **Adjust thresholds**: Edit `WINDOW_THRESHOLDS` in `usage_guard.py`.
- **Temporarily disable**: Set `"enabled": false` under `"usage-handoff"` in `~/.gemini/config/hooks.json`.
- **Clear cache / debounce state**:
  ```bash
  rm -rf /tmp/antigravity-usage-handoff-$(id -u)
  ```
