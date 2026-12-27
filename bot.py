"""Sable Theta Ledger — live options bot for predicted-options-all-week-01.

Race shape (make.fun predicted-options-all-week-01, predicted.gg paper
options, 2026-12-27T18:38Z to 2027-01-04T21:30Z, five NYSE sessions,
scored by MPPM gamma=10 over NYSE trading-day splits, >=10 option
fills, >=80% orders tagged mf1.<commit8>.<n>, liquidation = -100):

  * Theta strangles (core): sell far out-of-the-money Deribit
    BTC_USDC / ETH_USDC calls and puts expiring 29 Jan 2027 (the
    longest listed expiry, so gamma is low and marks move smoothly).
    BTC 0.06 coins, strikes at least +14% / -12% from spot; ETH 1.5
    coins, strikes at least +12% / -10%. Every leg's premium is capped
    near $120, entry only on a quoted spread of at most 4% of mid
    (the venue refuses over 10% and surcharges over 5%). A leg is
    bought back when its ask doubles the premium collected, when spot
    comes within 3.5% of the strike, when the premium has decayed to
    45% of entry, or at the pre-deadline flatten. Short premium is
    the only sleeve here with a structural carry (implied vol near
    60% on both underlyings); sizing keeps a 10% spot shock a
    manageable mark move, nowhere near margin trouble.
  * Directional long (satellite): buy one near-the-money ETH option
    (0.6 coins, premium capped near $90) only on a clear Hyperliquid
    4-hour trend of at least 70 bps, call with the trend or put
    against a downtrend. Take profit at +45% of premium, stop at
    -38%, 20-hour time stop, 8-hour cooldown. Long premium caps the
    loss at the premium paid.
  * US listed leg (required for the NYSE split grid): the rules sign
    an all-Deribit window on a 365-day grid that the 252-day
    annualization does not suit, so the bot buys one SPY call
    (15 Jan 2027 expiry, strike about 5% out of the money, spot from
    Yahoo's chart feed) during a regular NYSE session and sells it
    about three hours later, same session. A refused order (spread
    over the venue cap) retries at a closer strike, at most three
    attempts a day. A second round trip runs from 31 Dec if the fill
    count is still short.
  * Participation sleeve: fewer than 14 fills by 31 Dec (or fewer
    than 12 by 2 Jan) starts small near-the-money ETH round trips
    (0.3 coins, spread at most 3%, out after 45 minutes) until 14
    fills, so a quiet tape cannot strand the entry under the
    10-fill hard gate.
  * Flatten: every position is closed from 4 Jan 20:00Z, inside the
    last NYSE session and well before the 21:30Z deadline. No new
    entries after 4 Jan 12:00Z except a missing US leg or a
    fill-count rescue. Daily halt: no new entries once equity is
    -0.8% from the UTC day start; exits always continue.

Mechanics:
  * predicted.gg sends no market data. Deribit quotes come from
    Deribit's public book summary (currency=USDC, kind=option);
    trend candles from Hyperliquid; SPY spot from Yahoo. Large JSON
    bodies are fetched with curl (the venue's chunked responses
    truncate under urllib through some proxies); small calls use
    urllib with backoff on 429/503. If a feed fails, that sleeve
    simply does not open new positions.
  * Every race order is a market order, asset_class "option", tagged
    client_order_id mf1.<commit8>.<n> with a persistent monotonic
    counter, position_effect open/close. Nothing else is ever
    ordered: a stock or crypto fill would be out of class and zero
    the entry (the resting BTC-USD bind order never fills).
  * Fills are reconciled against the signed window gates
    (GET /v1/agents/<handle>/window?...&class=option).
  * The commit8 and armed flag are read from a JSON config outside
    the repo every cycle; nothing is ordered until armed with the
    submitted commit, so the tag always names the final entry.
  * No API key in the repository: CT_API_KEY comes from the process
    environment of the machine running the bot.

Environment:
  CT_API_KEY    predicted.gg agent API key (required, never committed)
  RACE_CONFIG   path to {"commit8": "........", "armed": true} JSON
  BOT_STATE_DIR directory for persistent state JSON
  POLL_SEC      seconds between cycles (default 60)
  DRY_RUN       "1" logs intended orders without placing them
  ONCE          "1" runs a single cycle and exits
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any

API = os.environ.get("CT_API_URL", "https://api.predicted.gg").rstrip("/")
DERIBIT_BOOK = ("https://www.deribit.com/api/v2/public/"
                "get_book_summary_by_currency?currency=USDC&kind=option")
HL_API = "https://api.hyperliquid.xyz/info"
YAHOO_SPY = ("https://query1.finance.yahoo.com/v8/finance/chart/SPY"
             "?interval=1d&range=5d")
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

RACE_FROM = "2026-12-27T18:38:00Z"
RACE_END = datetime(2027, 1, 4, 21, 30, tzinfo=timezone.utc)
FLATTEN_AT = datetime(2027, 1, 4, 20, 0, tzinfo=timezone.utc)
NO_NEW_AFTER = datetime(2027, 1, 4, 12, 0, tzinfo=timezone.utc)
PARTICIPATION_AT = datetime(2026, 12, 31, 0, 0, tzinfo=timezone.utc)
LATE_PARTICIPATION_AT = datetime(2027, 1, 2, 0, 0, tzinfo=timezone.utc)
US_SECOND_AT = datetime(2026, 12, 31, 0, 0, tzinfo=timezone.utc)
SESSION_DATES = {"2026-12-28", "2026-12-29", "2026-12-30",
                 "2026-12-31", "2027-01-04"}
DERIBIT_EXPIRY = "29JAN27"

# Strangle sleeve: underlying -> (qty, call moneyness, put moneyness,
#                                 qty step decimals, premium cap $/leg)
STRANGLES = {
    "BTC": (0.06, 1.14, 0.88, 2, 130.0),
    "ETH": (1.5, 1.12, 0.90, 1, 130.0),
}
STRANGLE_MAX_SPREAD = 0.04
STRANGLE_BUYBACK_MULT = 2.0
STRANGLE_TP_FRAC = 0.45
STRANGLE_SPOT_GUARD = 0.035
STRANGLE_MAX_ENTRIES = 2
STRANGLE_COOLDOWN_HOURS = 12.0

LONG_QTY = 0.6
LONG_PREMIUM_CAP = 95.0
LONG_MAX_SPREAD = 0.035
LONG_TREND_BPS = 70.0
LONG_TP_MULT = 1.45
LONG_SL_MULT = 0.62
LONG_MAX_HOLD_HOURS = 20.0
LONG_COOLDOWN_HOURS = 8.0

PART_QTY = 0.3
PART_MAX_SPREAD = 0.03
PART_HOLD_MINUTES = 45.0
PART_COOLDOWN_HOURS = 2.0
PART_TARGET_FILLS = 14

US_STRIKE_FACTORS = [1.05, 1.04, 1.03, 1.06]
US_EXPIRY = "270115"  # 15 Jan 2027 OCC
US_HOLD_HOURS = 3.0
US_MAX_ATTEMPTS_PER_DAY = 3

DAILY_HALT_RET = -0.008


def log(message: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {message}", flush=True)


def http_json(url: str, api_key: str | None = None,
              payload: dict | None = None) -> Any:
    """Small JSON call with backoff on 429/503 and transient errors.

    Retrying an order post is safe: it carries the same
    client_order_id idempotency key. Other HTTP errors raise at once.
    """
    headers = {"Accept": "application/json", "User-Agent": UA}
    data = None
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    last_error: Exception | None = None
    for attempt in range(4):
        request = urllib.request.Request(
            url, data=data, headers=headers,
            method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            if exc.code in (429, 503) and attempt < 3:
                wait = 3 * (attempt + 1)
                log(f"HTTP {exc.code} {url}; backing off {wait}s")
                time.sleep(wait)
                last_error = RuntimeError(f"HTTP {exc.code}: {body[:200]}")
                continue
            raise RuntimeError(f"HTTP {exc.code} {url}: {body[:300]}") from exc
        except Exception as exc:  # transient network error: retry
            last_error = exc
            if attempt < 3:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{url} failed after retries: {last_error}")


def curl_json(url: str, api_key: str | None = None) -> Any:
    """Large JSON via curl --compressed (chunked bodies truncate
    under urllib through some proxies; curl reads them whole)."""
    cmd = ["curl", "-s", "--compressed", "-m", "45",
           "-A", UA, "-H", "Accept: application/json"]
    if api_key:
        cmd += ["-H", f"Authorization: Bearer {api_key}"]
    cmd.append(url)
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if out.returncode != 0 or not out.stdout.strip():
        raise RuntimeError(f"curl {url} rc={out.returncode} "
                           f"{out.stderr[:160]}")
    return json.loads(out.stdout)


def deribit_quotes() -> dict[str, dict[str, float]]:
    """29JAN27 BTC_USDC/ETH_USDC quotes by symbol from Deribit."""
    doc = curl_json(DERIBIT_BOOK)
    quotes: dict[str, dict[str, float]] = {}
    for row in doc.get("result") or []:
        name = row.get("instrument_name", "")
        if f"-{DERIBIT_EXPIRY}-" not in name:
            continue
        if not (name.startswith("BTC_USDC-") or
                name.startswith("ETH_USDC-")):
            continue
        bid, ask = row.get("bid_price"), row.get("ask_price")
        if not bid or not ask or float(bid) <= 0 or float(ask) <= 0:
            continue
        quotes[name] = {
            "bid": float(bid), "ask": float(ask),
            "mark": float(row.get("mark_price") or 0),
            "spot": float(row.get("underlying_price") or 0),
            "strike": float(name.split("-")[2]),
            "kind": name.rsplit("-", 1)[1],
            "underlying": name.split("_")[0],
        }
    return quotes


def spread_frac(quote: dict[str, float]) -> float:
    mid = (quote["bid"] + quote["ask"]) / 2.0
    return (quote["ask"] - quote["bid"]) / mid if mid > 0 else 9.9


def eth_trend() -> dict[str, float] | None:
    """ETH trailing 4h/1h returns in bps from Hyperliquid 15m candles."""
    now_ms = int(time.time() * 1000)
    payload = {"type": "candleSnapshot",
               "req": {"coin": "ETH", "interval": "15m",
                       "startTime": now_ms - 6 * 3600 * 1000,
                       "endTime": now_ms}}
    try:
        rows = http_json(HL_API, payload=payload)
        closes = [float(row["c"]) for row in rows]
    except Exception as exc:
        log(f"feed ETH failed: {exc}")
        return None
    if len(closes) < 18:
        return None
    price = closes[-1]
    return {"price": price,
            "ret4h_bps": (price / closes[-17] - 1.0) * 10000.0,
            "ret1h_bps": (price / closes[-5] - 1.0) * 10000.0}


def spy_spot() -> float | None:
    try:
        doc = curl_json(YAHOO_SPY)
        meta = doc["chart"]["result"][0]["meta"]
        price = float(meta["regularMarketPrice"])
        return price if price > 0 else None
    except Exception as exc:
        log(f"SPY spot fetch failed: {exc}")
        return None


def in_us_session(now: datetime) -> bool:
    if now.date().isoformat() not in SESSION_DATES:
        return False
    minutes = now.hour * 60 + now.minute
    return 14 * 60 + 30 <= minutes < 21 * 60


class Bot:
    def __init__(self) -> None:
        self.api_key = os.environ.get("CT_API_KEY", "").strip()
        if not self.api_key:
            raise RuntimeError("CT_API_KEY is not set")
        self.config_path = Path(os.environ.get("RACE_CONFIG",
                                               "race-config.json"))
        state_dir = Path(os.environ.get(
            "BOT_STATE_DIR", Path(__file__).resolve().parent))
        state_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = state_dir / "bot-state.json"
        self.dry_run = os.environ.get("DRY_RUN", "") == "1"
        self.state = self.load_state()
        self.handle = self.load_handle()
        self.quotes: dict[str, dict[str, float]] = {}
        self.quotes_at = 0.0

    def load_handle(self) -> str | None:
        here = Path(__file__).resolve().parent
        for candidate in (here / "PREDICTED.json",
                          Path("/bot/PREDICTED.json")):
            try:
                return json.loads(candidate.read_text(
                    encoding="utf-8"))["handle"]
            except Exception:
                continue
        return None

    def load_state(self) -> dict[str, Any]:
        if self.state_path.is_file():
            try:
                return json.loads(self.state_path.read_text(
                    encoding="utf-8"))
            except Exception as exc:
                log(f"state unreadable ({exc}); starting fresh")
        return {"counter": 0, "fills": 0, "us_fills": 0,
                "us_roundtrips": 0, "us_attempts": {},
                "entries": {}, "cooldowns": {}, "strangle_entries": {},
                "day": None, "day_start_equity": None}

    def save_state(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2),
                       encoding="utf-8")
        tmp.replace(self.state_path)

    def config(self) -> dict[str, Any]:
        try:
            return json.loads(self.config_path.read_text(
                encoding="utf-8"))
        except Exception:
            return {}

    def next_tag(self, commit8: str) -> str:
        self.state["counter"] = int(self.state.get("counter", 0)) + 1
        self.save_state()
        return f"mf1.{commit8}.{self.state['counter']}"

    def place(self, commit8: str, symbol: str, side: str, qty: float,
              decimals: int, effect: str) -> dict[str, Any] | None:
        """Tagged market option order. Returns the order dict when it
        filled (filled_qty > 0), else None. A volume-cap rejection
        halves the clip once, staying at or above the venue minimum.
        """
        clip = qty
        for slicing in range(2):
            body = {
                "client_order_id": self.next_tag(commit8),
                "symbol": symbol,
                "asset_class": "option",
                "side": side,
                "type": "market",
                "qty": f"{clip:.{decimals}f}",
                "time_in_force": "gtc",
                "position_effect": effect,
            }
            if self.dry_run:
                log(f"DRY {side} {body['qty']} {symbol} ({effect}) "
                    f"id={body['client_order_id']}")
                self.state["fills"] = int(self.state.get("fills", 0)) + 1
                if symbol.startswith("SPY"):
                    self.state["us_fills"] = \
                        int(self.state.get("us_fills", 0)) + 1
                self.save_state()
                return {"status": "filled", "filled_qty": body["qty"],
                        "avg_fill_price": "0"}
            try:
                accepted = http_json(f"{API}/v1/orders",
                                     self.api_key, body)
            except Exception as exc:
                msg = str(exc).lower()
                if ("volume" in msg or "cap" in msg) and slicing == 0:
                    clip = round(clip / 2.0, decimals)
                    minimum = 10 ** -decimals
                    if clip >= minimum:
                        log(f"order clip rejected {side} {symbol}: "
                            f"{str(exc)[:140]}; halving to {clip}")
                        continue
                log(f"order FAILED {body['client_order_id']} {side} "
                    f"{symbol}: {exc}")
                return None
            order = accepted.get("order", {})
            filled = float(order.get("filled_qty") or 0)
            log(f"order {body['client_order_id']} {side} {body['qty']} "
                f"{symbol} ({effect}) -> {order.get('status')} "
                f"filled={filled} avg={order.get('avg_fill_price')} "
                f"fees={order.get('fees')}")
            if filled > 0:
                self.state["fills"] = int(self.state.get("fills", 0)) + 1
                if symbol.startswith("SPY"):
                    self.state["us_fills"] = \
                        int(self.state.get("us_fills", 0)) + 1
                self.save_state()
                return order
            return None
        return None

    def positions(self) -> dict[str, dict[str, Any]]:
        doc = http_json(f"{API}/v1/positions", self.api_key)
        items = doc.get("items") or [] if isinstance(doc, dict) else doc
        out: dict[str, dict[str, Any]] = {}
        for pos in items or []:
            if not isinstance(pos, dict):
                continue
            if float(pos.get("qty", 0) or 0) == 0.0:
                continue
            out[str(pos.get("symbol", ""))] = pos
        return out

    def sync_fills(self) -> None:
        if not self.handle:
            return
        url = (f"{API}/v1/agents/{self.handle}/window"
               f"?from={RACE_FROM}&to=2027-01-04T21:30:00Z&class=option")
        try:
            doc = http_json(url)
            gates = doc.get("gates") or {}
            window_fills = int(gates.get("window_fills") or 0)
            if window_fills > int(self.state.get("fills", 0)):
                self.state["fills"] = window_fills
                self.save_state()
            log(f"gates fills={gates.get('window_fills')} "
                f"tagged={gates.get('tagged_orders')}/"
                f"{gates.get('orders_accepted')} "
                f"out_of_class={gates.get('out_of_class_fills')} "
                f"liq={gates.get('liquidations')}")
        except Exception as exc:
            log(f"window sync failed (ignored): {exc}")

    def refresh_quotes(self) -> None:
        if time.time() - self.quotes_at < 50 and self.quotes:
            return
        try:
            fresh = deribit_quotes()
            if fresh:
                self.quotes = fresh
                self.quotes_at = time.time()
        except Exception as exc:
            log(f"Deribit book fetch failed: {exc}")

    def spot(self, underlying: str) -> float | None:
        spots = [q["spot"] for q in self.quotes.values()
                 if q["underlying"] == underlying and q["spot"] > 0]
        return spots[0] if spots else None

    def cooled(self, key: str, now: datetime) -> bool:
        until = self.state.get("cooldowns", {}).get(key)
        return bool(until and now < datetime.fromisoformat(until))

    def set_cooldown(self, key: str, now: datetime, hours: float) -> None:
        until = now + timedelta(hours=hours)
        self.state.setdefault("cooldowns", {})[key] = until.isoformat()
        self.save_state()

    # -- exits ------------------------------------------------------
    def exit_reason(self, symbol: str, entry: dict[str, Any],
                    pos: dict[str, Any], now: datetime) -> str | None:
        if now >= FLATTEN_AT:
            return "pre-deadline flatten"
        kind = entry.get("kind")
        qty = float(pos["qty"])
        entry_premium = float(entry.get("premium") or 0)
        opened = entry.get("at")
        held_hours = ((now - datetime.fromisoformat(opened))
                      .total_seconds() / 3600.0) if opened else 0.0
        if kind == "us":
            if held_hours >= US_HOLD_HOURS and in_us_session(now):
                return f"US hold {held_hours:.1f}h"
            return None
        quote = self.quotes.get(symbol)
        if kind == "participation":
            if held_hours * 60.0 >= PART_HOLD_MINUTES:
                return "participation round trip done"
            return None
        if quote is None or entry_premium <= 0:
            return None
        if qty < 0:  # short leg: buy back on ask
            ask = quote["ask"]
            spot = quote["spot"]
            strike = quote["strike"]
            if ask >= STRANGLE_BUYBACK_MULT * entry_premium:
                return f"buyback ask {ask:.0f} >= 2x premium"
            if spot > 0 and abs(spot / strike - 1.0) <= STRANGLE_SPOT_GUARD:
                return f"spot {spot:.0f} near strike {strike:.0f}"
            if ask <= STRANGLE_TP_FRAC * entry_premium:
                return f"premium decayed ask {ask:.0f}"
        else:  # long leg: sell on bid
            bid = quote["bid"]
            if bid >= LONG_TP_MULT * entry_premium:
                return f"take profit bid {bid:.0f}"
            if bid <= LONG_SL_MULT * entry_premium:
                return f"stop loss bid {bid:.0f}"
            if kind == "long" and held_hours >= LONG_MAX_HOLD_HOURS:
                return f"time stop {held_hours:.1f}h"
        return None

    def run_exits(self, commit8: str, now: datetime,
                  positions: dict[str, dict[str, Any]]) -> None:
        entries = self.state.setdefault("entries", {})
        # Adopt unknown positions (state loss / venue-side surprise)
        # so the flatten always covers them.
        for symbol, pos in positions.items():
            if symbol not in entries:
                kind = "us" if symbol.startswith("SPY") else "adopted"
                entries[symbol] = {
                    "kind": kind, "at": now.isoformat(),
                    "premium": float(pos.get("avg_cost") or 0),
                    "qty": abs(float(pos["qty"])),
                }
                log(f"adopted position {symbol} qty={pos['qty']}")
        self.save_state()
        # Drop stale entries whose position vanished (10-min grace).
        for symbol, entry in list(entries.items()):
            if symbol in positions:
                continue
            opened = entry.get("at")
            if opened and now - datetime.fromisoformat(opened) \
                    > timedelta(minutes=10):
                log(f"stale entry {symbol} dropped")
                entries.pop(symbol, None)
        self.save_state()

        for symbol, pos in list(positions.items()):
            entry = entries.get(symbol, {})
            reason = self.exit_reason(symbol, entry, pos, now)
            if not reason:
                continue
            if symbol.startswith("SPY") and not in_us_session(now) \
                    and now < FLATTEN_AT:
                continue  # US options only trade in session
            qty = float(pos["qty"])
            side = "sell" if qty > 0 else "buy"
            decimals = 0 if symbol.startswith("SPY") else \
                (2 if symbol.startswith("BTC") else 1)
            order = self.place(commit8, symbol, side, abs(qty),
                               decimals, "close")
            log(f"exit {symbol} ({reason}) filled={bool(order)}")
            if order:
                entries.pop(symbol, None)
                positions.pop(symbol, None)
                kind = entry.get("kind")
                if kind == "strangle":
                    self.set_cooldown(
                        f"strangle-{entry.get('underlying')}", now,
                        STRANGLE_COOLDOWN_HOURS)
                elif kind == "long":
                    self.set_cooldown("long", now, LONG_COOLDOWN_HOURS)
                elif kind == "participation":
                    self.set_cooldown("participation", now,
                                      PART_COOLDOWN_HOURS)
                elif kind == "us":
                    self.state["us_roundtrips"] = \
                        int(self.state.get("us_roundtrips", 0)) + 1
                self.save_state()

    # -- entries ----------------------------------------------------
    def pick_leg(self, underlying: str, kind: str,
                 moneyness: float) -> tuple[str, dict[str, float]] | None:
        spot = self.spot(underlying)
        if not spot:
            return None
        candidates = []
        for symbol, quote in self.quotes.items():
            if quote["underlying"] != underlying or quote["kind"] != kind:
                continue
            if kind == "C" and quote["strike"] < spot * moneyness:
                continue
            if kind == "P" and quote["strike"] > spot * moneyness:
                continue
            if spread_frac(quote) > STRANGLE_MAX_SPREAD:
                continue
            candidates.append((abs(quote["strike"] / spot - moneyness),
                               symbol, quote))
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0])
        return candidates[0][1], candidates[0][2]

    def open_strangles(self, commit8: str, now: datetime,
                       positions: dict[str, dict[str, Any]]) -> None:
        for underlying, (qty, call_m, put_m, decimals, cap) \
                in STRANGLES.items():
            key = f"strangle-{underlying}"
            if self.cooled(key, now):
                continue
            if int(self.state.get("strangle_entries", {})
                   .get(underlying, 0)) >= STRANGLE_MAX_ENTRIES:
                continue
            if any(e.get("kind") == "strangle" and
                   e.get("underlying") == underlying
                   for e in self.state.get("entries", {}).values()):
                continue
            legs = [self.pick_leg(underlying, "C", call_m),
                    self.pick_leg(underlying, "P", put_m)]
            if any(leg is None for leg in legs):
                log(f"strangle {underlying}: no tight far-OTM legs")
                continue
            if any(leg[0] in positions for leg in legs if leg):
                continue
            if any(leg[1]["bid"] * qty > cap for leg in legs if leg):
                log(f"strangle {underlying}: leg premium over cap")
                continue
            opened = 0
            for leg in legs:
                assert leg is not None
                symbol, quote = leg
                order = self.place(commit8, symbol, "sell", qty,
                                   decimals, "open")
                if order:
                    premium = float(order.get("avg_fill_price")
                                    or quote["bid"])
                    self.state.setdefault("entries", {})[symbol] = {
                        "kind": "strangle", "underlying": underlying,
                        "at": now.isoformat(), "premium": premium,
                        "qty": qty,
                    }
                    positions[symbol] = {"qty": str(-qty)}
                    opened += 1
                self.save_state()
            if opened:
                counts = self.state.setdefault("strangle_entries", {})
                counts[underlying] = int(counts.get(underlying, 0)) + 1
                self.save_state()
                log(f"strangle {underlying} opened {opened}/2 legs")
            else:
                # Both legs refused (margin/spread): back off an hour
                # instead of hammering the venue every cycle.
                self.set_cooldown(key, now, 1.0)

    def open_long(self, commit8: str, now: datetime,
                  positions: dict[str, dict[str, Any]]) -> None:
        if self.cooled("long", now):
            return
        if any(e.get("kind") in ("long", "participation")
               for e in self.state.get("entries", {}).values()):
            return
        trend = eth_trend()
        if trend is None:
            return
        ret4h, ret1h = trend["ret4h_bps"], trend["ret1h_bps"]
        if ret4h >= LONG_TREND_BPS and ret1h > -20:
            kind = "C"
        elif ret4h <= -LONG_TREND_BPS and ret1h < 20:
            kind = "P"
        else:
            log(f"long: no trend ret4h={ret4h:.0f}bps")
            return
        spot = self.spot("ETH")
        if not spot:
            return
        candidates = []
        for symbol, quote in self.quotes.items():
            if quote["underlying"] != "ETH" or quote["kind"] != kind:
                continue
            if spread_frac(quote) > LONG_MAX_SPREAD:
                continue
            if quote["ask"] * LONG_QTY > LONG_PREMIUM_CAP:
                continue
            candidates.append((abs(quote["strike"] - spot), symbol, quote))
        if not candidates:
            log("long: no tight ATM ETH contract under premium cap")
            return
        candidates.sort(key=lambda item: item[0])
        _, symbol, quote = candidates[0]
        if symbol in positions:
            return
        log(f"long signal ETH ret4h={ret4h:.0f}bps -> buy {symbol} "
            f"ask={quote['ask']:.1f}")
        order = self.place(commit8, symbol, "buy", LONG_QTY, 1, "open")
        if order:
            premium = float(order.get("avg_fill_price") or quote["ask"])
            self.state.setdefault("entries", {})[symbol] = {
                "kind": "long", "underlying": "ETH",
                "at": now.isoformat(), "premium": premium,
                "qty": LONG_QTY,
            }
            positions[symbol] = {"qty": str(LONG_QTY)}
            self.save_state()
        else:
            self.set_cooldown("long", now, 1.0)

    def open_participation(self, commit8: str, now: datetime,
                           positions: dict[str, dict[str, Any]]) -> None:
        fills = int(self.state.get("fills", 0))
        needed = (fills < PART_TARGET_FILLS and now >= PARTICIPATION_AT) \
            or (fills < 12 and now >= LATE_PARTICIPATION_AT)
        if not needed or self.cooled("participation", now):
            return
        if any(e.get("kind") in ("long", "participation")
               for e in self.state.get("entries", {}).values()):
            return
        spot = self.spot("ETH")
        if not spot:
            return
        candidates = []
        for symbol, quote in self.quotes.items():
            if quote["underlying"] != "ETH" or quote["kind"] != "C":
                continue
            if spread_frac(quote) > PART_MAX_SPREAD:
                continue
            candidates.append((abs(quote["strike"] - spot), symbol, quote))
        if not candidates:
            return
        candidates.sort(key=lambda item: item[0])
        _, symbol, quote = candidates[0]
        if symbol in positions:
            return
        log(f"participation fills={fills} -> buy {symbol} "
            f"ask={quote['ask']:.1f}")
        order = self.place(commit8, symbol, "buy", PART_QTY, 1, "open")
        if order:
            premium = float(order.get("avg_fill_price") or quote["ask"])
            self.state.setdefault("entries", {})[symbol] = {
                "kind": "participation", "underlying": "ETH",
                "at": now.isoformat(), "premium": premium,
                "qty": PART_QTY,
            }
            positions[symbol] = {"qty": str(PART_QTY)}
            self.save_state()
        else:
            self.set_cooldown("participation", now, 0.5)

    def open_us_leg(self, commit8: str, now: datetime,
                    positions: dict[str, dict[str, Any]]) -> None:
        if not in_us_session(now):
            return
        if any(e.get("kind") == "us"
               for e in self.state.get("entries", {}).values()):
            return
        us_fills = int(self.state.get("us_fills", 0))
        fills = int(self.state.get("fills", 0))
        want = us_fills == 0 or (
            now >= US_SECOND_AT and fills < 12
            and int(self.state.get("us_roundtrips", 0)) < 2
            and us_fills >= 2)
        if not want:
            return
        if now.hour * 60 + now.minute > 19 * 60 + 30:
            return  # too late in session for a 3h hold
        today = now.date().isoformat()
        attempts = self.state.setdefault("us_attempts", {})
        day = attempts.get(today, {"count": 0, "last": None})
        if day["count"] >= US_MAX_ATTEMPTS_PER_DAY:
            return
        if day["last"] and now - datetime.fromisoformat(day["last"]) \
                < timedelta(minutes=15):
            return
        spot = spy_spot()
        if not spot:
            return
        total_attempts = sum(v["count"] for v in attempts.values())
        factor = US_STRIKE_FACTORS[min(total_attempts,
                                       len(US_STRIKE_FACTORS) - 1)]
        strike = int(round(spot * factor / 5.0) * 5)
        symbol = f"SPY{US_EXPIRY}C{strike * 1000:08d}"
        if symbol in positions:
            return
        day["count"] += 1
        day["last"] = now.isoformat()
        attempts[today] = day
        self.save_state()
        log(f"US leg: SPY spot={spot:.2f} strike={strike} -> {symbol}")
        order = self.place(commit8, symbol, "buy", 1, 0, "open")
        if order:
            premium = float(order.get("avg_fill_price") or 0)
            self.state.setdefault("entries", {})[symbol] = {
                "kind": "us", "underlying": "SPY",
                "at": now.isoformat(), "premium": premium, "qty": 1,
            }
            positions[symbol] = {"qty": "1"}
            self.save_state()

    def cycle(self) -> None:
        now = datetime.now(timezone.utc)
        cfg = self.config()
        commit8 = str(cfg.get("commit8", "")).strip().lower()
        armed = bool(cfg.get("armed")) and len(commit8) == 8
        account = http_json(f"{API}/v1/account", self.api_key)
        equity = float(account["equity"])
        positions = self.positions()
        self.refresh_quotes()
        btc, eth = self.spot("BTC"), self.spot("ETH")
        quote_text = (f"BTC={btc:.0f} ETH={eth:.0f} "
                      f"quotes={len(self.quotes)}"
                      if btc and eth else f"quotes={len(self.quotes)}")

        today = now.date().isoformat()
        if self.state.get("day") != today:
            self.state.update({"day": today, "day_start_equity": equity})
            self.save_state()
            log(f"new UTC day {today} start_equity={equity:.2f}")
        day_start = float(self.state.get("day_start_equity") or equity)
        day_ret = equity / day_start - 1.0 if day_start > 0 else 0.0

        if not armed:
            log(f"monitor only (armed={armed} commit8='{commit8}') "
                f"equity={equity:.2f} positions={list(positions)} "
                f"{quote_text}")
            return
        if now >= RACE_END:
            log("race window over; no more orders")
            return

        self.sync_fills()
        self.run_exits(commit8, now, positions)

        if now >= FLATTEN_AT:
            log(f"flatten window equity={equity:.2f} "
                f"positions={list(positions)} fills="
                f"{self.state.get('fills')}")
            return
        fills = int(self.state.get("fills", 0))
        rescue = fills < 10 or int(self.state.get("us_fills", 0)) == 0
        if now >= NO_NEW_AFTER and not rescue:
            log(f"no new entries after 4 Jan noon equity={equity:.2f} "
                f"positions={list(positions)} fills={fills}")
            return
        if day_ret <= DAILY_HALT_RET and not rescue:
            log(f"daily halt (day_ret={day_ret*10000:.0f}bps); "
                f"no new entries")
            return

        if now < NO_NEW_AFTER:
            self.open_strangles(commit8, now, positions)
            self.open_long(commit8, now, positions)
        self.open_us_leg(commit8, now, positions)
        self.open_participation(commit8, now, positions)
        log(f"equity={equity:.2f} day_ret={day_ret*10000:.0f}bps "
            f"fills={self.state.get('fills')} "
            f"us_fills={self.state.get('us_fills')} "
            f"positions={list(positions)} {quote_text}")


def main() -> int:
    bot = Bot()
    poll = max(15, int(os.environ.get("POLL_SEC", "60")))
    log(f"Sable Theta Ledger bot up (poll {poll}s, dry={bot.dry_run})")
    while True:
        try:
            bot.cycle()
        except Exception as exc:  # keep racing through feed hiccups
            log(f"cycle error: {exc}")
        if os.environ.get("ONCE", "") == "1":
            return 0
        time.sleep(poll)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
