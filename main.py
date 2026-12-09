"""Pump.fun 6H paper bot: VWAP breakout with strength-scaled stakes and
partial scale-outs.

The harness speaks agent-fun/replay/v2: it opens with a hello message
(capital, caps, fees, seed), then streams one batch per slot -- each batch
carrying the slot's events, marks, fills and account -- and expects exactly
one reply of orders per batch, echoing the batch seq. This bot answers every
batch with the orders decided from that batch's tape, and nothing else.

IDEA
----
Most new pump.fun curves are noise that dies in minutes, and the few that
run do it in a burst: a wall of buys arrives, the price breaks above where
recent trades actually happened, and the tape stays hot. So this bot buys
breakouts, not bottoms:

* Rolling tape: for each curve keep the last 48 trades inside 600 slots.
  From the tape compute a volume-weighted average trade price (VWAP), the
  buy share of SOL flow, the net SOL flow, how many distinct wallets bought,
  how concentrated the biggest buyer is, and whether trading is still
  accelerating (enough trades in the last 150 slots).
* Entry: the price must sit above the tape VWAP, within 3% of the tape's
  trade-price high (a breakout, not a bounce), with buy flow dominant
  (at least 85% of window SOL), broad (at least 7 distinct buyers) and
  unconcentrated (top buyer at most 35%), net flow at least 1.8 SOL, and
  the curve must still be young (10-3,600 slots) with real reserves in a
  sane band. No entry on a curve that already ran 1.3x over its first
  tape trade.
* Sizing scales with signal strength: weak-but-passing signals get 0.02
  SOL, the strongest get 0.30 SOL (usually capped lower by the 1% of
  real reserves order cap). One stake size for every coin wastes money
  on marginal setups and starves the good ones.
* Exits scale out instead of selling everything at one level: sell half
  the tokens at +15%, half of what is left at +35%, and let the remainder
  ride under a trailing stop (armed at +12% peak, 6% giveback). A hard
  stop at -3% caps every loser -- tuned tight, because at these stakes
  letting losers run to -4% or -6% costs more than the winners it saves.
  A position also exits when the tape goes quiet (no trade for 150
  slots: the crowd left), when a single whale sell of 1.0+ SOL lands, or
  after 3,600 slots held. One entry per curve, never re-entered: the
  second entry a curve offers on the dev window always lost money.

FEES
----
About 1.25% of curve fees each way plus 105,000 lamports of tx fees per
order. One round trip is a buy plus up to three sells, so the tx-fee part
is at most 420,000 lamports; on the smallest 0.02 SOL stake the whole
round trip costs roughly 4.5%, which is why the first scale-out sits at
+15% and the hard stop at -3%. The guardrail needs round trips of at
least 0.01 SOL on 20+ coins, and the smallest stake here is 0.02 SOL.

Deterministic: every decision is a pure function of the hello and batch
stream -- no clock, no randomness, no network -- so the two graded runs
produce byte-identical action logs. Pure Python standard library only.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAMPORTS = makefun_bot.LAMPORTS_PER_SOL

# --- tape window ---
WINDOW_TRADES = 48        # trades kept per curve
WINDOW_SLOTS = 600        # ...and no older than this many slots
RECENT_SLOTS = 150        # "still hot" lookback for the velocity check

# --- entry filters ---
MIN_AGE_SLOTS = 10        # skip the very first slots (bundle dumps)
MAX_AGE_SLOTS = 3600      # ~24 min: only young curves
MIN_WINDOW_TRADES = 10
MIN_BUYERS = 7
MIN_BUY_RATIO = 0.85      # buy SOL / total SOL in the window
MIN_NET_FLOW_SOL = 1.8
MAX_TOP_BUYER_SHARE = 0.35
MIN_RECENT_TRADES = 6     # trades in the last RECENT_SLOTS
MIN_VWAP_EDGE = 0.08      # price at least 8% above tape VWAP
NEAR_HIGH = 0.97          # price at least 97% of the tape's trade high
MAX_RUN_UP = 1.3          # skip curves already 1.3x over first tape trade
MIN_REAL_SOL = 0.3
MAX_REAL_SOL = 70.0
MAX_ENTRIES_PER_CURVE = 1
REENTRY_COOLDOWN_SLOTS = 900
MAX_NEW_PER_BATCH = 3

# --- strength-scaled sizing (SOL) ---
STAKE_MIN_SOL = 0.02
STAKE_MAX_SOL = 0.30
MIN_STAKE_SOL = 0.012     # smallest buy worth sending

# --- exits ---
SCALE_OUT_1 = 0.15        # sell 50% of tokens at +15%
SCALE_OUT_2 = 0.35        # sell 50% of the rest at +35%
HARD_STOP = 0.03          # sell everything at -3%
TRAIL_ARM = 0.12          # trailing stop arms once peak value is +12%
TRAIL_GIVEBACK = 0.06     # ...then sell if value falls 6% off the peak
WHALE_SELL_SOL = 1.0      # one sell this big ends the position
DECAY_SLOTS = 150         # no trade for this long: the crowd left
MAX_HOLD_SLOTS = 3600

BUY_SLIPPAGE_BPS = 10000
SELL_SLIPPAGE_BPS = 10000


class Tape:
    """A curve's rolling trade tape, newest last."""

    __slots__ = ("created_slot", "first_price", "trades", "last_trade_slot")

    def __init__(self, created_slot):
        self.created_slot = created_slot
        self.first_price = 0.0   # price of the first trade in the window
        self.trades = deque()    # (slot, sol, tokens, is_buy, user)
        self.last_trade_slot = created_slot

    def add(self, slot, sol, tokens, is_buy, user):
        self.trades.append((slot, sol, tokens, is_buy, user))
        self.last_trade_slot = slot
        while len(self.trades) > WINDOW_TRADES:
            self.trades.popleft()
        while self.trades and slot - self.trades[0][0] > WINDOW_SLOTS:
            self.trades.popleft()
        if self.trades:
            first = self.trades[0]
            self.first_price = first[1] / first[2] if first[2] > 0 else 0.0

    def stats(self):
        """Window aggregates: (n, buy_ratio, net_flow, buyers, top_share,
        vwap, high, recent_trades)."""
        n = len(self.trades)
        buy_sol = 0
        sell_sol = 0
        vwap_sol = 0
        vwap_tok = 0
        high = 0.0
        buyers = {}
        recent = 0
        newest_slot = self.trades[-1][0] if n else 0
        for slot, sol, tokens, is_buy, user in self.trades:
            vwap_sol += sol
            vwap_tok += tokens
            price = sol / tokens if tokens > 0 else 0.0
            if price > high:
                high = price
            if slot >= newest_slot - RECENT_SLOTS:
                recent += 1
            if is_buy:
                buy_sol += sol
                buyers[user] = buyers.get(user, 0) + sol
            else:
                sell_sol += sol
        total = buy_sol + sell_sol
        buy_ratio = buy_sol / total if total > 0 else 0.0
        top_share = max(buyers.values()) / buy_sol if buy_sol > 0 and buyers else 0.0
        vwap = vwap_sol / vwap_tok if vwap_tok > 0 else 0.0
        return (n, buy_ratio, buy_sol - sell_sol, len(buyers), top_share,
                vwap, high, recent)


