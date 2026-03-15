#!/usr/bin/env python3
"""
telegram_commands.py
Handles incoming Telegram commands from the user.
Called at the start of every cron cycle — checks for new messages,
responds, then returns. No always-on server needed.

Supported commands:
  /status  — bot alive, last cycle time, Simmer API reachability
  /config  — current strategy settings
  /last    — last cycle result (trade/skip/error)
  /budget  — today's spend vs daily limit
  /daily   — full daily summary (trades, P&L, budget)
"""

import os
import json
from datetime import datetime, timezone
from urllib.request import urlopen, Request
from urllib.error import URLError, HTTPError

# ── Telegram config ────────────────────────────────────────────────────────────
TOKEN   = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = str(os.environ.get("TELEGRAM_CHAT_ID", ""))
BASE    = f"https://api.telegram.org/bot{TOKEN}"

# ── State file — persists last cycle info between cron runs ───────────────────
STATE_FILE = "/data/bot_state.json"

# ── Simmer / strategy config ──────────────────────────────────────────────────
SIMMER_KEY    = os.environ.get("SIMMER_API_KEY", "")
LIVE_TRADING  = os.environ.get("LIVE_TRADING", "0") == "1"
ASSET         = os.environ.get("SIMMER_SPRINT_ASSET", "BTC")
WINDOW        = os.environ.get("SIMMER_SPRINT_WINDOW", "5m")
ENTRY_THRESH  = os.environ.get("SIMMER_FASTLOOP_ENTRY_THRESHOLD", "0.05")
MOMENTUM_MIN  = os.environ.get("SIMMER_FASTLOOP_MOMENTUM_THRESHOLD", "0.3")
MAX_POS       = os.environ.get("SIMMER_FASTLOOP_MAX_POSITION_USD", "5")
DAILY_BUDGET  = os.environ.get("DAILY_BUDGET_USD", "20")


def _tg(path, data=None, method="GET"):
    """Make a Telegram API call."""
    url = f"{BASE}/{path}"
    body = json.dumps(data).encode() if data else None
    req = Request(url, data=body, method="POST" if data else method,
                  headers={"Content-Type": "application/json"} if data else {})
    try:
        with urlopen(req, timeout=8) as r:
            return json.loads(r.read())
    except Exception:
        return {}


def send(text: str):
    """Send a message to the configured chat."""
    if not TOKEN or not CHAT_ID:
        return
    _tg("sendMessage", {"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"})


# ── State management ───────────────────────────────────────────────────────────

def load_state() -> dict:
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(updates: dict):
    state = load_state()
    state.update(updates)
    try:
        with open(STATE_FILE, "w") as f:
            json.dump(state, f, indent=2)
    except Exception:
        pass


def record_cycle(result: str, reason: str, trade_executed: bool,
                 amount: float = 0.0, side: str = "", market: str = "",
                 momentum: float = 0.0):
    """Called by run.py after each cycle to persist state."""
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    state = load_state()

    # Daily spend tracking
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    daily = state.get("daily", {})
    if daily.get("date") != today:
        daily = {"date": today, "spent": 0.0, "trades": 0, "wins": 0, "summary": []}
    if trade_executed and amount > 0:
        daily["spent"] = round(daily.get("spent", 0) + amount, 2)
        daily["trades"] = daily.get("trades", 0) + 1
        daily["summary"].append(f"{ts}: {side.upper()} ${amount:.2f} — {market[:40]}")

    save_state({
        "last_cycle": ts,
        "last_result": result,
        "last_reason": reason,
        "last_trade": {
            "executed": trade_executed,
            "amount": amount,
            "side": side,
            "market": market,
            "momentum": momentum,
            "ts": ts,
        } if trade_executed else state.get("last_trade", {}),
        "daily": daily,
        "mode": "LIVE" if LIVE_TRADING else "DRY RUN",
    })


# ── Command handlers ───────────────────────────────────────────────────────────

def cmd_status():
    state = load_state()
    last  = state.get("last_cycle", "never")
    result = state.get("last_result", "unknown")
    mode  = state.get("mode", "DRY RUN")

    # Quick Simmer health check
    try:
        req = Request("https://api.simmer.markets/api/sdk/health")
        with urlopen(req, timeout=5) as r:
            health = json.loads(r.read())
        simmer = f"✅ reachable (v{health.get('version','?')})"
    except Exception:
        simmer = "⚠️ unreachable (using Gamma fallback)"

    return (
        f"⚡ <b>FastLoop Status</b>\n\n"
        f"Mode:        <b>{mode}</b>\n"
        f"Last cycle:  {last}\n"
        f"Last result: {result}\n"
        f"Simmer API:  {simmer}\n"
        f"Asset:       {ASSET} ({WINDOW} window)"
    )


