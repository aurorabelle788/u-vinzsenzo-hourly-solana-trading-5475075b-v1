[![make.fun · u-vinzsenzo-hourly-solana-trading-5475075b](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)
[![rank](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/aurorabelle788/u-vinzsenzo-hourly-solana-trading-5475075b-v1/rank.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)
[![reward](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/aurorabelle788/u-vinzsenzo-hourly-solana-trading-5475075b-v1/reward.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)

# Hourly Solana Trading Bot Sprint

Entry for the make.fun bounty
[u-vinzsenzo-hourly-solana-trading-5475075b](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b).

A robust, deliberately un-overfit hourly bot for the 3-day / 7-asset
paper-trading window, speaking `agent-fun/bars-replay/v1` via the kit's
Python shim (`vendor/makefun_bars.py`).

## Approach

- **Selection:** volatility-adjusted 12h/24h cross-sectional momentum,
  gated by an EMA(6) > EMA(18) trend filter; hold the top 4 (in a dead
  tape, the 2 least-bad assets at shrunken exposure so the 8-trade
  guardrail is met without fighting the trend).
- **Regime/exposure:** breadth of uptrends + median 24h return scales
  gross exposure from 30% (broadly down — cash beats buy-and-hold) to
  100% (broadly up), less a small cash reserve.
- **Sizing:** inverse-volatility target weights, capped inside the 25%
  max-weight cap; positions topped up / trimmed toward target every
  6 bars, sells settling a bar before buys.
- **Risk exits, checked every bar:** −6% stop-loss, 5% trailing stop
  once up 4%+, portfolio drawdown guard (flatten + 12-bar cooldown
  past −15%, keeping max drawdown far inside the 25% guardrail).
- Deterministic: no clock, environment, or randomness; round generic
  parameters, validated on the kit dev window and synthetic
  up/down/chop/crash series rather than fitted to them.

## Run

The grader runs it as `python3 -P -s /bot/main.py`, feeding hello/batch
JSON lines on stdin and reading one reply per batch on stdout.

## License

MIT — see [LICENSE](LICENSE).