class Position:
    """A live (or in-flight) position and its exit state."""

    __slots__ = ("entry_slot", "stage", "peak_value")

    def __init__(self, entry_slot):
        self.entry_slot = entry_slot
        self.stage = 0       # 0 = whole, 1 = half sold, 2 = quarter left
        self.peak_value = 0


tapes = {}        # mint -> Tape, insertion ordered
positions = {}    # mint -> Position
entries = {}      # mint -> number of entries taken
last_exit = {}    # mint -> slot of the last full exit (re-entry cooldown)


def price_of(curve):
    """Current price: virtual quote per virtual token."""
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def position_value(state, mint):
    """Liquidation value of a held position in lamports (before fees)."""
    holding = state.positions.get(mint)
    curve = state.curves.get(mint)
    if holding is None or curve is None:
        return 0
    price = price_of(curve)
    if price <= 0:
        return 0
    return int(holding.token_amount * price)


def strength_of(buy_ratio, net_flow):
    """Signal strength 0..1: how far the buy ratio and net flow clear
    their floors. Drives the stake size."""
    ratio_part = (buy_ratio - MIN_BUY_RATIO) / (0.90 - MIN_BUY_RATIO)
    flow_part = net_flow / (2.5 * LAMPORTS)
    ratio_part = 0.0 if ratio_part < 0.0 else (1.0 if ratio_part > 1.0 else ratio_part)
    flow_part = 0.0 if flow_part < 0.0 else (1.0 if flow_part > 1.0 else flow_part)
    return 0.5 * ratio_part + 0.5 * flow_part


