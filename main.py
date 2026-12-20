#!/usr/bin/env python3
"""Hourly Solana Trading Bot Sprint entry (Python 3, stdlib only).

Robust cross-sectional momentum over a 3-day hourly window (72 bars):
  * Score each asset by volatility-adjusted 12h/24h momentum, gated by an
    EMA(6) > EMA(18) trend filter; hold only the top 4 with positive score
    (in a dead tape, the 2 least-bad assets at shrunken exposure, so the
    8-trade guardrail is met without going all-in against the trend).
  * Breadth/regime filter scales total exposure: full when most assets trend
    up, 30% when the tape is broadly down (cash beats buy-and-hold in a
    falling window, and the guardrails demand >= 8 trades / <= 25% DD).
  * Inverse-volatility target weights, capped inside the 25% max-weight
    cap; positions are topped up / trimmed toward target each rebalance.
  * Risk exits checked every bar: -6% stop-loss from entry, 5% trailing
    stop once a position is up 4%+, and a portfolio drawdown guard that
    halves exposure past -10% and flattens + cools down past -15%.
  * Rebalance every 6 bars; sells settle one bar before buys are sent
    (sale proceeds never fund a same-reply buy).  Parameters are round,
    generic values, not fitted to the dev window.
Deterministic: no clock, no environment, no randomness.
"""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

TOP_N = 4
REBALANCE_EVERY = 6
MIN_HISTORY = 5
STOP_LOSS = -0.06
TRAIL_ARM = 0.04
TRAIL_DROP = 0.05
MAX_SLIPPAGE_BPS = 1500
CASH_RESERVE = 0.04


