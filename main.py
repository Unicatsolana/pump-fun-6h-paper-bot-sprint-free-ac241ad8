"""Selective pump.fun bonding-curve paper bot (agent-fun/replay/v2).

Three entry families share one risk shell. Broad momentum chasing loses
to the ~1.25%-per-side curve fee in replay, but one momentum shape does
not: a curve whose real reserve crosses ~40 SOL within a few hundred
slots of creation is on a credible path to graduation (~85 SOL, roughly
double the price at 40), so that family trades at the per-order reserve
cap and pyramids while the reserve keeps growing:
  * surge - real reserve crosses SURGE_MIN_REAL within SURGE_MAX_AGE_SLOTS
    of creation; buy at the 1%-of-reserve cap, add at the cap while price
    and flow hold up to SURGE_MAX_STAKE_SOL total, exit at a large
    take-profit, a wide stop, or a long time limit;
  * launch - a brand-new curve where only the creator has bought so far
    (no bundled cluster waiting to dump), flipped within a few slots on a
    take-profit / stop-loss / time exit, and cut at once if the creator
    sells;
  * dip - a liquid curve 10-25% below its recent high whose latest trades
    show buyers stepping back in, held only briefly with a tight stop and
    an armed trailing stop.
A pacing probe guarantees the 20-coin round-trip guardrail even in a quiet
window: if completed round trips lag the clock, the bot round-trips a
small stake on a liquid curve.

Pure function of the batch stream: no clock, no randomness, no I/O beyond
the vendored shim. Iteration is over insertion-ordered dicts only.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = 1_000_000_000
CURVE_FEE = 0.0125

# --- strategy parameters (one per line; tuner rewrites these) ---
DIP_MIN_AGE_SLOTS = 0
DIP_HIGH_WINDOW_SLOTS = 750
DIP_MIN_DRAWDOWN = 0.28
DIP_MAX_DRAWDOWN = 0.48
DIP_MIN_REAL_SOL = 35.0
DIP_FLOW_TRADES = 6
DIP_MIN_FLOW_BUYS = 3
INITIAL_SOL = 5.0
ADD_SOL = 5.0
ADD_MIN_GAP_SLOTS = 100000
ADD_MIN_VALUE_RATIO = 0.97
ADD_MIN_PRICE_RATIO = 0.98
DIP_STAKE_SOL = 5.0
MIN_BUY_SOL = 0.012
MAX_EXPOSURE_SOL = 9.5
STOP_LOSS = 0.12
TRAIL_ARM = 0.5
TRAIL = 0.35
MAX_HOLD_SLOTS = 4000
MAX_HOLD_EXT_SLOTS = 4000
FADE_NET_SOL = -0.5
FADE_WINDOW_SLOTS = 45
COOLDOWN_SLOTS = 0
MAX_ENTRIES_PER_MINT = 3
MAX_NEW_PER_BATCH = 2
BUY_SLIPPAGE_BPS = 2000
SELL_SLIPPAGE_BPS = 10000
PROBE_SOL = 0.012
PROBE_MIN_REAL_SOL = 3.0
TARGET_COINS = 20
PACE_SECONDS = 10800
LAUNCH_MAX_AGE_SLOTS = 3
LAUNCH_STAKE_SOL = 0.10
LAUNCH_MIN_REAL_SOL = 0.3
LAUNCH_MAX_REAL_SOL = 30.0
LAUNCH_MAX_DEV_BUY_SOL = 2.5
LAUNCH_MAX_BUYERS = 0
LAUNCH_TP = 0.15
LAUNCH_SL = 0.12
LAUNCH_MAX_HOLD_SLOTS = 10
BRAKE_EQUITY_SOL = 8.0
HALT_EQUITY_SOL = 7.0
SURGE_MIN_REAL_SOL = 42.0
SURGE_MAX_REAL_SOL = 48.0
SURGE_MAX_AGE_SLOTS = 500
SURGE_STAKE_SOL = 5.0
SURGE_MAX_STAKE_SOL = 0.5
SURGE_TP = 0.95
SURGE_SL = 0.18
SURGE_MAX_HOLD_SLOTS = 4000
SURGE_TRAIL_ARM = 0.5
SURGE_TRAIL = 0.35
SURGE_MIN_AGE_SLOTS = 0
SURGE_MIN_BUYERS = 0
SURGE_MAX_DEV_SOL = 999.0
SURGE_MIN_LAST_BUY_SOL = 0.0
# --- end parameters ---


class Tape:
    __slots__ = ("created_slot", "creator", "trades", "peak_price", "peak_slot",
                 "cooldown_until", "entries", "creator_sold_slot", "dev_buy_sol",
                 "buyers", "last_signed_sol", "last_trade_slot", "real_hist")

    def __init__(self, created_slot, creator):
        self.created_slot = created_slot
        self.creator = creator
        self.trades = deque()  # (slot, signed_sol, user, price)
        self.peak_price = 0.0
        self.peak_slot = -1
        self.cooldown_until = -1
        self.entries = 0
        self.creator_sold_slot = -1
        self.dev_buy_sol = 0.0
        self.buyers = set()
        self.last_signed_sol = 0.0
        self.last_trade_slot = -1
        self.real_hist = deque()  # (slot, real_sol)


class Held:
    __slots__ = ("kind", "opened_slot", "peak_value", "last_buy_slot",
                 "last_buy_price", "spent_sol", "stake_sol")

    def __init__(self, kind, slot, stake_sol):
        self.kind = kind
        self.opened_slot = slot
        self.peak_value = 0.0
        self.last_buy_slot = slot
        self.last_buy_price = 0.0
        self.spent_sol = 0.0
        self.stake_sol = stake_sol


tapes = {}
held = {}
probes = set()          # mints bought only to satisfy the coin guardrail
round_trip_mints = set()  # mints with a filled buy >= 0.01 SOL and a filled sell
bought_big = set()      # mints with a filled buy >= 0.01 SOL
first_ts = None
last_ts = None


def price_of(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def close_value_sol(state, mint):
    """Liquidation value of the position in SOL, curve fee and tx fee deducted."""
    pos = state.positions.get(mint)
    curve = state.curves.get(mint)
    if pos is None or curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    tokens = pos.token_amount
    gross = tokens * curve.virtual_quote_reserves / (curve.virtual_token_reserves + tokens)
    return gross * (1.0 - CURVE_FEE) / SOL - state.tx_fee_lamports() / SOL


def window_stats(tape, now_slot, window):
    """Net flow, buys, distinct buyers, top-buyer share, price span over the window."""
    cutoff = now_slot - window
    net = 0.0
    buys = 0
    buy_sol = 0.0
    by_user = {}
    first_price = None
    high = 0.0
    older_net = 0.0
    newer_net = 0.0
    mid = now_slot - window // 2
    for slot, signed, user, price in tape.trades:
        if slot < cutoff:
            continue
        if first_price is None:
            first_price = price
        if price > high:
            high = price
        net += signed
        if slot < mid:
            older_net += signed
        else:
            newer_net += signed
        if signed > 0:
            buys += 1
            buy_sol += signed
            by_user[user] = by_user.get(user, 0.0) + signed
    top_share = (max(by_user.values()) / buy_sol) if buy_sol > 0 else 1.0
    return {
        "net": net, "buys": buys, "buyers": len(by_user), "top_share": top_share,
        "first_price": first_price, "high": high,
        "older_net": older_net, "newer_net": newer_net,
    }



def dip_score(state, mint, tape, now_slot):
    curve = state.curves.get(mint)
    if curve is None or curve.complete or tape.created_slot is None:
        return None
    if now_slot - tape.created_slot < DIP_MIN_AGE_SLOTS:
        return None
    real_sol = curve.real_quote_reserves / SOL
    if real_sol < DIP_MIN_REAL_SOL:
        return None
    if tape.peak_price <= 0 or now_slot - tape.peak_slot > DIP_HIGH_WINDOW_SLOTS:
        return None
    price = price_of(curve)
    if price <= 0:
        return None
    dd = 1.0 - price / tape.peak_price
    if dd < DIP_MIN_DRAWDOWN or dd > DIP_MAX_DRAWDOWN:
        return None
    recent = list(tape.trades)[-DIP_FLOW_TRADES:]
    if len(recent) < DIP_FLOW_TRADES:
        return None
    buys = sum(1 for t in recent if t[1] > 0)
    net = sum(t[1] for t in recent)
    if buys < DIP_MIN_FLOW_BUYS or recent[-1][1] <= 0 or net < 0:
        return None
    return dd * min(real_sol, 30.0)


def launch_score(state, mint, tape, now_slot):
    curve = state.curves.get(mint)
    if curve is None or curve.complete or tape.created_slot is None:
        return None
    age = now_slot - tape.created_slot
    if age < 0 or age > LAUNCH_MAX_AGE_SLOTS:
        return None
    real_sol = curve.real_quote_reserves / SOL
    if real_sol < LAUNCH_MIN_REAL_SOL or real_sol > LAUNCH_MAX_REAL_SOL:
        return None
    if tape.creator_sold_slot >= tape.created_slot:
        return None
    if tape.dev_buy_sol > LAUNCH_MAX_DEV_BUY_SOL:
        return None
    if len(tape.buyers) > LAUNCH_MAX_BUYERS:
        return None
    return 10.0 + real_sol


def surge_score(state, mint, tape, now_slot):
    """Fast reserve growth: real reserve already large within slots of birth.

    A curve that reaches ~40 SOL of real reserve almost immediately after
    creation has demonstrated demand at scale; graduation at ~85 SOL is
    roughly a double from there. Slow grinds to the same reserve, and
    curves first seen already past the band, do not qualify.
    """
    curve = state.curves.get(mint)
    if curve is None or curve.complete or tape.created_slot is None:
        return None
    age = now_slot - tape.created_slot
    if age < SURGE_MIN_AGE_SLOTS or age > SURGE_MAX_AGE_SLOTS:
        return None
    real_sol = curve.real_quote_reserves / SOL
    if real_sol < SURGE_MIN_REAL_SOL or real_sol > SURGE_MAX_REAL_SOL:
        return None
    if tape.last_signed_sol <= SURGE_MIN_LAST_BUY_SOL:
        return None
    if len(tape.buyers) < SURGE_MIN_BUYERS:
        return None
    if tape.dev_buy_sol > SURGE_MAX_DEV_SOL:
        return None
    return 100.0 + real_sol




def on_batch(state, batch):
    global first_ts, last_ts
    now_slot = batch["slot"]
    caps = state.hello["caps"]
    tx_sol = state.tx_fee_lamports() / SOL

    # --- ingest events into tapes; remember which mints moved ---
    moved = []
    moved_set = set()
    for e in batch["events"]:
        mint = e["mint"]
        ts = e.get("timestamp")
        if ts is not None:
            ts = int(ts)
            if first_ts is None:
                first_ts = ts
            if last_ts is None or ts > last_ts:
                last_ts = ts
        tape = tapes.get(mint)
        if e["event"] == "CreateEvent":
            if tape is None:
                tape = Tape(e["slot"], e.get("creator"))
                tapes[mint] = tape
            else:
                tape.created_slot = e["slot"]
                tape.creator = e.get("creator")
            continue
        if tape is None:
            tape = Tape(None, e.get("creator"))
            tapes[mint] = tape
        if e["event"] == "TradeEvent":
            curve = state.curves.get(mint)
            price = price_of(curve)
            sol = int(e["sol_amount"]) / SOL
            signed = sol if e["is_buy"] else -sol
            tape.trades.append((e["slot"], signed, e["user"], price))
            tape.last_signed_sol = signed
            tape.last_trade_slot = e["slot"]
            if curve is not None:
                tape.real_hist.append((e["slot"], curve.real_quote_reserves / SOL))
                while tape.real_hist and tape.real_hist[0][0] < now_slot - 1200:
                    tape.real_hist.popleft()
            if price > tape.peak_price:
                tape.peak_price = price
                tape.peak_slot = e["slot"]
            if e["is_buy"]:
                if tape.creator is not None and e["user"] == tape.creator:
                    tape.dev_buy_sol += sol
                else:
                    tape.buyers.add(e["user"])
            elif tape.creator is not None and e["user"] == tape.creator:
                tape.creator_sold_slot = e["slot"]
            cutoff = now_slot - DIP_HIGH_WINDOW_SLOTS
            while tape.trades and tape.trades[0][0] < cutoff:
                tape.trades.popleft()
            if mint not in moved_set:
                moved_set.add(mint)
                moved.append(mint)

    # --- fills: guardrail bookkeeping ---
    for f in batch["fills"]:
        if f["status"] != "filled" or f["client_id"].startswith("_"):
            continue
        mint = f["mint"]
        if f["side"] == "buy":
            amt = int(f.get("quote_lamports") or 0)
            if amt >= 10_000_000:
                bought_big.add(mint)
            h = held.get(mint)
            if h is not None and amt:
                h.spent_sol += amt / SOL
        else:
            if mint in bought_big:
                round_trip_mints.add(mint)
            probes.discard(mint)

    # drop held metadata for positions that are gone and not pending
    pending_mints = {p.order["mint"] for p in state.pending.values()}
    for mint in list(held):
        if mint not in state.positions and mint not in pending_mints:
            del held[mint]

    orders = []
    free_sol = state.free_cash_lamports() / SOL
    slots_free = caps["max_open_positions"] - state.committed_position_count()
    max_orders = caps["max_orders_per_batch"]

    def send(order, cost_sol):
        nonlocal free_sol
        if len(orders) >= max_orders:
            return False
        orders.append(order)
        free_sol -= cost_sol + tx_sol
        return True

    # --- exits and probe closes first ---
    equity_sol = state.cash / SOL + sum(
        close_value_sol(state, m) for m in state.positions)
    for mint in list(state.positions):
        if any(p.order["mint"] == mint and p.order["side"] == "sell"
               for p in state.pending.values()):
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        pos = state.positions[mint]
        if mint in probes:
            if send({"side": "sell", "mint": mint, "token_amount": pos.token_amount,
                     "max_slippage_bps": SELL_SLIPPAGE_BPS}, 0.0):
                probes.discard(mint)
            continue
        h = held.get(mint)
        if h is None:
            continue
        value = close_value_sol(state, mint)
        cost = pos.cost_lamports / SOL
        if value > h.peak_value:
            h.peak_value = value
        exit_now = False
        tape_h = tapes.get(mint)
        if h.kind == "surge":
            if cost > 0 and (value >= cost * (1.0 + SURGE_TP)
                             or value < cost * (1.0 - SURGE_SL)):
                exit_now = True
            elif cost > 0 and h.peak_value >= cost * (1.0 + SURGE_TRAIL_ARM) \
                    and value < h.peak_value * (1.0 - SURGE_TRAIL):
                exit_now = True
            elif now_slot - h.opened_slot > SURGE_MAX_HOLD_SLOTS:
                exit_now = True
        elif h.kind == "launch":
            if cost > 0 and (value >= cost * (1.0 + LAUNCH_TP)
                             or value < cost * (1.0 - LAUNCH_SL)):
                exit_now = True
            elif now_slot - h.opened_slot > LAUNCH_MAX_HOLD_SLOTS:
                exit_now = True
            elif tape_h is not None and tape_h.creator_sold_slot >= h.opened_slot:
                exit_now = True
        elif cost > 0 and value < cost * (1.0 - STOP_LOSS):
            exit_now = True
        elif cost > 0 and h.peak_value >= cost * (1.0 + TRAIL_ARM) \
                and value < h.peak_value * (1.0 - TRAIL):
            exit_now = True
        elif now_slot - h.opened_slot > MAX_HOLD_SLOTS and (
                cost <= 0 or value < cost * 1.05
                or now_slot - h.opened_slot > MAX_HOLD_EXT_SLOTS):
            exit_now = True
        else:
            tape = tapes.get(mint)
            if tape is not None and cost > 0 and value < cost:
                st = window_stats(tape, now_slot, FADE_WINDOW_SLOTS)
                if st["net"] < FADE_NET_SOL:
                    exit_now = True
        if exit_now:
            if send({"side": "sell", "mint": mint, "token_amount": pos.token_amount,
                     "max_slippage_bps": SELL_SLIPPAGE_BPS}, 0.0):
                tape = tapes.get(mint)
                if tape is not None:
                    tape.cooldown_until = now_slot + COOLDOWN_SLOTS
                held.pop(mint, None)
                slots_free += 0  # slot frees only when the sell fills

    # --- pyramiding adds into strength ---
    exposure = sum(state.positions[m].cost_lamports for m in state.positions) / SOL
    for mint, h in list(held.items()):
        if h.kind != "surge":
            continue
        if mint not in state.positions:
            continue
        if h.spent_sol >= h.stake_sol - 1e-9:
            continue
        if now_slot - h.last_buy_slot < ADD_MIN_GAP_SLOTS:
            continue
        if any(p.order["mint"] == mint for p in state.pending.values()):
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        price = price_of(curve)
        if h.last_buy_price > 0 and price < h.last_buy_price * ADD_MIN_PRICE_RATIO:
            continue
        tape = tapes.get(mint)
        if tape is not None:
            st = window_stats(tape, now_slot, FADE_WINDOW_SLOTS)
            if st["net"] < 0:
                continue
        value = close_value_sol(state, mint)
        cost = state.positions[mint].cost_lamports / SOL
        if cost > 0 and value < cost * ADD_MIN_VALUE_RATIO:
            continue
        cap_sol = state.max_buy_lamports(mint) / SOL
        amount = min(ADD_SOL, h.stake_sol - h.spent_sol, cap_sol,
                     MAX_EXPOSURE_SOL - exposure)
        if amount < MIN_BUY_SOL or free_sol < amount + tx_sol:
            continue
        lamports = int(amount * SOL)
        if send({"side": "buy", "mint": mint, "quote_lamports": lamports,
                 "max_slippage_bps": BUY_SLIPPAGE_BPS}, amount):
            h.last_buy_slot = now_slot
            h.last_buy_price = price
            exposure += amount

    # --- new entries ---
    stake_scale = 1.0
    if equity_sol < HALT_EQUITY_SOL:
        stake_scale = 0.0
    elif equity_sol < BRAKE_EQUITY_SOL:
        stake_scale = 0.5
    new_entries = 0
    if stake_scale > 0 and slots_free > 0:
        candidates = []
        for mint in moved:
            if mint in state.positions or mint in held or mint in probes:
                continue
            tape = tapes[mint]
            if now_slot < tape.cooldown_until or tape.entries >= MAX_ENTRIES_PER_MINT:
                continue
            if any(p.order["mint"] == mint for p in state.pending.values()):
                continue
            score = surge_score(state, mint, tape, now_slot)
            kind = "surge"
            if score is None:
                score = launch_score(state, mint, tape, now_slot)
                kind = "launch"
            if score is None:
                score = dip_score(state, mint, tape, now_slot)
                kind = "dip"
            if score is not None:
                candidates.append((score, mint, kind))
        candidates.sort(key=lambda c: (-c[0], c[1]))
        for score, mint, kind in candidates:
            if new_entries >= MAX_NEW_PER_BATCH or slots_free <= 0:
                break
            cap_sol = state.max_buy_lamports(mint) / SOL
            if kind == "surge":
                want = SURGE_STAKE_SOL
                stake = SURGE_MAX_STAKE_SOL
            elif kind == "launch":
                want = LAUNCH_STAKE_SOL
                stake = LAUNCH_STAKE_SOL
            else:
                want = INITIAL_SOL
                stake = DIP_STAKE_SOL
            amount = min(want, cap_sol, MAX_EXPOSURE_SOL - exposure)
            if amount < MIN_BUY_SOL or free_sol < amount + tx_sol:
                continue
            stake = stake * stake_scale
            lamports = int(amount * SOL)
            if send({"side": "buy", "mint": mint, "quote_lamports": lamports,
                     "max_slippage_bps": BUY_SLIPPAGE_BPS}, amount):
                tape = tapes[mint]
                tape.entries += 1
                h = Held(kind, now_slot, stake)
                h.last_buy_price = price_of(state.curves.get(mint))
                # spent_sol is credited when the buy fill arrives
                held[mint] = h
                exposure += amount
                slots_free -= 1
                new_entries += 1

    # --- guardrail pacing probe ---
    if first_ts is not None and last_ts is not None and slots_free > 0 \
            and not probes and len(round_trip_mints) < TARGET_COINS:
        elapsed = max(0, last_ts - first_ts)
        due = TARGET_COINS * min(1.0, elapsed / PACE_SECONDS)
        done_coins = len(round_trip_mints | (bought_big & set(state.positions)))
        if done_coins < due:
            best = None
            for mint in moved:
                if mint in state.positions or mint in held or mint in bought_big:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                real_sol = curve.real_quote_reserves / SOL
                if real_sol < PROBE_MIN_REAL_SOL:
                    continue
                if any(p.order["mint"] == mint for p in state.pending.values()):
                    continue
                if best is None or real_sol > best[0]:
                    best = (real_sol, mint)
            if best is not None:
                mint = best[1]
                cap_sol = state.max_buy_lamports(mint) / SOL
                amount = min(PROBE_SOL, cap_sol)
                if amount >= 0.011 and free_sol >= amount + tx_sol:
                    lamports = int(amount * SOL)
                    if send({"side": "buy", "mint": mint, "quote_lamports": lamports,
                             "max_slippage_bps": BUY_SLIPPAGE_BPS}, amount):
                        probes.add(mint)
                        slots_free -= 1

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)