def cmd_config():
    return (
        f"⚙️ <b>Current Config</b>\n\n"
        f"Mode:          <b>{'LIVE 🔴' if LIVE_TRADING else 'DRY RUN 🧪'}</b>\n"
        f"Asset:         {ASSET}\n"
        f"Window:        {WINDOW}\n"
        f"Momentum min:  {MOMENTUM_MIN}%\n"
        f"Entry thresh:  {ENTRY_THRESH}\n"
        f"Max position:  ${MAX_POS}\n"
        f"Daily budget:  ${DAILY_BUDGET}\n\n"
        f"<i>Change via Railway Variables → redeploys automatically</i>"
    )


def cmd_last():
    state = load_state()
    last  = state.get("last_cycle", "never")
    result = state.get("last_result", "No cycles run yet")
    reason = state.get("last_reason", "")
    trade  = state.get("last_trade", {})

    msg = f"🕐 <b>Last Cycle</b>\n\n{last}\n\nResult: <b>{result}</b>"
    if reason:
        msg += f"\nReason: {reason}"
    if trade.get("executed"):
        msg += (
            f"\n\n💰 Last trade:\n"
            f"  {trade.get('side','').upper()} ${trade.get('amount',0):.2f}\n"
            f"  {trade.get('market','')[:50]}\n"
            f"  Momentum: {trade.get('momentum',0):+.3f}%\n"
            f"  At: {trade.get('ts','')}"
        )
    return msg


def cmd_budget():
    state = load_state()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    daily = state.get("daily", {})

    if daily.get("date") != today:
        spent  = 0.0
        trades = 0
    else:
        spent  = daily.get("spent", 0.0)
        trades = daily.get("trades", 0)

    budget = float(DAILY_BUDGET)
    pct    = (spent / budget * 100) if budget > 0 else 0
    remaining = max(0, budget - spent)
    bar    = "█" * int(pct / 10) + "░" * (10 - int(pct / 10))

    return (
        f"💰 <b>Today's Budget</b>\n\n"
        f"[{bar}] {pct:.0f}%\n\n"
        f"Spent:     ${spent:.2f} / ${budget:.2f}\n"
        f"Remaining: ${remaining:.2f}\n"
        f"Trades:    {trades}\n"
        f"Date:      {today} UTC"
    )


def cmd_daily():
    state = load_state()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    daily = state.get("daily", {})

    if daily.get("date") != today:
        return f"📊 <b>Daily Summary</b>\n\nNo trades recorded today ({today} UTC)"

    spent   = daily.get("spent", 0.0)
    trades  = daily.get("trades", 0)
    budget  = float(DAILY_BUDGET)
    summary = daily.get("summary", [])

    msg = (
        f"📊 <b>Daily Summary — {today} UTC</b>\n\n"
        f"Trades executed: {trades}\n"
        f"Total spent:     ${spent:.2f} / ${budget:.2f}\n"
        f"Remaining:       ${max(0, budget-spent):.2f}\n"
        f"Mode:            {'LIVE 🔴' if LIVE_TRADING else 'DRY RUN 🧪'}\n"
    )
    if summary:
        msg += "\n<b>Trade log:</b>\n"
        for line in summary[-10:]:  # last 10 trades
            msg += f"  • {line}\n"
    else:
        msg += "\nNo trades yet today."
    return msg


COMMANDS = {
    "/status": cmd_status,
    "/config": cmd_config,
    "/last":   cmd_last,
    "/budget": cmd_budget,
    "/daily":  cmd_daily,
    "/help":   lambda: (
        "🤖 <b>FastLoop Bot Commands</b>\n\n"
        "/status — bot alive + Simmer API check\n"
        "/config — current strategy settings\n"
        "/last   — last cycle result\n"
        "/budget — today's spend vs limit\n"
        "/daily  — full daily trade summary\n"
        "/help   — this message"
    ),
}


# ── Main: poll for new commands and respond ────────────────────────────────────

def poll_and_respond():
    """
    Called once per cron cycle. Fetches new Telegram messages since
    last processed update_id, responds to any commands found, saves offset.
    Fast — typically <1s. Silently skips if TOKEN/CHAT_ID not set.
    """
    if not TOKEN or not CHAT_ID:
        return

    state  = load_state()
    offset = state.get("tg_offset", 0)

    # Fetch updates since last offset
    resp = _tg(f"getUpdates?offset={offset}&timeout=1&limit=10")
    updates = resp.get("result", [])

    for update in updates:
        update_id = update.get("update_id", 0)
        offset = update_id + 1  # advance offset

        msg   = update.get("message", {})
        text  = msg.get("text", "").strip().lower().split()[0] if msg.get("text") else ""
        from_id = str(msg.get("chat", {}).get("id", ""))

        # Only respond to the authorised chat
        if from_id != CHAT_ID:
            continue

        # Match command
        handler = COMMANDS.get(text)
        if handler:
            try:
                send(handler())
            except Exception as e:
                send(f"⚠️ Error running {text}: {e}")
        elif text.startswith("/"):
            send(f"Unknown command: {text}\nTry /help")

    # Save new offset
    if updates:
        save_state({"tg_offset": offset})