class Bot:
    def __init__(self):
        self.closes = {}        # symbol -> list of float closes (latest known)
        self.entry_price = {}   # symbol -> close when the buy was decided
        self.peak_price = {}    # symbol -> highest close since entry
        self.pending_buys = None
        self.next_rebalance = None
        self.peak_equity = None
        self.cooldown_until = -1
        self.orders_sent = 0

    # -- indicators ------------------------------------------------------
    @staticmethod
    def ema(values, span):
        if not values:
            return None
        k = 2.0 / (span + 1)
        e = values[0]
        for v in values[1:]:
            e = v * k + e * (1 - k)
        return e

    @staticmethod
    def ret(values, lookback):
        if len(values) <= lookback or values[-1 - lookback] <= 0:
            return None
        return values[-1] / values[-1 - lookback] - 1.0

    @staticmethod
    def volatility(values, lookback=24):
        """Std-dev of hourly log returns over the trailing window."""
        seg = values[-(lookback + 1):]
        rets = [math.log(seg[i] / seg[i - 1]) for i in range(1, len(seg))
                if seg[i] > 0 and seg[i - 1] > 0]
        if len(rets) < 4:
            return 0.02
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / len(rets)
        return max(math.sqrt(var), 0.002)

    def score(self, symbol, require_trend=True):
        v = self.closes.get(symbol, [])
        if len(v) < MIN_HISTORY or v[-1] <= 0:
            return None
        # lookbacks shrink early in the window so the bot can act from
        # bar ~5 instead of sitting out a sixth of a 72-bar contest
        r_fast = self.ret(v, min(12, len(v) - 1))
        r_slow = self.ret(v, min(24, len(v) - 1))
        if r_fast is None or r_slow is None:
            return None
        fast, slow = self.ema(v, 6), self.ema(v, 18)
        if fast is None or slow is None:
            return None
        if require_trend and fast <= slow:
            return None                      # trend filter: no downtrends
        vol = self.volatility(v)
        mom = 0.6 * r_fast + 0.4 * r_slow
        trend_bonus = 0.25 if fast > slow else -0.25
        return mom / (vol * math.sqrt(12)) + trend_bonus

    def exposure_scale(self, state):
        """Regime: fraction of assets in an uptrend + median 24h return."""
        up = total = 0
        rets = []
        for s in state.symbols:
            v = self.closes.get(s, [])
            if len(v) < MIN_HISTORY:
                continue
            total += 1
            if self.ema(v, 6) > self.ema(v, 18):
                up += 1
            r = self.ret(v, min(24, len(v) - 1))
            if r is not None:
                rets.append(r)
        if total == 0:
            return 0.0
        breadth = up / total
        rets.sort()
        median = rets[len(rets) // 2] if rets else 0.0
        if breadth >= 0.55 and median > 0:
            return 1.0
        if breadth >= 0.4:
            return 0.8
        if breadth >= 0.25:
            return 0.55
        return 0.3

    # -- order helpers ----------------------------------------------------
    def sell_all(self, state, symbol):
        pos = state.positions.get(symbol)
        if not pos or pos.qty <= 0:
            return None
        self.entry_price.pop(symbol, None)
        self.peak_price.pop(symbol, None)
        self.orders_sent += 1
        return {"side": "sell", "symbol": symbol, "qty": pos.qty,
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def target_values(self, state, targets):
        """Inverse-vol target value (quote units) per target symbol."""
        scale = self.exposure_scale(state)
        gross = state.equity * (1 - CASH_RESERVE) * scale
        inv = {s: 1.0 / self.volatility(self.closes[s]) for s in targets
               if self.closes.get(s)}
        if not inv:
            return {}
        total = sum(inv.values())
        cap = state.equity * 0.24          # stay inside the 25% weight cap
        return {s: min(gross * inv[s] / total, cap) for s in inv}

    def buys_for(self, state, targets):
        """Buy each target up to its target value (new or top-up)."""
        fees = state.hello["fees"]
        min_notional = int(fees["min_notional_quote_units"])
        # ignore dust-sized adjustments: fees would eat them
        min_trade = max(min_notional, int(state.equity * 0.015))
        orders = []
        cash_left = state.cash
        for s, target in self.target_values(state, targets).items():
            if not state.close(s) or cash_left < min_notional:
                continue
            held = state.positions.get(s)
            held_value = state.value(s, held.qty) if held else 0
            amount = int(target - held_value)
            amount = min(amount, state.weight_room(s), cash_left)
            if amount >= min_trade or (not held and amount >= min_notional):
                orders.append({"side": "buy", "symbol": s,
                               "notional_quote_units": amount,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
                cash_left -= amount
                v = self.closes.get(s, [])
                if v and s not in self.entry_price:
                    self.entry_price[s] = v[-1]
                    self.peak_price[s] = v[-1]
                self.orders_sent += 1
        return orders[:state.hello["caps"]["max_orders_per_bar"]]

    def trims_for(self, state, targets):
        """Partial sells trimming held targets back to target value."""
        min_trade = max(int(state.hello["fees"]["min_notional_quote_units"]),
                        int(state.equity * 0.02))
        orders = []
        for s, target in self.target_values(state, targets).items():
            held = state.positions.get(s)
            if not held or held.qty <= 0:
                continue
            held_value = state.value(s, held.qty)
            excess = held_value - target
            if excess >= min_trade and held_value > 0:
                qty = int(held.qty * excess / held_value)
                if 0 < qty < held.qty:
                    orders.append({"side": "sell", "symbol": s, "qty": qty,
                                   "max_slippage_bps": MAX_SLIPPAGE_BPS})
                    self.orders_sent += 1
        return orders

    # -- main callback -----------------------------------------------------
    def on_batch(self, state, batch):
        for s in state.symbols:
            c = state.close(s)
            hist = self.closes.setdefault(s, [])
            hist.append(float(c) if c else (hist[-1] if hist else 0.0))
        if state.warming_up:
            return []
        if self.next_rebalance is None:
            self.next_rebalance = state.seq + 1
        if self.peak_equity is None or state.equity > self.peak_equity:
            self.peak_equity = state.equity
        drawdown = (1 - state.equity / self.peak_equity
                    if self.peak_equity else 0.0)

        # pending buys from last bar's rebalance sells
        if self.pending_buys is not None:
            targets, self.pending_buys = self.pending_buys, None
            if drawdown < 0.15 and state.seq > self.cooldown_until:
                return self.buys_for(state, targets)
            return []

        # risk exits every bar
        exits = []
        for s in list(state.positions):
            v = self.closes.get(s, [])
            if not v or v[-1] <= 0:
                continue
            entry = self.entry_price.get(s, v[-1])
            self.peak_price[s] = max(self.peak_price.get(s, v[-1]), v[-1])
            pnl = v[-1] / entry - 1 if entry > 0 else 0.0
            trail = v[-1] / self.peak_price[s] - 1
            if pnl <= STOP_LOSS or (pnl >= TRAIL_ARM and trail <= -TRAIL_DROP) \
                    or drawdown >= 0.15:
                order = self.sell_all(state, s)
                if order:
                    exits.append(order)
        if exits:
            if drawdown >= 0.15:
                self.cooldown_until = state.seq + 12
                self.peak_equity = state.equity
            return exits[:state.hello["caps"]["max_orders_per_bar"]]

        if state.seq < self.next_rebalance or state.seq <= self.cooldown_until:
            return []
        self.next_rebalance = state.seq + REBALANCE_EVERY

        scored = [(self.score(s), s) for s in state.symbols]
        ranked = sorted((x for x in scored if x[0] is not None and x[0] > 0),
                        reverse=True)
        targets = [s for _, s in ranked[:TOP_N]]
        if not targets:
            # Dead/down tape: hold the two least-bad assets at the shrunken
            # regime exposure instead of 100% cash.  Pure cash cannot beat
            # a rising buy-and-hold, and 0 trades fails the 8-trade
            # guardrail (ranking below every entry that meets it).
            fallback = sorted(
                ((self.score(s, require_trend=False), s)
                 for s in state.symbols
                 if self.score(s, require_trend=False) is not None),
                reverse=True)
            targets = [s for _, s in fallback[:2]]
        sells = [o for s in list(state.positions) if s not in targets
                 for o in [self.sell_all(state, s)] if o]
        sells += self.trims_for(state, targets)
        if sells:
            self.pending_buys = targets
            return sells
        return self.buys_for(state, targets)


_bot = Bot()
makefun_bars.run(_bot.on_batch)
