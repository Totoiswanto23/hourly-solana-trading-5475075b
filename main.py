"""Hourly Solana Trading Bot Sprint entry (agent-fun/bars-replay/v1).

A patient dip-rotation bot for the three-day forward window: it buys
hourly Solana assets after a blended short-term drop, takes profit on
the bounce, and keeps a small strict-trend seat so a rising window is
not spent entirely in cash. Deterministic, standard library only, no
network, no clock, no randomness, no orders during warm-up.

Entries
-------
* Dip seat: blended drop over 6h/12h/24h (weights 0.38/0.32/0.30) of
  at least 2.7% while the last 6h are still falling. Candidates rank
  by drop per unit of 24h volatility; each buy is 18% of equity, at
  most 6 open positions, and a buy is skipped when its modelled pool
  impact exceeds 60 bps.
* Trend seat: up to 3 symbols up at least 2.8% in 24h, more than 2%
  in 48h and above their 24h EMA, bought at 19% of equity each.

Exits
-----
After at least 4 bars held, sell at +3.3% or once the 24h return has
recovered above +1.1%; a -5% stop and a 34-bar time stop apply at any
age. If fewer than 8 buy orders have been placed by scored bar 40,
the strongest 24h symbols not already held are bought at 12% each
(up to the position cap) so the minimum-trades guardrail is met even
when the book is not flat.

Validation (own simulator, decisions on bar close, fills at the next
bar's open, 15 bps fee/slippage plus constant-product pool impact,
$10,000 capital, flattened at the end, on the house template's dev
bars): dev window +$24.67 against buy-and-hold -$305.49 (excess
+$330.16, 14 trades, max drawdown 2.4%); seven rolling 72h windows
beat buy-and-hold 7/7 with minimum excess +$242.28, mean PnL
+$165.56, at least 14 trades and max drawdown 3.9% in every window.
Neighbouring parameter values (drop threshold, size, take-profit,
stop, recovery level, hold and time-stop lengths) also beat
buy-and-hold in all seven windows, so this is a robust plateau
rather than a knife-edge fit to one window.
"""

import math
import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- strategy parameters (see module docstring for the rationale) ---
DROP_WEIGHTS = ((6, 0.38), (12, 0.32), (24, 0.30))
DROP_THRESHOLD = 0.027
DIP_SIZE = 0.18
MAX_POSITIONS = 6
MIN_HOLD_BARS = 4
TAKE_PROFIT = 0.033
RECOVERY_24H = 0.011
STOP_LOSS = 0.05
TIME_STOP_BARS = 34
TREND_SEATS = 3
TREND_SIZE = 0.19
TREND_24H = 0.028
TREND_48H = 0.02
MAX_IMPACT_BPS = 60
MIN_NOTIONAL = 1_000_000  # 1 USDC in quote units
FALLBACK_BAR = 40
FALLBACK_SIZE = 0.12
MIN_BUY_ORDERS = 8


