# Test results

## Strategy summary

Deterministic Python bot. Three entry families share one risk shell, plus a
guardrail pacing probe. Candidate priority per batch is surge, then launch,
then deep-dip; at most 2 new entries per batch, at most 3 entries per mint
over the whole window (re-entry allowed, no cooldown), and no pyramiding
(the add-to-position path is effectively disabled by a 100000-slot minimum
add gap, so every position is a single buy). Total open exposure is capped
at 9.5 SOL of cost; new entries halt when equity falls below 7 SOL. Buy
slippage tolerance is 2000 bps, sell 10000 bps. All parameters are named
constants at the top of `main.py`, one per line.

- **Surge**: a young curve whose real reserve is already 42-48 SOL within
  500 slots of creation, with the latest trade a buy. A curve that reaches
  that reserve almost immediately has demonstrated demand at scale, and
  graduation (~85 SOL) is roughly a double from there. Buy at the
  1%-of-reserve per-order cap (the 5 SOL want is always cap-bound, so
  roughly 0.42-0.48 SOL). Exit whole at +95% take-profit, -18% stop-loss,
  a trailing stop that arms at +50% and trails 35% off the peak value, or
  a 4000-slot time limit.
- **Launch**: curve created within the last 3 slots, only the creator has
  bought (0 other buyers, so no bundled cluster waiting to dump), creator
  buy <= 2.5 SOL, real reserve 0.3-30 SOL. Buy min(0.10 SOL,
  1%-of-reserve cap); exit whole at +15% take-profit, -12% stop-loss,
  10-slot time limit, or immediately if the creator sells.
- **Deep dip**: real reserve >= 35 SOL, price 28-48% below its peak price
  of the last 750 slots, at least 3 buys among the last 6 trades with the
  last trade a buy and non-negative net flow over those trades. Buy at the
  1%-of-reserve cap (5 SOL want, cap-bound). Exit whole at -12% stop-loss,
  a trailing stop that arms at +50% and trails 35%, a flow-fade exit
  (underwater and net flow below -0.5 SOL over 45 slots), or a 4000-slot
  time limit.
- **Probe**: if completed round trips lag a pace of 20 coins by 3 hours,
  round-trip 0.012 SOL on a liquid curve (real reserve >= 3 SOL) so the
  20-coin guardrail holds even in a quiet window.

Broad momentum chasing, reserve-growth breakout, and survivor families
were built and tested in a local replay simulator and rejected (see
`TUNING_RESULTS.md`): they lose to the ~1.25%-per-side curve fee. The
surge band is the exception: it only buys after demand at scale is
already proven by the reserve itself.

## Grade-local (dev window, process driver, Python 3.13)

Independently re-run after the final parameter change; numbers reproduced
exactly.

- status: finished
- net PnL: +1.696739332 SOL, return +0.16967
- 90% interval: -0.837 .. +4.626 SOL (wide: a few coins drive the result)
- fills: 176 over 78 coins, 89 round trips, win rate 0.270
- max drawdown: 0.119
- guardrails: met (78 coins with a round trip >= 0.01 SOL, drawdown ok)
- fees: 0.520 SOL curve + 0.019 SOL tx; at 2x fees net PnL is still
  +1.143 SOL; 21 rejected, 4 failed
- top 3 coins made 32% of gains; without them net PnL is +0.23 SOL

For scale, the kit pilot baselines on the same dev window: momentum
-9.61 SOL (guardrails not met), reversion -3.95 SOL, sniper -0.49 SOL.
The dev window is 24 hours; the final window is a separate, unseen
6 hours, so final magnitudes are not a simple quarter of these: one
6-hour stretch can contain none of the surge runners that made the dev
score, or several.

Local simulator 6-hour sub-windows of the dev set (quarters):
+0.386 / +0.792 / -0.237 / +1.116 SOL, mean +0.514 SOL per 6 hours.
Three of four quarters are positive, but the spread is the honest part:
a losing quarter is well within normal variance for this bot.

## Stress (grade-local --stress 10)

10 block surrogates of the dev window: median -0.37 SOL, p10 -3.26,
p90 +0.08; 6 of 10 lost money; the dev score is above 10 of 10 copies.
The grader flags both warnings (dev score above 90% of copies; half or
more of copies lost money). Honest read: the +1.70 SOL dev score depends
heavily on the dev window's own coins and their ordering. Rebuilt
windows usually lose, sometimes heavily (worst copies around -3 SOL),
because cap-sized surge/dip buys at 42+ SOL reserves lose real money
when the runner does not follow through. The copies are not a forecast
of the unseen final window, but they say the dev number is a favourable
draw, not the expected outcome: expect anything from a few SOL down to
a runner-driven gain, with the median rebuilt outcome negative.

## Honest placement read

On the dev leaderboard this score sits around rank 5: below the paid
places (dev cutoff roughly rank 3 at +2.62 SOL; rank 10 is +1.10 SOL).
So even a repeat of the dev performance in the final window would
likely finish just outside the money, and the final window is unseen:
the simulator quarters (+0.386 / +0.792 / -0.237 / +1.116) say a
typical 6 hours lands well under the dev rank-3 mark, with a real
chance of a negative window and a smaller chance of a runner-heavy
window that clears it. This entry is a variance ticket with positive
dev expectancy, not a favourite.

## Determinism

Two independent grade-local runs of the current entry produced the
identical action_log_sha256
`db2e5a5eb38ffe40149de5c5391cf97230b6821cd96c2d304f49bf7ed42b8d8e`,
and the grader's own L1 regrade reproduced the run byte for byte. The
bot reads no clock, environment, or randomness; iteration is over
insertion-ordered dicts only.

## Files

| file | bytes | in snapshot |
|---|---|---|
| `main.py` | 21123 | yes |
| `vendor/makefun_bot.py` | 21245 | yes (vendored kit SDK, byte-for-byte) |
| `README.md` | 1890 | yes |
| `LICENSE` | 1069 | yes (MIT) |
| `.makefun/owner.json` | 59 | yes |
| `TEST_RESULTS.md` | this file | yes |
| `TUNING_RESULTS.md` | 4422 | yes |
| `tuner.py` | 10936 | no (local simulator/tuner only) |
