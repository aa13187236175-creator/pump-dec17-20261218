"""Pump.fun 6H Paper Sprint bot (paper money only, replay protocol v2).

Idea: most fresh pump.fun coins die, so this bot waits for proof of
demand before risking a clip, then rides with a trailing stop.
Entry needs all of: real quote reserves between 8 and 60 SOL (real
buyers in, graduation not yet close), at least 20 trades, and both
price and real reserves higher than ~25 slots ago (fresh money still
arriving, not a stale spike). Stake is min(0.5 SOL, the size cap).
Exits: hard stop at -40% of cost, take profit at +110%, a trailing
stop 35% below the best value seen once in profit, and a stale cut
after 4000 slots without progress so slots recycle. Slippage cap
1200 bps. Deterministic: no clock, no randomness.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL
STAKE = SOL * 45 // 100  # 0.45 SOL: a touch smaller, more coins can be tried
MIN_REAL = 8 * SOL
MAX_REAL = 60 * SOL
MIN_TRADES = 20
TAKE_PROFIT = 2.10
STOP_LOSS = 0.60
TRAIL = 0.65          # sell if value falls to 65% of its peak
SLIPPAGE_BPS = 1200
history = {}          # mint -> [(slot, price, real_reserves)]
bought = set()
entry_slot = {}
peak_ratio = {}


def spot(curve):
    if curve.virtual_token_reserves <= 0:
        return None
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def older(mint, lag=25):
    hist = history.get(mint, [])
    if not hist:
        return None
    cutoff = hist[-1][0] - lag
    past = [h for h in hist if h[0] <= cutoff]
    return past[-1] if past else None


def on_batch(state, batch):
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    orders = []
    for event in batch["events"]:
        curve = state.curves.get(event["mint"])
        if curve is None:
            continue
        p = spot(curve)
        if p:
            hist = history.setdefault(event["mint"], [])
            hist.append((state.slot, p, curve.real_quote_reserves))
            if len(hist) > 80:
                del hist[:-80]
    # Exits before entries, so freed slots can be reused this batch.
    for mint in sorted(state.positions):
        pos = state.positions[mint]
        curve = state.curves.get(mint)
        if curve is None or curve.complete or pos.cost_lamports <= 0:
            continue
        p = spot(curve)
        if not p:
            continue
        ratio = pos.token_amount * p / pos.cost_lamports
        peak_ratio[mint] = max(peak_ratio.get(mint, ratio), ratio)
        age = state.slot - entry_slot.get(mint, state.slot)
        trailing = peak_ratio[mint] > 1.25 and ratio < peak_ratio[mint] * TRAIL
        stale = age > 4000 and ratio < 1.08
        if ratio >= TAKE_PROFIT or ratio <= STOP_LOSS or trailing or stale:
            if len(orders) < caps["max_orders_per_batch"]:
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": pos.token_amount,
                               "max_slippage_bps": SLIPPAGE_BPS})
    free = state.free_cash_lamports()
    slots = caps["max_open_positions"] - state.committed_position_count()
    ranked = []
    for mint, curve in state.curves.items():
        if mint in bought or curve.complete or mint in state.positions:
            continue
        if not MIN_REAL <= curve.real_quote_reserves <= MAX_REAL:
            continue
        if curve.trades < MIN_TRADES:
            continue
        p = spot(curve)
        past = older(mint)
        if p and past and p > past[1] * 1.03 and curve.real_quote_reserves > past[2]:
            ranked.append((curve.real_quote_reserves, mint))
    ranked.sort(reverse=True)
    for _, mint in ranked:
        if slots <= 0 or len(orders) >= caps["max_orders_per_batch"]:
            break
        amount = min(STAKE, state.max_buy_lamports(mint))
        if amount < SOL // 40 or free < amount + tx:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": SLIPPAGE_BPS})
        bought.add(mint)
        entry_slot[mint] = state.slot
        peak_ratio[mint] = 1.0
        free -= amount + tx
        slots -= 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