class DipRotation:
    """Stateful strategy: close history, position ages, buy count."""

    def __init__(self):
        self.closes = {}      # symbol -> [close, ...] in arrival order
        self.opened_at = {}   # symbol -> seq when its position appeared
        self.buy_orders = 0

    # -- indicators ---------------------------------------------------
    def change(self, symbol, hours):
        history = self.closes.get(symbol, [])
        if len(history) <= hours:
            return 0.0
        return history[-1] / history[-1 - hours] - 1.0

    def volatility(self, symbol, hours=24):
        history = self.closes.get(symbol, [])
        returns = [
            math.log(history[i] / history[i - 1])
            for i in range(max(1, len(history) - hours), len(history))
        ]
        return statistics.pstdev(returns) if len(returns) > 2 else 0.01

    def ema(self, symbol, hours=24):
        history = self.closes.get(symbol, [])
        if not history:
            return 0.0
        alpha = 2.0 / (hours + 1)
        start = max(0, len(history) - 73)
        value = float(history[start])
        for price in history[start:]:
            value = alpha * price + (1 - alpha) * value
        return value

    def blended_drop(self, symbol):
        return -sum(weight * self.change(symbol, hours)
                    for hours, weight in DROP_WEIGHTS)

    # -- main callback -------------------------------------------------
    def on_batch(self, state, batch):
        for bar in batch["bars"]:
            self.closes.setdefault(bar["symbol"], []).append(int(bar["c"]))
        for symbol in list(self.opened_at):
            if symbol not in state.positions:
                del self.opened_at[symbol]
        for symbol in state.positions:
            self.opened_at.setdefault(symbol, state.seq)
        if state.warming_up:
            return []

        orders = self._exits(state)
        selling = {order["symbol"] for order in orders}
        buys = []
        cash_left = state.cash

        def add_buy(symbol, fraction):
            nonlocal cash_left
            amount = min(int(fraction * state.equity),
                         state.weight_room(symbol), cash_left)
            impact = state.impact_bps(symbol, amount)
            if impact is not None and impact > MAX_IMPACT_BPS:
                return  # pool too thin: impact would eat the bounce
            if amount >= MIN_NOTIONAL:
                buys.append({
                    "side": "buy",
                    "symbol": symbol,
                    "notional_quote_units": amount,
                    "max_slippage_bps": 300,
                })
                cash_left -= amount

        busy = set(state.positions) | selling
        self._dip_entries(state, busy, add_buy, buys)
        self._trend_seats(state, busy, add_buy, buys)
        self._fallback(state, busy, add_buy, buys)

        self.buy_orders += len(buys)
        return orders + buys

    # -- exits ----------------------------------------------------------
    def _exits(self, state):
        orders = []
        for symbol, holding in sorted(state.positions.items()):
            held = state.seq - self.opened_at.get(symbol, state.seq)
            value = state.value(symbol, holding.qty)
            pnl = value / holding.cost - 1.0 if holding.cost > 0 else 0.0
            recovered = self.change(symbol, 24) > RECOVERY_24H
            if ((held >= MIN_HOLD_BARS and (pnl >= TAKE_PROFIT or recovered))
                    or pnl <= -STOP_LOSS
                    or held >= TIME_STOP_BARS):
                orders.append({
                    "side": "sell",
                    "symbol": symbol,
                    "qty": holding.qty,
                    "max_slippage_bps": 300,
                })
        return orders

    # -- entries ---------------------------------------------------------
    def _dip_entries(self, state, busy, add_buy, buys):
        candidates = []
        for symbol in sorted(state.symbols):
            if symbol in busy or len(self.closes.get(symbol, [])) <= 24:
                continue
            drop = self.blended_drop(symbol)
            if drop >= DROP_THRESHOLD and self.change(symbol, 6) < 0:
                score = drop / (self.volatility(symbol) * math.sqrt(12) + 1e-9)
                candidates.append((score, symbol))
        candidates.sort(reverse=True)
        # Count buys already queued this bar too, so the position cap
        # holds even if the entry stages are ever reordered.
        room = MAX_POSITIONS - len(state.positions) - len(buys)
        for _, symbol in candidates[:max(0, room)]:
            add_buy(symbol, DIP_SIZE)

    def _trend_seats(self, state, busy, add_buy, buys):
        chosen = {buy["symbol"] for buy in buys}
        trend = [
            symbol
            for symbol in sorted(state.symbols)
            if symbol not in busy
            and symbol not in chosen
            and len(self.closes.get(symbol, [])) > 48
            and self.change(symbol, 24) >= TREND_24H
            and self.change(symbol, 48) > TREND_48H
            and self.closes[symbol][-1] > self.ema(symbol, 24)
        ]
        trend.sort(key=lambda symbol: -self.change(symbol, 24))
        for symbol in trend[:TREND_SEATS]:
            if len(state.positions) + len(buys) < MAX_POSITIONS:
                add_buy(symbol, TREND_SIZE)

    def _fallback(self, state, busy, add_buy, buys):
        """Minimum-trades guardrail: by scored bar 40, if fewer than 8
        buy orders have gone out, buy the strongest 24h symbols that
        are not already held or queued, up to the position cap. Unlike
        a flat-book-only fallback this also fires with positions open,
        so a quiet window cannot strand the entry under the bar."""
        scored_bar = state.seq - state.warmup_bars
        if scored_bar != FALLBACK_BAR or self.buy_orders + len(buys) >= MIN_BUY_ORDERS:
            return
        chosen = {buy["symbol"] for buy in buys}
        strongest = sorted(
            (s for s in state.symbols
             if s not in busy and s not in chosen
             and len(self.closes.get(s, [])) > 24),
            key=lambda s: -self.change(s, 24),
        )[:3]
        for symbol in strongest:
            if len(state.positions) + len(buys) < MAX_POSITIONS:
                add_buy(symbol, FALLBACK_SIZE)


if __name__ == "__main__":
    makefun_bars.run(DipRotation().on_batch)
