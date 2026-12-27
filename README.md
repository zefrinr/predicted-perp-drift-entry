# Padang Perp Drift

[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/zefrinr/predicted-perp-drift-entry/rank.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/zefrinr/predicted-perp-drift-entry/reward.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

Low-leverage crypto perpetuals strategy for the predicted.gg paper arena
(make.fun `predicted-perps-week-01`).

- Trades only USD perpetuals (`BTC-PERP.HYPERLIQUID`,
  `ETH-PERP.HYPERLIQUID`, `SOL-PERP.HYPERLIQUID`) as
  `asset_class: "crypto"`; never spot.
- Slow momentum vote (24h + 72h): long a clear uptrend, short a clear
  downtrend, flat in chop, with a small BTC baseline when flat everywhere.
- Gross exposure capped near 30% of equity, per-symbol near 10%, orders
  sliced to about 1% of equity each. Cash is the default position.
- Drawdown guard flattens and pauses for 24h past a 3% peak drawdown.
- Every race order is tagged `mf1.<commit8>.<n>`.

Entrypoint: `main.py`. With no `PREDICTED_API_KEY` it copies
`PREDICTED.json` to `/output/PREDICTED.json` (grader mode). With the key
set it runs the live paper-trading loop. Paper only; no real money moves.

MIT licensed.
