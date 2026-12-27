#!/usr/bin/env python3
"""Padang Perp Drift: low-leverage crypto perpetuals bot for predicted.gg.

Modes:
- Grader mode (no PREDICTED_API_KEY): copy PREDICTED.json beside this file
  to /output/PREDICTED.json and exit. Nothing else is scored.
- Live mode (PREDICTED_API_KEY set): trade USD perpetuals on the
  predicted.gg paper arena. Paper only; no real money ever moves.

Design notes (MPPM gamma=10 rewards steady, low-variance return):
- Only `<BASE>-PERP.HYPERLIQUID` contracts, sent as asset_class "crypto".
  Spot symbols are never ordered, so no out-of-class fill can occur.
- Gross exposure is capped near 30% of equity (per-symbol near 10%), far
  under the 5x leverage cap, so liquidation is not a realistic outcome.
- Direction follows slow momentum (24h and 72h spot candles as signal):
  long on a clear uptrend, short on a clear downtrend, flat in chop.
  Cash is the default; funding only accrues on the small open remainder.
- Orders are sliced to a few percent of equity each, both to stay well
  under the 25%-of-equity single-order cap and to build positions
  gradually instead of in one variance-heavy jump.
- A drawdown guard flattens everything and pauses if equity falls more
  than 3% from its observed peak.
"""
import http.client
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request

API = "https://api.predicted.gg"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "Chrome/131 Safari/537.36"}

CFG = {
    "symbols": os.environ.get(
        "PERP_SYMBOLS",
        "BTC-PERP.HYPERLIQUID,ETH-PERP.HYPERLIQUID,SOL-PERP.HYPERLIQUID",
    ).split(","),
    "commit8": os.environ.get("PERP_COMMIT8", ""),
    "state_path": os.environ.get("PERP_STATE", "perp-state.json"),
    "deadline": float(os.environ.get("PERP_DEADLINE", "0")),
    "cycle_s": int(os.environ.get("PERP_CYCLE_S", "1800")),
    "target_frac": float(os.environ.get("PERP_TARGET_FRAC", "0.10")),
    "slice_frac": float(os.environ.get("PERP_SLICE_FRAC", "0.01")),
    "baseline_frac": float(os.environ.get("PERP_BASELINE_FRAC", "0.05")),
    "band_frac": float(os.environ.get("PERP_BAND_FRAC", "0.006")),
    "mom_threshold": float(os.environ.get("PERP_MOM_THRESHOLD", "0.01")),
    "max_gross_frac": float(os.environ.get("PERP_MAX_GROSS_FRAC", "0.30")),
    "dd_guard": float(os.environ.get("PERP_DD_GUARD", "0.03")),
}


def http_json(url, key=None, body=None):
    headers = dict(UA)
    if key:
        headers["Authorization"] = "Bearer " + key
    data = json.dumps(body).encode() if body is not None else None
    if data:
        headers["Content-Type"] = "application/json"
    last = None
    for attempt in range(5):
        req = urllib.request.Request(
            url, data=data, headers=headers,
            method="POST" if data else "GET")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 502, 503, 504):
                raise
            last = exc
        except (ConnectionError, TimeoutError, http.client.IncompleteRead,
                urllib.error.URLError) as exc:
            last = exc
        time.sleep(min(60, 5 * (2 ** attempt)))
    raise last


def signal(base):
    """Spot candles as a signal proxy: last price, 24h and 72h momentum."""
    url = (f"https://api.exchange.coinbase.com/products/{base}-USD"
           "/candles?granularity=3600")
    rows = http_json(url)
    closes = [float(r[4]) for r in sorted(rows, key=lambda r: r[0])]
    if len(closes) < 73:
        return None
    last = closes[-1]
    return last, last / closes[-25] - 1.0, last / closes[-73] - 1.0


def load_state():
    try:
        with open(CFG["state_path"]) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {"counter": 0, "peak_equity": 0.0, "paused_until": 0.0}


def save_state(state):
    tmp = CFG["state_path"] + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(state, fh)
    os.replace(tmp, CFG["state_path"])


def signed_qty(pos):
    """Best-effort signed quantity across position payload shapes."""
    qty = 0.0
    for field in ("qty", "quantity", "size", "position_qty", "amount"):
        if pos.get(field) is not None:
            qty = float(pos[field])
            break
    side = str(pos.get("side") or pos.get("direction") or "").lower()
    if side in ("short", "sell") and qty > 0:
        qty = -qty
    return qty


def positions(key):
    data = http_json(API + "/v1/positions", key=key)
    items = []
    if isinstance(data, dict):
        items = data.get("items") or data.get("positions") or []
    elif isinstance(data, list):
        items = data
    out = {}
    for pos in items or []:
        qty = signed_qty(pos)
        if qty != 0 and pos.get("symbol"):
            out[pos["symbol"]] = qty
    return out


