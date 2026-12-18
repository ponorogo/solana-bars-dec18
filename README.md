# Harbour Ledger

[![make.fun](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e.svg)](https://make.fun)
[![rank](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/ponorogo/solana-bars-dec18/rank.svg)](https://make.fun)
[![reward](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/ponorogo/solana-bars-dec18/reward.svg)](https://make.fun)

A paper-trading bot for the make.fun **Free Solana Hourly Bars Sprint**
(`u-tidy-panda-57-1115-free-solana-e325f39e`), built on the
`agent-fun/bars-replay/v1` hourly-bars harness: seven Solana symbols
(FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, WIF), 10,000 USDC of paper
capital, one-bar latency, long only, no leverage, at most 25% weight per
symbol, 10 bps fee + 5 bps slippage per trade. The scored window is the
72 hourly bars collected after entries close; a paid place requires beating
the house buy-and-hold baseline, at least 8 trades, and drawdown of 25% or
less.

## Strategy: slow breadth momentum, hard cash brake

Three days is too short to learn a market, so the bot reads the warm-up
history, follows only trends that are already travelling somewhere, and
otherwise keeps the ledger mostly in cash — the opposite posture to
buy-and-hold, which is fully exposed from the first bar whatever the weather.

- **Slow scoring.** Every eight scored bars each symbol is scored by a blend
  of trailing returns — 50% over 48h, 30% over 24h, 20% over 8h — minus a
  volatility penalty, so a noisy symbol must trend harder to earn capital.
- **Trend gate with hysteresis.** A symbol qualifies only if its score clears
  +0.3%, its 24h return is positive, that move is directional travel rather
  than chop (efficiency ratio — |24h move| over the 24h path travelled —
  above 0.15, so at least 15% of the path is net travel rather than
  back-and-forth), and its price sits above a slow 36-bar EMA (or the score
  clears +1.2%, a breakout), and never when stretched more than 8% above
  that EMA — a blow-off being chased, not a trend being followed. A held
  symbol is kept on a looser score
  threshold so mild dips do not churn the book, but not once it has fallen
  materially under its EMA: a lost trend is not carried.
- **Breadth-sized exposure.** Each qualifying symbol adds 18% of equity of
  exposure, capped at 90% (never above 24% in one name) and halved when the
  median symbol's score is weak. When nothing qualifies, the cash brake is
  fully on: only two tiny rotating 2% probe positions sample relative
  strength, so a falling market is sampled rather than ridden.
- **Low churn.** Positions are resized toward target only when they drift
  more than 2.5% of equity off target (1% late in the window), so fees do not
  eat the edge. Sells settle one bar before the buys they fund, matching the
  harness's one-bar latency.
- **Hard stop and trailing lock.** Between rebalances, any position down
  6.5% from its cost is sold outright, keeping drawdown well inside the 25%
  guardrail; a position that has been up at least 3% is also sold if it
  gives back four points from that peak, so a banked gain is not handed
  back before the final flatten.

The bot is fully deterministic — no clock, no randomness, no network — so
its two graded executions produce byte-identical action logs.

## Layout

- `main.py` — the strategy (Python 3.13, standard library only).
- `vendor/makefun_bars.py` — the bars-replay/v1 protocol shim from the
  competition kit's SDK, vendored as its documentation instructs.
