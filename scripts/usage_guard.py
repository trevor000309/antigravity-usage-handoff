#!/usr/bin/env python3
"""Antigravity PreInvocation lifecycle hook: quota guard & handoff trigger.

Checks remaining quota via `agy usage --json` (with local file caching) for the
active conversation's model group using per-window thresholds:
  - 5-hour window (`5h`):     <= 5% soft stop (write HANDOFF.md), <= 2% hard stop
  - Weekly window (`weekly`): <= 3% soft stop (write HANDOFF.md), <= 1% hard stop

Fails open (`{}`) on any error, missing binary, or timeout so it never breaks
normal Antigravity usage.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

# Per-window thresholds: window -> (soft_stop_fraction, hard_stop_fraction)
WINDOW_THRESHOLDS: dict[str, tuple[float, float]] = {
    "5h": (0.05, 0.02),      # 5-hour window: 5% soft stop, 2% hard stop
    "weekly": (0.03, 0.01),  # Weekly window: 3% soft stop, 1% hard stop
}
DEFAULT_THRESHOLDS: tuple[float, float] = (0.05, 0.02)
RECOVERY_MARGIN = 0.02       # Clear debounce state once quota recovers above soft + 2%

# Cache TTLs (seconds)
CACHE_TTL_NORMAL = 90
CACHE_TTL_LOW = 30           # Poll faster when within 5% of any soft threshold
LOW_TTL_MARGIN = 0.05
AGY_TIMEOUT_SECONDS = 6

STATE_DIR = os.path.join(
    tempfile.gettempdir(),
    f"antigravity-usage-handoff-{os.getuid()}",
)
CACHE_PATH = os.path.join(STATE_DIR, "usage_cache.json")

THIRD_PARTY_MODEL_HINTS = (
    "claude",
    "sonnet",
    "opus",
    "haiku",
    "gpt",
    "openai",
    "codex",
    "o1",
    "o3",
    "o4",
)
GEMINI_MODEL_HINTS = (
    "gemini",
    "neon",
    "carbon",
    "hydrogen",
    "orchestrator",
    "flash",
    "pro",
)


def _atomic_write_json(path: str, data: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp_path = f"{path}.{os.getpid()}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp_path, path)


def _read_json(path: str) -> dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _thresholds_for_window(window: str) -> tuple[float, float]:
    return WINDOW_THRESHOLDS.get((window or "").strip().lower(), DEFAULT_THRESHOLDS)


def _find_agy_bin() -> str | None:
    found = shutil.which("agy")
    if found:
        return found
    home = os.path.expanduser("~")
    candidates = [
        os.path.join(home, ".local", "bin", "agy"),
        "/opt/homebrew/bin/agy",
        "/usr/local/bin/agy",
        os.path.join(home, ".antigravity", "bin", "agy"),
    ]
    for path in candidates:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def _extract_groups(raw_usage: dict[str, Any]) -> list[dict[str, Any]]:
    cmd = raw_usage.get("command")
    if isinstance(cmd, dict):
        data = cmd.get("data")
        if isinstance(data, dict) and isinstance(data.get("groups"), list):
            return data["groups"]
    if isinstance(raw_usage.get("groups"), list):
        return raw_usage["groups"]
    return []


def _any_bucket_near_threshold(groups: list[dict[str, Any]]) -> bool:
    for g in groups:
        for b in g.get("buckets") or []:
            val = b.get("remaining_fraction")
            if isinstance(val, (int, float)):
                soft, _ = _thresholds_for_window(str(b.get("window") or ""))
                if float(val) <= (soft + LOW_TTL_MARGIN):
                    return True
    return False


def _fetch_usage(force_refresh: bool = False) -> dict[str, Any] | None:
    now = time.time()
    if not force_refresh:
        cached = _read_json(CACHE_PATH)
        fetched_at = cached.get("fetched_at")
        usage = cached.get("usage")
        if isinstance(fetched_at, (int, float)) and isinstance(usage, dict):
            groups = _extract_groups(usage)
            ttl = CACHE_TTL_LOW if _any_bucket_near_threshold(groups) else CACHE_TTL_NORMAL
            if (now - float(fetched_at)) < ttl:
                return usage

    agy_bin = _find_agy_bin()
    if not agy_bin:
        return None

    env = os.environ.copy()
    extra_paths = [
        os.path.expanduser("~/.local/bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
    ]
    env["PATH"] = ":".join(extra_paths + [env.get("PATH", "")])

    try:
        proc = subprocess.run(
            [agy_bin, "usage", "--json"],
            capture_output=True,
            text=True,
            timeout=AGY_TIMEOUT_SECONDS,
            env=env,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        usage = json.loads(proc.stdout)
        if not isinstance(usage, dict):
            return None
        if usage.get("status") and usage.get("status") != "SUCCESS":
            return None
        _atomic_write_json(CACHE_PATH, {"fetched_at": now, "usage": usage})
        return usage
    except Exception:
        return None


def _classify_model_family(model_name: str) -> str:
    m = (model_name or "").strip().lower()
    if not m or m == "auto":
        return "gemini"
    if any(tok in m for tok in THIRD_PARTY_MODEL_HINTS):
        return "3p"
    if any(tok in m for tok in GEMINI_MODEL_HINTS):
        return "gemini"
    return "unknown"


def _select_target_groups(
    groups: list[dict[str, Any]], model_name: str
) -> list[dict[str, Any]]:
    family = _classify_model_family(model_name)
    if family == "unknown":
        return groups

    matched: list[dict[str, Any]] = []
    for g in groups:
        g_text = f"{g.get('name', '')} {g.get('description', '')}".lower()
        bucket_ids = " ".join(
            str(b.get("id", "")).lower() for b in (g.get("buckets") or [])
        )
        if family == "3p":
            if "claude" in g_text or "gpt" in g_text or "3p-" in bucket_ids:
                matched.append(g)
        elif family == "gemini":
            if "gemini" in g_text or "gemini-" in bucket_ids:
                matched.append(g)

    return matched if matched else groups


def _bucket_severity_key(bucket: dict[str, Any]) -> tuple[int, float]:
    """Higher tuple = more urgent. Hard stop > Soft stop > smallest headroom."""
    frac = bucket["remaining_fraction"]
    soft = bucket["soft_threshold"]
    hard = bucket["hard_threshold"]
    if frac <= hard:
        level = 2
    elif frac <= soft:
        level = 1
    else:
        level = 0
    # Negative headroom so smaller headroom sorts higher
    return (level, -(frac - soft))


def _find_most_critical_bucket(
    groups: list[dict[str, Any]], model_name: str
) -> dict[str, Any] | None:
    target_groups = _select_target_groups(groups, model_name)
    best: dict[str, Any] | None = None

    for g in target_groups:
        g_name = str(g.get("name") or "Unknown Group")
        for b in g.get("buckets") or []:
            frac = b.get("remaining_fraction")
            if not isinstance(frac, (int, float)):
                continue
            window = str(b.get("window") or "")
            soft, hard = _thresholds_for_window(window)
            candidate = {
                "group_name": g_name,
                "bucket_id": str(b.get("id") or "unknown"),
                "bucket_name": str(b.get("name") or window or "Quota"),
                "window": window,
                "remaining_fraction": float(frac),
                "soft_threshold": soft,
                "hard_threshold": hard,
                "reset_time": str(b.get("reset_time") or ""),
                "description": str(b.get("description") or ""),
            }
            if best is None or _bucket_severity_key(candidate) > _bucket_severity_key(best):
                best = candidate
    return best


def _conv_state_path(conv_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", conv_id or "default")[:128]
    return os.path.join(STATE_DIR, f"state_{safe}.json")


def _handoff_target_path(payload: dict[str, Any]) -> str:
    ws_paths = payload.get("workspacePaths")
    if isinstance(ws_paths, list) and ws_paths and isinstance(ws_paths[0], str) and ws_paths[0].strip():
        return os.path.join(ws_paths[0].strip(), "HANDOFF.md")
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    conv_id = str(payload.get("conversationId") or "session")
    short_id = re.sub(r"[^A-Za-z0-9]+", "", conv_id)[:8] or "session"
    return os.path.expanduser(f"~/.gemini/handoffs/{today}-{short_id}.md")


def _format_pct(frac: float) -> str:
    return f"{frac * 100:.1f}%"


def _build_hard_stop_result(bucket: dict[str, Any]) -> dict[str, Any]:
    pct = _format_pct(bucket["remaining_fraction"])
    hard_pct = int(round(bucket["hard_threshold"] * 100))
    reset = bucket["reset_time"] or "unknown"
    msg = (
        f"⛔ Usage Handoff Guard: {bucket['group_name']} ({bucket['bucket_name']}) "
        f"is down to {pct} (<= {hard_pct}% hard-stop threshold). Execution was paused "
        f"to preserve your remaining quota.\n"
        f"Reset time: {reset}\n"
        f"Wait for reset, switch to another model group, or set "
        f"\"enabled\": false under \"usage-handoff\" in ~/.gemini/config/hooks.json."
    )
    return {
        "injectSteps": [
            {
                "errorMessage": {
                    "userMessage": msg,
                }
            }
        ],
        "terminationBehavior": "terminate",
    }


def _build_soft_stop_result(
    bucket: dict[str, Any], handoff_path: str
) -> dict[str, Any]:
    pct = _format_pct(bucket["remaining_fraction"])
    soft_pct = int(round(bucket["soft_threshold"] * 100))
    reset = bucket["reset_time"] or "unknown"
    reset_note = f" (resets {reset})" if bucket["reset_time"] else ""
    user_banner = (
        f"⚠️ **Usage Handoff Guard**: `{bucket['group_name']}` "
        f"`{bucket['bucket_name']}` is at **{pct}** (≤ {soft_pct}% threshold)"
        f"{reset_note}. Instructed the agent to stop new work and write handoff notes "
        f"to `{handoff_path}`."
    )
    sys_msg = (
        f"[USAGE_HANDOFF_SOFT_STOP] Remaining quota for {bucket['group_name']} "
        f"({bucket['bucket_name']}) is {pct} (threshold: <= {soft_pct}%, "
        f"reset_time: {reset}).\n"
        f"IMMEDIATE ACTION REQUIRED:\n"
        f"1. STOP starting any new work or large edits immediately.\n"
        f"2. Write a concise, complete session handoff note to `{handoff_path}` "
        f"(following the `usage-handoff` skill format: Current Goal, Completed, "
        f"In Progress & Remaining Tasks, Key Decisions, Modified/Relevant Files, "
        f"Next Session First Step, Known Risks/Blockers).\n"
        f"3. Report the remaining quota, reset time, and a clickable link to "
        f"`{handoff_path}` to the user, then END this turn immediately."
    )
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": sys_msg,
                    "metadata": {
                        "user_markdown": user_banner,
                    },
                }
            }
        ]
    }


def evaluate(
    payload: dict[str, Any],
    simulated_fraction: float | None = None,
    simulated_window: str = "weekly",
    force_refresh: bool = False,
) -> dict[str, Any]:
    if simulated_fraction is not None:
        soft, hard = _thresholds_for_window(simulated_window)
        bucket = {
            "group_name": "Gemini Models (Simulated)",
            "bucket_id": f"simulated-{simulated_window}",
            "bucket_name": (
                "Five Hour Limit Remaining"
                if simulated_window == "5h"
                else "Weekly Limit Remaining"
            ),
            "window": simulated_window,
            "remaining_fraction": float(simulated_fraction),
            "soft_threshold": soft,
            "hard_threshold": hard,
            "reset_time": "2026-12-22T11:03:22Z",
            "description": "Simulated quota check",
        }
    else:
        usage = _fetch_usage(force_refresh=force_refresh)
        if not usage:
            return {}
        groups = _extract_groups(usage)
        if not groups:
            return {}
        model_name = str(payload.get("modelName") or "")
        bucket = _find_most_critical_bucket(groups, model_name)
        if not bucket:
            return {}

    frac = bucket["remaining_fraction"]
    soft = bucket["soft_threshold"]
    hard = bucket["hard_threshold"]
    conv_id = str(payload.get("conversationId") or "default")
    state_path = _conv_state_path(conv_id)
    state = _read_json(state_path)
    bucket_key = f"{bucket['bucket_id']}@{bucket['reset_time']}"

    # Clear previous debounce record if quota recovered above soft + margin
    if frac > (soft + RECOVERY_MARGIN):
        if state:
            try:
                os.remove(state_path)
            except FileNotFoundError:
                pass
        return {}

    # Tier 2: Hard stop - always block until quota resets or hook disabled
    if frac <= hard:
        return _build_hard_stop_result(bucket)

    # Tier 1: Soft stop - fire once per (conversationId, bucket_id, reset_time)
    if frac <= soft:
        if simulated_fraction is None and state.get("soft_notified_key") == bucket_key:
            return {}
        if simulated_fraction is None:
            _atomic_write_json(
                state_path,
                {
                    "soft_notified_key": bucket_key,
                    "notified_at": time.time(),
                    "remaining_fraction": frac,
                },
            )
        handoff_path = _handoff_target_path(payload)
        return _build_soft_stop_result(bucket, handoff_path)

    return {}


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "--check":
        usage = _fetch_usage(force_refresh=True)
        if not usage:
            print("ERROR: Unable to run `agy usage --json` (agy not found or not signed in).")
            sys.exit(1)
        groups = _extract_groups(usage)
        model_name = sys.argv[2] if len(sys.argv) >= 3 else "auto"
        critical = _find_most_critical_bucket(groups, model_name)
        print(json.dumps({
            "agy_bin": _find_agy_bin(),
            "model_name": model_name,
            "window_thresholds": {
                k: {"soft": v[0], "hard": v[1]} for k, v in WINDOW_THRESHOLDS.items()
            },
            "most_critical_bucket": critical,
        }, indent=2, ensure_ascii=False))
        return

    if len(sys.argv) >= 3 and sys.argv[1] == "--simulate":
        sim_frac = float(sys.argv[2])
        sim_window = sys.argv[3] if len(sys.argv) >= 4 else "weekly"
        sample_payload = {
            "conversationId": "sim-test",
            "workspacePaths": [os.getcwd()],
            "modelName": "gemini-4-neon",
        }
        result = evaluate(
            sample_payload,
            simulated_fraction=sim_frac,
            simulated_window=sim_window,
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return

    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
    except Exception:
        payload = {}

    try:
        result = evaluate(payload)
    except Exception:
        result = {}

    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
