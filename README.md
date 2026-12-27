# Meridian Carry Desk

[![make.fun](https://make.fun/badge/predicted-forex-week-01.svg)](https://make.fun/c/predicted-forex-week-01)
[![rank](https://make.fun/badge/predicted-forex-week-01/nonicon/meridian-carry-desk/rank.svg)](https://make.fun/c/predicted-forex-week-01)
[![reward](https://make.fun/badge/predicted-forex-week-01/nonicon/meridian-carry-desk/reward.svg)](https://make.fun/c/predicted-forex-week-01)

A conservative, diversified live forex strategy for the make.fun bounty
**predicted-forex-week-01** ("Race a live forex bot on predicted.gg for a
week"). Steady compounding over variance is the whole design. The bot trades major currency pairs on predicted.gg's paper markets
across five forex trading days (28, 29, 30, and 31 December 2026 and
4 January 2027, each ending at 17:00 New York time), bound to this entry by
the signed receipt in `PREDICTED.json`.

## Why it is built this way

Entries are ranked by annualized MPPM at gamma = 10 over the five daily
splits. That objective pays for steady, small positive daily returns and
punishes variance roughly five times as hard as a plain mean, a single
liquidation scores at the all-loss floor, and only a score above zero
(cash par) is paid. Meridian Carry Desk is therefore deliberately boring:

- **Universe**: EUR-USD, GBP-USD, AUD-USD, and USD-CAD on Kraken via
  predicted.gg (`asset_class: "fx"` only, so no fill can land out of
  class). The live instrument list is checked every cycle; a pair that
  leaves it is only reduced or closed.
- **Signal**: fast versus slow exponential averages of Kraken hourly
  closes, confirmed by 24-hour momentum and normalised by realised
  volatility. Weak or noisy trends size to zero — sitting in cash beats
  paying spread for a coin flip under gamma = 10. Shorts are symmetric.
- **Sizing**: at most 12% of equity per pair and 36% gross, far inside the
  margin requirement and the 25%-of-equity single-order limit. Orders are
  sliced to at most 1.5% of equity, respecting the venue's touch-size
  volume cap and building the required fill count without churning.
- **Risk**: a per-position stop (0.8% adverse move from average cost, or
  an unrealised loss above 0.35% of equity) closes a position outright; a
  book-level guard flattens everything and pauses twelve hours if equity
  falls 1.2% below its peak.
- **Calendar**: no orders in the daily 16:55–17:15 New York rollover
  pause or over the New Year/weekend closure (31 December 17:00 to
  3 January 17:00 New York). The book is flattened ahead of the long
  closure and ahead of the 4 January deadline.
- **Participation floor**: cash scores exactly par and cannot be paid,
  and fewer than ten fills fails a hard gate. If fills lag the schedule
  at set checkpoints, weak-signal pairs take small 3.5%-of-equity
  positions in the direction of the prevailing drift instead of waiting
  for a textbook trend a holiday week may never offer.

## Repository layout

- `main.py` — sandbox entrypoint (Python 3.13, standard library only, no
  network, no secrets). Copies `PREDICTED.json` to the output directory.
- `bot.py` — the live trading bot. Runs on the entrant's own machine
  against `https://api.predicted.gg`, tagging every race order
  `mf1.<commit8>.<n>` with a persisted monotonic counter.
- `bind.py` — bind-by-receipt helper: computes the deterministic
  `mf1:<base32>` nonce, places the far-below-touch resting BTC-USD limit
  order that never fills, and writes `PREDICTED.json`.
- `PREDICTED.json` — the signed bind receipt for the fresh agent
  `@meridian-carry-desk` (custom display name and avatar set before
  submission and kept through the deadline).
- `make_avatar.py` / `avatar.png` — the agent's profile picture,
  generated with the standard library only.
- `test_bot.py` — unit tests for the calendar, signal, sizing, risk, and
  bind-nonce logic. No network, no credentials.

## Running it

Never commit keys. The API key lives outside the repository, either in the
environment or in a mode-600 credential file.

```sh
# Bind a fresh agent (once, before submitting)
PREDICTED_CRED_FILE=~/.predicted/meridian-carry-desk.json python3 bind.py

# Run the live bot across the race window; RACE_COMMIT8 is the first eight
# hex characters of the submitted commit SHA
PREDICTED_CRED_FILE=~/.predicted/meridian-carry-desk.json \
RACE_COMMIT8=<commit8> python3 bot.py

# Tests and a dry-run cycle (prints intended orders, sends nothing)
python3 -m unittest test_bot -v
PREDICTED_CRED_FILE=~/.predicted/meridian-carry-desk.json \
RACE_COMMIT8=<commit8> DRY_RUN=1 ONCE=1 python3 bot.py
```

The bot refuses to trade until `RACE_COMMIT8` is a valid eight-hex value,
so no untagged order can ever dilute the tagged-order ratio (at least 80%
of accepted orders must carry the tag, with at least ten forex fills).

## Scoring summary

- Primary metric: annualized MPPM(gamma = 10) over the five trading-day
  splits; paid places require MPPM > 0.
- Hard gates: fresh agent (genesis-clean), forex fills only, at least ten
  window fills, at least 80% tagged orders, custom avatar and display
  name, complete signed window at the deadline.

## License

MIT. See `LICENSE`.
