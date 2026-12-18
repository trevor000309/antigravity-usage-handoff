# antigravity-usage-handoff

An Antigravity plugin, `PreInvocation` lifecycle hook, and skill that monitors your remaining model quota via `agy usage --json` and automatically stops work to write a structured `HANDOFF.md` before you hit 0%.

## Why?

Long coding or research sessions often hit Antigravity's 5-hour or weekly quota mid-task, leaving uncommitted changes and lost context. Because `AGENTS.md` / skills alone cannot automatically poll quota without burning extra tool calls and tokens, this plugin uses a lightweight, zero-token `PreInvocation` hook paired with a handoff skill:

| Quota Window | Soft Stop (Write `HANDOFF.md` & Stop) | Hard Stop (Terminate Execution) |
| :--- | :---: | :---: |
| **5-Hour (`5h`)** | **≤ 5%** | **≤ 2%** |
| **Weekly (`weekly`)** | **≤ 3%** | **≤ 1%** |

## Features

- **Model-group aware**: Matches the current conversation's model (`Gemini Models` vs. `Claude and GPT models`) so running low on one provider won't interrupt another.
- **Two-tier protection**:
  - **Soft stop**: Injects a one-time `systemMessage` (per conversation & reset window) telling the agent to stop new work, write `HANDOFF.md`, report the reset time, and end the turn.
  - **Hard stop**: Returns `terminationBehavior: "terminate"` with an `errorMessage` to protect your final quota buffer.
- **Smart caching**: Caches `agy usage --json` in `/tmp` (90s TTL normally, 30s TTL when within 5% of a soft threshold) so it adds negligible latency.
- **Workspace-first handoff notes**: Writes to `<workspace>/HANDOFF.md` when a workspace is open, or falls back to `~/.gemini/handoffs/<YYYY-MM-DD>-<id>.md`.
- **Fail-open by design**: If `agy` is missing, signed out, or times out, the hook exits cleanly with `{}` and never blocks your workflow.
- **Zero external dependencies**: Uses Python 3 standard library only.

## Prerequisites

- **Google Antigravity** (App, IDE, or CLI)
- **Antigravity CLI (`agy`) v1.5.22+** installed and signed in to your account (used by the hook to read `agy usage --json`):
  ```bash
  # macOS / Linux
  curl -fsSL https://antigravity.google/cli/install.sh | bash
  # or on macOS via Homebrew
  brew install --cask antigravity-cli

  # Sign in once
  agy
  ```

## Installation

### Option 1: Install as an Antigravity Plugin (Recommended)

Clone this repository into your global Antigravity plugins directory:

```bash
git clone https://github.com/trevor000309/antigravity-usage-handoff.git \
  ~/.gemini/config/plugins/antigravity-usage-handoff
```

Antigravity will automatically discover `plugin.json`, `hooks.json`, and `skills/usage-handoff/SKILL.md`.

### Option 2: Install Skill via `skills.sh` CLI + Manual Hook

```bash
npx skills add trevor000309/antigravity-usage-handoff -g -y
```

*(Note: `npx skills add` installs the `usage-handoff` skill. To enable automatic quota polling, also copy `scripts/usage_guard.py` and register it in `~/.gemini/config/hooks.json` as shown below.)*

### Option 3: Manual Global Config (`~/.gemini/config/`)

1. Copy `skills/usage-handoff/SKILL.md` to `~/.gemini/config/skills/usage-handoff/SKILL.md`.
2. Copy `scripts/usage_guard.py` to `~/.gemini/config/skills/usage-handoff/scripts/usage_guard.py`.
3. Add `"usage-handoff"` to `~/.gemini/config/hooks.json`:

```json
{
  "usage-handoff": {
    "PreInvocation": [
      {
        "type": "command",
        "command": "python3 ./skills/usage-handoff/scripts/usage_guard.py",
        "timeout": 10
      }
    ]
  }
}
```

## Verification & Testing

Check your live quota and matched bucket:

```bash
python3 scripts/usage_guard.py --check
```

Simulate soft-stop and hard-stop hook payloads without affecting your real quota or debounce state:

```bash
# Weekly soft stop (2.5% <= 3%)
python3 scripts/usage_guard.py --simulate 0.025 weekly

# 5-hour soft stop (4.0% <= 5%)
python3 scripts/usage_guard.py --simulate 0.04 5h

# Weekly hard stop (0.8% <= 1%)
python3 scripts/usage_guard.py --simulate 0.008 weekly
```

## Customization

- **Adjust thresholds**: Edit `WINDOW_THRESHOLDS` at the top of `scripts/usage_guard.py`:
  ```python
  WINDOW_THRESHOLDS = {
      "5h": (0.05, 0.02),      # (soft_stop, hard_stop)
      "weekly": (0.03, 0.01),
  }
  ```
- **Temporarily disable**: Add `"enabled": false` under `"usage-handoff"` in `hooks.json`.
- **Clear cache / debounce state**:
  ```bash
  rm -rf /tmp/antigravity-usage-handoff-$(id -u)
  ```

## License

MIT © [trevor000309](https://github.com/trevor000309)