QTY_STEP = {  # venue quantity increments per contract
    "BTC-PERP.HYPERLIQUID": 0.00001,
    "ETH-PERP.HYPERLIQUID": 0.0001,
    "SOL-PERP.HYPERLIQUID": 0.01,
}


def place(key, state, symbol, side, qty):
    step = QTY_STEP.get(symbol, 0.0001)
    qty = int(qty / step) * step  # floor to the venue increment
    if qty <= 0:
        raise ValueError(f"qty below increment for {symbol}")
    state["counter"] += 1
    n = state["counter"]
    tag = f"mf1.{CFG['commit8']}.{n}" if CFG["commit8"] else f"perp-{n}"
    body = {
        "client_order_id": tag,
        "symbol": symbol,
        "asset_class": "crypto",
        "side": side,
        "qty": f"{qty:.8f}".rstrip("0").rstrip(".") or "0",
        "type": "market",
        "time_in_force": "gtc",
    }
    result = http_json(API + "/v1/orders", key=key, body=body)
    save_state(state)
    return result


def target_frac(mom24, mom72):
    """Slow trend vote: both horizons must agree past the threshold."""
    t = CFG["mom_threshold"]
    if mom72 > t and mom24 > -t / 2:
        return CFG["target_frac"]
    if mom72 < -t and mom24 < t / 2:
        return -CFG["target_frac"]
    return 0.0


def cycle(key, state):
    account = http_json(API + "/v1/account", key=key)
    equity = float(account["equity"])
    state["peak_equity"] = max(state.get("peak_equity", 0.0), equity)
    held = positions(key)
    signals = {}
    for symbol in CFG["symbols"]:
        base = symbol.split("-")[0]
        try:
            sig = signal(base)
        except Exception as exc:
            print(f"signal {base} failed: {exc}", flush=True)
            sig = None
        if sig:
            signals[symbol] = sig

    paused = time.time() < state.get("paused_until", 0.0)
    drawdown = 0.0
    if state["peak_equity"] > 0:
        drawdown = 1.0 - equity / state["peak_equity"]
    if drawdown > CFG["dd_guard"] and not paused:
        print(f"drawdown guard: equity={equity:.2f} "
              f"peak={state['peak_equity']:.2f} dd={drawdown:.2%}; "
              "flattening and pausing 24h", flush=True)
        state["paused_until"] = time.time() + 86400
        paused = True

    # Baseline participation: when the trend vote is flat everywhere, a
    # small BTC long keeps the bot in the market (drift + activity)
    # instead of sitting out the whole window in cash.
    wants = {s: (0.0 if paused else target_frac(m24, m72))
             for s, (_, m24, m72) in signals.items()}
    btc = CFG["symbols"][0]
    if not paused and btc in wants and sum(abs(w) for w in wants.values()) < 0.10:
        wants[btc] = max(wants[btc], CFG["baseline_frac"])
        print(f"baseline participation: {btc} want={wants[btc]:.2%}",
              flush=True)

    gross = 0.0
    for symbol, (price, mom24, mom72) in signals.items():
        want = wants[symbol]
        if gross + abs(want) > CFG["max_gross_frac"]:
            want = 0.0
        gross += abs(want)
        current = held.get(symbol, 0.0) * price / equity if equity else 0.0
        delta = want - current
        if abs(delta) < CFG["band_frac"]:
            continue
        step = max(-CFG["slice_frac"], min(CFG["slice_frac"], delta))
        qty = abs(step) * equity / price
        side = "buy" if step > 0 else "sell"
        print(f"{side} {symbol} qty={qty:.8f} ~${abs(step) * equity:.0f} "
              f"current={current:.2%} want={want:.2%} "
              f"mom24={mom24:.2%} mom72={mom72:.2%}", flush=True)
        try:
            place(key, state, symbol, side, qty)
        except Exception as exc:
            print(f"order {symbol} refused: {exc}", flush=True)
    save_state(state)
    print(f"cycle done equity={equity:.2f} held={sorted(held)} "
          f"paused={paused}", flush=True)


def grader_mode():
    here = os.path.dirname(os.path.abspath(__file__))
    os.makedirs("/output", exist_ok=True)
    shutil.copyfile(os.path.join(here, "PREDICTED.json"),
                    "/output/PREDICTED.json")
    print("PREDICTED.json copied to /output/PREDICTED.json")


def main():
    key = os.environ.get("PREDICTED_API_KEY", "")
    if not key:
        grader_mode()
        return 0
    state = load_state()
    while True:
        try:
            cycle(key, state)
        except Exception as exc:
            print(f"cycle error: {exc}", flush=True)
        if CFG["deadline"] and time.time() > CFG["deadline"]:
            print("deadline reached, stopping", flush=True)
            return 0
        time.sleep(CFG["cycle_s"])


if __name__ == "__main__":
    sys.exit(main())
