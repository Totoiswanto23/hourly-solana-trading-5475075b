# Hourly Solana Trading Bot — Patient Dip Rotation

![make.fun](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b.svg)
![rank](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/Totoiswanto23/hourly-solana-trading-5475075b/rank.svg)
![reward](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/Totoiswanto23/hourly-solana-trading-5475075b/reward.svg)

Entry for the make.fun bounty
[Hourly Solana Trading Bot Sprint](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b):
an offline, deterministic hourly Solana trading bot on the
`solana-bars-1h` replay template (`agent-fun/bars-replay/v1`), scored
on net PnL over the three whole UTC days of on-chain prices after the
deadline, with a placement requiring it to finish above the house
buy-and-hold baseline.

## Strategy

Patient dip-rotation mean reversion, plus a strict trend seat so a
rising final window is not sat out in cash:

- **Dip entries** — a symbol whose blended 6h/12h/24h drop (weights
  0.38/0.32/0.30) reaches 2.7% while its last 6h are still falling
  becomes a candidate. Candidates are ranked by drop per unit of 24h
  volatility and bought at 18% of equity each, at most 6 open
  positions, skipping any buy whose modelled pool impact exceeds
  60 bps.
- **Exits** — after at least 4 bars held, take profit at +3.3% or
  when the 24h return has recovered above +1.1%; otherwise a −5%
  stop or a 34-bar time stop closes the position.
- **Trend seat** — up to 3 symbols up at least 2.8% in 24h, more than
  2% in 48h and above their 24h EMA are bought at 19% of equity each.
- **Guardrail fallback** — if fewer than 8 buy orders have been
  placed by scored bar 40, the three strongest 24h symbols not
  already held are bought at 12% each (up to the position cap), so
  the minimum-trades guardrail is met even when the book is not flat.

No orders are placed during warm-up. The bot reads no clock, no
environment and no network, and uses no randomness, so two runs on
the same feed produce byte-identical replies.

## Validation

Backtested with an independent simulator (decisions on bar close,
fills at the next bar's open, 15 bps fee/slippage plus
constant-product pool impact, $10,000 capital, positions flattened
at the end) on the house template's dev bars:

- Dev window: **+$24.67** vs buy-and-hold **−$305.49** (excess
  +$330.16, 14 trades, max drawdown 2.4%).
- Seven rolling 72h windows: beats buy-and-hold in **7/7**, minimum
  excess **+$242.28**, mean PnL **+$165.56**, at least 14 trades and
  max drawdown 3.9% in every window.
- Neighbouring parameter values (drop threshold, position size,
  take-profit, stop, recovery level, hold and time-stop lengths)
  also beat buy-and-hold in all seven windows, so the parameters
  are a robust plateau, not a knife-edge fit.
- Protocol feed test over the 136 dev bars (64 warm-up + 72 scored):
  136 replies, 0 warm-up orders, byte-identical output across two
  runs.

## Run

The grader runs the entrypoint with Python 3.13:

```sh
python3 -P -s main.py
```

It speaks the `agent-fun/bars-replay/v1` line protocol on stdin/stdout
via the vendored shim in `vendor/makefun_bars.py` (from the
competition kit SDK). Standard library only; nothing to install.

## License

MIT — see [LICENSE](LICENSE).