def on_batch(state, batch):
    slot = state.slot
    orders = []
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    dirty = {}       # mints whose tape moved this batch, in event order
    whale_sold = set()

    # --- fold this batch's events into the tapes ---
    for e in batch["events"]:
        kind = e["event"]
        mint = e["mint"]
        if kind == "CreateEvent":
            tapes[mint] = Tape(e["slot"])
            dirty[mint] = True
        elif kind == "TradeEvent":
            tape = tapes.get(mint)
            if tape is None:
                tape = tapes[mint] = Tape(e["slot"])
            sol = int(e["sol_amount"])
            tokens = int(e["token_amount"])
            tape.add(e["slot"], sol, tokens, e["is_buy"], e["user"])
            dirty[mint] = True
            if not e["is_buy"] and sol >= int(WHALE_SELL_SOL * LAMPORTS):
                whale_sold.add(mint)
        else:  # CompleteEvent
            tapes.pop(mint, None)
            positions.pop(mint, None)

    # --- exits first: free slots and cash before entering ---
    pending_buys = {p.order["mint"] for p in state.pending.values()
                    if p.order["side"] == "buy"}
    pending_sells = {p.order["mint"] for p in state.pending.values()
                     if p.order["side"] == "sell"}
    # A holding whose sell was rejected is still ours and still needs
    # an exit, so re-track it instead of dropping it.
    for mint in state.positions:
        if mint not in positions and mint not in pending_sells:
            positions[mint] = Position(slot)
    for mint in list(positions):
        holding = state.positions.get(mint)
        curve = state.curves.get(mint)
        if holding is None:
            if mint in pending_buys:
                continue
            positions.pop(mint, None)
            continue
        if curve is None or curve.complete:
            positions.pop(mint, None)
            continue
        pos = positions[mint]
        value = position_value(state, mint)
        cost = holding.cost_lamports
        if cost <= 0 or value <= 0:
            continue
        if value > pos.peak_value:
            pos.peak_value = value
        tape = tapes.get(mint)
        last_trade = tape.last_trade_slot if tape is not None else pos.entry_slot
        sell_all = False
        sell_half = False
        if value <= int(cost * (1 - HARD_STOP)):
            sell_all = True
        elif mint in whale_sold:
            sell_all = True
        elif slot - last_trade >= DECAY_SLOTS:
            sell_all = True
        elif slot - pos.entry_slot >= MAX_HOLD_SLOTS:
            sell_all = True
        elif (pos.peak_value >= int(cost * (1 + TRAIL_ARM))
                and value <= int(pos.peak_value * (1 - TRAIL_GIVEBACK))):
            sell_all = True
        elif pos.stage == 0 and value >= int(cost * (1 + SCALE_OUT_1)):
            sell_half = True
        elif pos.stage == 1 and value >= int(cost * (1 + SCALE_OUT_2)):
            sell_half = True
        if sell_all:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": holding.token_amount,
                           "max_slippage_bps": SELL_SLIPPAGE_BPS})
            positions.pop(mint, None)
            last_exit[mint] = slot
        elif sell_half:
            half = holding.token_amount // 2
            if half > 0:
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": half,
                               "max_slippage_bps": SELL_SLIPPAGE_BPS})
                pos.stage += 1

    # --- entries: only tapes that moved this batch can newly trigger ---
    caps = state.hello["caps"]
    open_slots = caps["max_open_positions"] - state.committed_position_count()
    new_entries = 0
    if open_slots > 0:
        for mint in dirty:
            if new_entries >= MAX_NEW_PER_BATCH or open_slots <= 0:
                break
            if mint in positions or mint in pending_buys:
                continue
            if entries.get(mint, 0) >= MAX_ENTRIES_PER_CURVE:
                continue
            if mint in last_exit and slot - last_exit[mint] < REENTRY_COOLDOWN_SLOTS:
                continue
            tape = tapes.get(mint)
            curve = state.curves.get(mint)
            if tape is None or curve is None or curve.complete:
                continue
            age = slot - tape.created_slot
            if age < MIN_AGE_SLOTS or age > MAX_AGE_SLOTS:
                continue
            (n, buy_ratio, net_flow, buyers, top_share,
             vwap, high, recent) = tape.stats()
            if n < MIN_WINDOW_TRADES:
                continue
            if buyers < MIN_BUYERS or recent < MIN_RECENT_TRADES:
                continue
            if buy_ratio < MIN_BUY_RATIO or top_share > MAX_TOP_BUYER_SHARE:
                continue
            if net_flow < int(MIN_NET_FLOW_SOL * LAMPORTS):
                continue
            price = price_of(curve)
            if price <= 0 or vwap <= 0 or high <= 0:
                continue
            if price < vwap * (1 + MIN_VWAP_EDGE):
                continue
            if price < high * NEAR_HIGH:
                continue
            if tape.first_price > 0 and price > tape.first_price * MAX_RUN_UP:
                continue
            real_sol = curve.real_quote_reserves / LAMPORTS
            if real_sol < MIN_REAL_SOL or real_sol > MAX_REAL_SOL:
                continue
            strength = strength_of(buy_ratio, net_flow)
            stake = int((STAKE_MIN_SOL + (STAKE_MAX_SOL - STAKE_MIN_SOL)
                         * strength) * LAMPORTS)
            cap = state.max_buy_lamports(mint)
            stake = min(stake, cap)
            if stake < int(MIN_STAKE_SOL * LAMPORTS):
                continue
            if free < stake + tx:
                continue
            entries[mint] = entries.get(mint, 0) + 1
            positions[mint] = Position(slot)
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": stake,
                           "max_slippage_bps": BUY_SLIPPAGE_BPS})
            free -= stake + tx
            open_slots -= 1
            new_entries += 1

    # --- prune tapes that went quiet long ago (keeps memory flat) ---
    if state.seq % 500 == 0:
        cutoff = slot - MAX_AGE_SLOTS
        for mint in list(tapes):
            tape = tapes[mint]
            if (tape.last_trade_slot < cutoff and mint not in positions
                    and mint not in pending_buys):
                del tapes[mint]

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
