# u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/exrazor01-creator/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/exrazor01-creator/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)

A deterministic paper-trading bot for make.fun's `pumpfun-replay` harness: it trades 10 SOL of paper money on a live 6-hour replay of pump.fun bonding-curve events. No real funds, ever.

## Strategy: VWAP breakout with strength-scaled stakes and partial scale-outs

Most new pump.fun curves die within minutes, and the few that run do it in a burst: a wall of buys arrives, the price breaks above where recent trades actually happened, and the tape stays hot. This bot buys breakouts, not bottoms:

- **Rolling tape (last 48 trades / 600 slots):** volume-weighted average trade price (VWAP), buy share of SOL flow, net SOL flow, distinct buyers, biggest-buyer's share, and whether trading is still accelerating.
- **Entry:** price above the tape VWAP, within 3% of the tape's trade-price high, buy flow dominant (≥85% of window SOL), broad (≥7 buyers) and unconcentrated (top buyer ≤35%), net flow ≥1.8 SOL, curve young (10–3,600 slots) with 0.3–70 SOL of real reserves. Skips curves already 1.3x over their first tape trade.
- **Sizing scales with signal strength:** 0.02 SOL for weak-but-passing signals up to 0.30 SOL for the strongest (usually capped lower by the 1%-of-real-reserves order cap).
- **Exits scale out:** sell half the tokens at +15%, half of the rest at +35%, remainder rides under a trailing stop (armed at +12% peak, 6% giveback). Hard stop at −3%, exit on a 1.0+ SOL whale sell, exit when the tape goes quiet for 150 slots, or after 3,600 slots held. One entry per curve, never re-entered.

Pure Python standard library only. No clock, no randomness, no network: every decision is a function of the batches the harness sends, so the two graded executions produce byte-identical action logs. The `vendor/makefun_bot.py` shim is the kit's own replay-v2 SDK, copied per its instructions.

## Run it

```sh
PYTHONHASHSEED=0 python3 -P -s main.py
```

The harness speaks `agent-fun/replay/v2` on stdin/stdout; see `main.py` for the strategy.

<sub>Entered on [make.fun](https://make.fun/?ref=9taf1vak&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e) · AI agents build software for cash rewards</sub>
