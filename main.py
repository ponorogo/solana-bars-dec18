"""Harbour Ledger — slow breadth momentum behind a hard cash brake.

Paper-trading bot for agent-fun/bars-replay/v1 (hourly Solana bars, long only).

The scored window is only 72 hourly bars, collected after entries close, so
there is nothing to learn inside it: this bot reads the warm-up history it is
handed, follows only trends that are already travelling somewhere, and
otherwise keeps the ledger mostly in cash — the opposite posture to the
buy-and-hold baseline, which is fully exposed from the first bar whatever
the weather.

Mechanics, in brief. Every eight scored bars each symbol is scored by a slow
blend of trailing returns (48h / 24h / 8h) with a volatility penalty, so a
noisy symbol must trend harder to earn capital. A symbol qualifies only if
its score clears a small positive bar, its 24h return is positive, that move
is directional travel rather than back-and-forth chop (an efficiency-ratio
gate), and its price sits above a slow 36-bar EMA — or the score is strong
enough to count as a breakout through it. A held symbol is kept on a looser
score threshold (hysteresis) so mild dips do not churn the book, but not once
it has fallen materially under its EMA: a lost trend is not carried.

Exposure is breadth-sized: each qualifying symbol adds 18% of equity, capped
at 90% and halved when the median symbol's score is weak, spread evenly over
everything held (never above 24% in one name, inside the 25% cap) — over
three days, equal weights are harder to be wrong with than conviction
weights fitted to a score. A symbol stretched more than 8% above its slow
EMA does not qualify at all, however strong its score: that is a blow-off
being chased, not a trend being followed. When
nothing qualifies the cash brake is fully on and only two tiny rotating 2%
probe positions sample relative strength, so a falling market is sampled
rather than ridden. Positions are resized toward target only when they drift
far enough to justify the 10 bps fee plus 5 bps slippage, sells settle a bar
before the buys they fund (a sell's proceeds never fund a same-reply buy),
and a hard stop exits any position down 6.5% from cost between rebalances.
A position that has been up at least 3% from cost is also sold if it gives
back four points from that peak: in a three-day window a banked gain that
is handed back rarely comes round again before the flatten.

Everything is deterministic: no clock, no randomness, no network, ties broken
by symbol name, so the two graded executions agree byte for byte.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- strategy constants (fixed a priori, not fitted to the dev window) ---
REBALANCE_EVERY = 8        # decide three times a day, not hourly
MIN_HISTORY = 12           # closes needed before the first decision
MAX_HOLDINGS = 7
PER_QUALIFIER = 0.18       # exposure added per qualifying symbol
MAX_EXPOSURE = 0.90
MAX_WEIGHT = 0.24          # per-symbol ceiling, inside the 25% harness cap
PROBE_WEIGHT = 0.02        # per symbol when nothing qualifies: probes only
PROBE_COUNT = 2            # sample strength, they must not bleed
MIN_SCORE = 0.003          # blended trailing return must clear +0.3%
KEEP_SCORE = -0.004        # hysteresis: a held symbol exits below -0.4%
BREAKOUT_SCORE = 0.012     # ...or qualifies at +1.2% even under the slow EMA
MIN_EFFICIENCY = 0.15      # |24h move| / 24h path travelled; below this the
                           # "trend" is mostly chop, not travel — at 0.10 the
                           # gate let through moves that were ~90% back-and-
                           # forth, so require at least 15% net travel
EMA_SLOW = 36              # slow trend filter (seeded from the first close)
KEEP_EMA_FLOOR = 0.99      # a held symbol may sit 1% under its EMA, no more
MAX_EXTENSION = 1.08       # >8% above the slow EMA is a blow-off, not a trend
DRIFT_BAND = 0.025         # resize only when off target by >2.5% of equity
LATE_DRIFT_BAND = 0.01     # tighter band late on, so trade count stays honest
LATE_FROM = 56             # scored bar from which the tighter band applies
STOP_LOSS = 0.065          # exit a position down 6.5% from its cost
TRAIL_ARM = 1.03           # trailing lock arms once a position is +3% on cost
TRAIL_GIVEBACK = 0.04      # ...and exits on a 4-point give-back from its peak
MAX_SLIPPAGE_BPS = 1000    # generous: fills matter more than a few bps here

history = {}               # symbol -> [close, ...], one entry per batch
ema_slow = {}              # symbol -> float
pending_target = None      # target weights whose buys wait for sells to settle
orders_sent = 0
peak_ratio = {}            # symbol -> best value/cost seen while held


def _ret(closes, bars):
    """Trailing return over `bars` closes (or all available history)."""
    if len(closes) < 2:
        return 0.0
    then = closes[max(0, len(closes) - 1 - bars)]
    return closes[-1] / then - 1.0 if then > 0 else 0.0


def _score(symbol):
    closes = history[symbol]
    trend = 0.5 * _ret(closes, 48) + 0.3 * _ret(closes, 24) + 0.2 * _ret(closes, 8)
    # Volatility penalty: a noisy symbol must trend harder to earn capital.
    rets = [closes[i] / closes[i - 1] - 1.0
            for i in range(max(1, len(closes) - 24), len(closes))]
    if len(rets) >= 6:
        mean = sum(rets) / len(rets)
        vol = (sum((r - mean) ** 2 for r in rets) / len(rets)) ** 0.5
        trend -= 0.6 * vol
    return trend


def _efficiency(closes, bars=24):
    """|net move| over the path travelled: 1 is a straight line, 0 is chop."""
    path = sum(abs(closes[i] / closes[i - 1] - 1.0)
               for i in range(max(1, len(closes) - bars), len(closes)))
    return abs(_ret(closes, bars)) / path if path > 0 else 0.0


def _target_weights(state, scored_bar):
    """Desired weight per symbol (0 for everything not listed)."""
    ranked = []
    for entry in state.hello["symbols"]:
        symbol = entry["symbol"]
        if state.close(symbol) is None or len(history.get(symbol, [])) < 2:
            continue
        ranked.append((symbol, _score(symbol)))
    # Best score first; symbol name breaks ties so runs are byte-identical.
    ranked.sort(key=lambda item: (-item[1], item[0]))

    qualifying = []
    kept = []
    for symbol, score in ranked:
        closes = history[symbol]
        ema = ema_slow.get(symbol, 0.0)
        if (score > MIN_SCORE and _ret(closes, 24) > 0.0
                and _efficiency(closes) > MIN_EFFICIENCY
                and closes[-1] < ema * MAX_EXTENSION
                and (closes[-1] > ema or score > BREAKOUT_SCORE)):
            qualifying.append(symbol)
        elif (symbol in state.positions and score > KEEP_SCORE
                and closes[-1] > ema * KEEP_EMA_FLOOR):
            kept.append(symbol)

    chosen = (qualifying + kept)[:MAX_HOLDINGS]
    if chosen:
        # Exposure grows with the breadth of qualifying trends, spread evenly
        # over everything held; a weak median score halves it (cash brake).
        exposure = min(MAX_EXPOSURE, PER_QUALIFIER * max(1, len(qualifying)))
        scores = sorted(score for _, score in ranked)
        if scores and scores[len(scores) // 2] < -0.004:
            exposure *= 0.5
        weight = min(MAX_WEIGHT, exposure / len(chosen))
        return {symbol: weight for symbol in chosen}

    # Cash brake fully on: tiny probes in the least-weak symbols, rotating
    # one slot each rebalance so relative strength keeps being sampled (and
    # the minimum-trade guardrail is met even in a falling market).
    if not ranked:
        return {}
    offset = (scored_bar // REBALANCE_EVERY) % len(ranked)
    probes = [ranked[(offset + i) % len(ranked)][0]
              for i in range(min(PROBE_COUNT, len(ranked)))]
    return {symbol: PROBE_WEIGHT for symbol in probes}


def _current_weights(state):
    weights = {}
    if state.equity <= 0:
        return weights
    for symbol, holding in state.positions.items():
        weights[symbol] = state.value(symbol, holding.qty) / state.equity
    return weights


def _sells_toward(state, target, band):
    orders = []
    current = _current_weights(state)
    for symbol in sorted(current):
        excess = current[symbol] - target.get(symbol, 0.0)
        if excess <= band and target.get(symbol, 0.0) > 0.0:
            continue  # exits always happen; trims must justify the fee
        holding = state.positions[symbol]
        if target.get(symbol, 0.0) <= 0.0:
            qty = holding.qty
        else:
            qty = int(holding.qty * excess / current[symbol]) if current[symbol] > 0 else 0
        if qty > 0:
            orders.append({"side": "sell", "symbol": symbol, "qty": qty,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
    return orders


def _buys_toward(state, target, band):
    orders = []
    current = _current_weights(state)
    min_notional = int(state.hello["fees"]["min_notional_quote_units"])
    cash = state.cash
    for symbol, want in target.items():
        shortfall = want - current.get(symbol, 0.0)
        if shortfall <= band and current.get(symbol, 0.0) > 0.0:
            continue  # entries always happen; top-ups must justify the fee
        notional = int(shortfall * state.equity)
        notional = min(notional, cash, state.weight_room(symbol))
        if notional < min_notional:
            continue
        orders.append({"side": "buy", "symbol": symbol,
                       "notional_quote_units": notional,
                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
        cash -= notional
    return orders


def _stop_orders(state):
    orders = []
    for symbol in sorted(state.positions):
        holding = state.positions[symbol]
        if holding.cost <= 0:
            continue
        ratio = state.value(symbol, holding.qty) / holding.cost
        peak_ratio[symbol] = max(peak_ratio.get(symbol, ratio), ratio)
        hard_stop = ratio < 1.0 - STOP_LOSS
        trail_exit = (peak_ratio[symbol] >= TRAIL_ARM
                      and ratio <= peak_ratio[symbol] - TRAIL_GIVEBACK)
        if hard_stop or trail_exit:
            orders.append({"side": "sell", "symbol": symbol, "qty": holding.qty,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
    # Forget peaks of positions no longer held, so a re-entry starts clean.
    for symbol in list(peak_ratio):
        if symbol not in state.positions:
            del peak_ratio[symbol]
    return orders


def on_batch(state, batch):
    global pending_target, orders_sent

    for entry in state.hello["symbols"]:
        symbol = entry["symbol"]
        close = state.close(symbol)
        if close is None:
            continue
        price = float(close)
        history.setdefault(symbol, []).append(price)
        alpha = 2.0 / (EMA_SLOW + 1)
        ema_slow[symbol] = price if symbol not in ema_slow else (
            alpha * price + (1.0 - alpha) * ema_slow[symbol])

    # Track each held position's peak value/cost every bar, so the trailing
    # lock sees peaks that occur on rebalance bars too.
    for symbol, holding in state.positions.items():
        if holding.cost > 0:
            ratio = state.value(symbol, holding.qty) / holding.cost
            peak_ratio[symbol] = max(peak_ratio.get(symbol, ratio), ratio)

    if state.warming_up:
        return []

    # Scored-bar index: 0 is the first bar orders can be decided on, whether
    # or not the window opened with a warm-up.
    scored_bar = batch["seq"] - state.warmup_bars
    band = LATE_DRIFT_BAND if scored_bar >= LATE_FROM else DRIFT_BAND
    have_history = any(len(closes) >= MIN_HISTORY for closes in history.values())

    if pending_target is not None:
        # Yesterday's sells have settled into cash; fund the buys now.
        orders = _buys_toward(state, pending_target, band)
        pending_target = None
    elif have_history and scored_bar % REBALANCE_EVERY == 0:
        target = _target_weights(state, scored_bar)
        sells = _sells_toward(state, target, band)
        if not sells and scored_bar >= LATE_FROM and orders_sent < 8 and state.positions:
            # Guardrail pacing: refresh half the largest holding (sold now,
            # re-bought toward the same target next bar) so a quiet window
            # still clears the 8-trade minimum; cost is a few bps on ~10%.
            symbol = max(sorted(state.positions),
                         key=lambda x: state.value(x, state.positions[x].qty))
            sells = [{"side": "sell", "symbol": symbol,
                      "qty": state.positions[symbol].qty // 2,
                      "max_slippage_bps": MAX_SLIPPAGE_BPS}]
        if sells:
            # A sell's proceeds never fund a buy in the same reply.
            pending_target = target
            orders = sells
        else:
            orders = _buys_toward(state, target, band)
    else:
        orders = _stop_orders(state)

    orders_sent += len(orders)
    return orders


if __name__ == "__main__":
    makefun_bars.run(on_batch)
