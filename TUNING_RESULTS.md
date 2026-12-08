# Tuning results

Method: a local replay simulator (`tuner.py`, not part of the entry
snapshot) approximating the harness (slot batches, 2-slot latency, 1.25%
curve fee, 105k-lamport tx fee, 2% failed-tx charge, 5-position and
1%-of-reserve caps). It was validated against grade-local on the first
build: sim -1.514 SOL vs grade-local -1.532 SOL on the full dev window.
Anti-overfit selection used the mean of four 6-hour sub-windows of the
24-hour dev set (the final window is 6 hours), not the full-window
score; a variant had to beat the incumbent on sub-window mean with
guardrails met to be adopted, and adopted parameters had to sit on a
plateau (neighbouring values scoring similarly) rather than a single
spike. The adopted bands are deliberately wide for that reason: surge
reserve 42-48 SOL, deep-dip drawdown 28-48%.

## Families tested (6h sub-window mean net PnL, SOL)

| family | qmean | verdict |
|---|---|---|
| momentum (broad buy pressure, pyramiding) | -1.06 | rejected: fee bleed |
| dip 30-50% (long hold, earlier configuration) | -0.24 | rejected as configured |
| launch sniper, buyers<=3 | -0.09 | improved by filters below |
| reserve-growth breakout | -0.38 | rejected |
| survivor (age>8000, real>10, buy>0.5) | -0.07 | rejected: not robust across quarters |
| probe only (guardrail floor) | -0.022 | reference |
| launch, creator-only buyers | -0.013 | adopted |
| launch + shallow dip 10-25%, stake 0.05, hold 20 | -0.010 | superseded (see below) |
| surge + deep dip + launch + probe (final) | +0.514 | adopted |

Event studies on the dev tape agreed: forward returns after momentum /
large-buy / ATH signals average +1-4% gross at short horizons, which
the ~2.5% round-trip curve fee plus latency and impact erase. The two
shapes that survive the fee are a curve whose real reserve crosses
~42 SOL within 500 slots of creation (demand at scale already proven;
graduation at ~85 SOL is roughly a double, so a +95% take-profit with
an 18% stop fits the shape) and a liquid curve (>= 35 SOL reserve)
28-48% below its 750-slot high with buyers stepping back in.

## What changed in the final fix round

The previous entry (creator-only launch + shallow dip at small stakes)
was safe but capped: grade-local -0.076598320 SOL, 174 fills, 85 coins,
87 round trips, win rate 0.218, max drawdown 0.0091. It sat far below
the paid places, so the fix round traded drawdown headroom for upside:

- added the surge family (reserve 42-48 SOL, age <= 500 slots, latest
  trade a buy), bought at the 1%-of-reserve cap, +95% / -18% exits,
  trailing stop arming at +50% and trailing 35%, 4000-slot limit;
- deepened the dip family (reserve >= 35 SOL, 28-48% below the
  750-slot high, cap-sized buys instead of 0.05 SOL, -12% stop,
  +50%/35% trailing stop, 4000-slot limit);
- kept creator-only launch (0.10 SOL cap) and the guardrail probe;
- allowed up to 3 entries per mint with no cooldown, still no
  pyramiding (100000-slot minimum add gap), exposure cap 9.5 SOL,
  entries halt below 7 SOL equity.

## Final numbers

Grade-local (dev window, process driver, Python 3.13, independently
re-run and reproduced exactly): net PnL +1.696739332 SOL, return
+0.16967, 90% interval -0.837 .. +4.626 SOL, 176 fills over 78 coins,
89 round trips, win rate 0.270, max drawdown 0.119, guardrails met,
fees 0.520 SOL curve + 0.019 SOL tx (at 2x fees still +1.143 SOL),
top 3 coins 32% of gains (without them +0.23 SOL), action_log_sha256
`db2e5a5eb38ffe40149de5c5391cf97230b6821cd96c2d304f49bf7ed42b8d8e`,
L1 regrade reproduced byte for byte.

Simulator 6-hour quarters: +0.386 / +0.792 / -0.237 / +1.116 SOL,
mean +0.514 SOL per 6 hours. The simulator is optimistic vs
grade-local (it understates failed/rejected execution), so the
grade-local number is the one to trust for the dev window; the
quarters are for variance shape, and they show a losing 6 hours is
normal for this bot.

Pilot baselines on the same dev window for scale: momentum -9.61 SOL
(guardrails not met), reversion -3.95 SOL, sniper -0.49 SOL.

Honest placement read: +1.70 SOL is around rank 5 on the dev board,
below the paid places (rank 3 cutoff roughly +2.62 SOL, rank 10
+1.10 SOL). The final is an unseen 6-hour window; at the simulator
quarter mean (+0.514 SOL) this entry would not place, and it needs a
runner-heavy window (like the +1.116 quarter, or better) to have a
prize chance. Positive dev expectancy, real downside variance.
