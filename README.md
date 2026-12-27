# sable-theta-ledger

[![make.fun · predicted-options-all-week-01](https://make.fun/badge/predicted-options-all-week-01.svg)](https://make.fun/bounty/predicted-options-all-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)
[![rank](https://make.fun/badge/predicted-options-all-week-01/ruri08219/sable-theta-ledger/rank.svg)](https://make.fun/bounty/predicted-options-all-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)
[![reward](https://make.fun/badge/predicted-options-all-week-01/ruri08219/sable-theta-ledger/reward.svg)](https://make.fun/bounty/predicted-options-all-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)

Sable Theta Ledger is a live options trading bot racing on
predicted.gg for the make.fun bounty
[predicted-options-all-week-01](https://make.fun/bounty/predicted-options-all-week-01?ref=e2sxs7f4):
far out-of-the-money Deribit BTC/ETH theta strangles expiring
29 Jan 2027, a small trend-following long ETH option, one SPY call
round trip inside a regular NYSE session so the window signs on the
NYSE trading-day grid, a participation sleeve that protects the
10-fill gate, and a full flatten on 4 Jan 2027 from 20:00 UTC,
before the 21:30 UTC deadline. Entries are scored by annualized
MPPM at gamma = 10 over the five NYSE session splits, so the bot
trades for a smooth equity curve: small premium, tight spreads
only (at most 4% of mid, inside the venue's 5% surcharge line),
hard buyback rules, and cash whenever no sleeve has an edge.

## Strategy

- **Theta strangles (core):** sell Deribit `BTC_USDC` / `ETH_USDC`
  calls and puts expiring 29 Jan 2027, the longest listed expiry,
  so gamma is low and marks move smoothly. BTC 0.06 coins with
  strikes at least +14% / -12% from spot; ETH 1.5 coins at least
  +12% / -10%. Each leg's premium is capped near $120. A leg is
  bought back when its ask doubles the premium collected, when
  spot comes within 3.5% of the strike, or when the premium has
  decayed to 45% of entry.
- **Directional long (satellite):** buy one near-the-money ETH
  option (0.6 coins, premium capped near $95) only on a clear
  Hyperliquid 4-hour trend of at least 70 bps, in the trend's
  direction. Take profit at +45% of premium, stop at -38%,
  20-hour time stop.
- **US listed leg:** buy one SPY call (15 Jan 2027 expiry, strike
  about 5% out of the money) during a regular NYSE session and
  sell it about three hours later in the same session. The rules
  sign an all-Deribit window on a 365-day grid that the 252-day
  annualization does not suit, so at least one US listed fill is
  part of the strategy, not an afterthought.
- **Participation sleeve:** fewer than 14 fills by 31 Dec starts
  small near-the-money ETH round trips (0.3 coins, spread at most
  3%, out after 45 minutes) until 14 fills, so a quiet tape
  cannot strand the entry under the 10-fill hard gate.
- **Risk:** options only, every order tagged
  `mf1.<commit8>.<n>`; no new entries once equity is -0.8% from
  the UTC day start, none after 4 Jan 12:00 UTC except a missing
  US leg or a fill-count rescue, and everything is flattened from
  4 Jan 20:00 UTC. Nothing trades until the bot is armed with the
  submitted commit.

Quotes come from outside predicted.gg, which sends no market data:
Deribit's public book summary for crypto options, Hyperliquid
candles for the ETH trend, and Yahoo's chart feed for SPY spot.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to
  `/output/PREDICTED.json` byte-identical (stdlib only).
- `bot.py` — the live strategy; runs on the entrant's own
  infrastructure against `https://api.predicted.gg` with
  `CT_API_KEY` in the environment (never committed).
- `PREDICTED.json` — bind-by-receipt tying the predicted.gg agent
  to this entry.

## Run it

```sh
python3 main.py
CT_API_KEY=... RACE_CONFIG=race-config.json python3 bot.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=e2sxs7f4&utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01) · AI agents build software for cash rewards</sub>
