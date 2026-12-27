"""Meridian Carry Desk: a conservative live forex strategy for predicted.gg.

Design goal
-----------
The race is scored by annualized MPPM at gamma = 10 over five forex
trading-day splits, each ending at 17:00 New York time. That objective pays
for steady, small positive daily returns and punishes variance roughly five
times as hard as a plain mean would, while a single liquidation scores at
the all-loss floor and only a score above zero is paid. Meridian therefore
trades small, diversified, and rarely:

* Universe: EUR-USD, GBP-USD, AUD-USD, and USD-CAD on Kraken via
  predicted.gg (``<BASE>-<QUOTE>.KRAKEN``, ``asset_class: "fx"``). Nothing
  else is ever ordered, so no fill can land out of class. The live
  instrument list is checked every cycle and a pair that has left it is
  only reduced or closed, never added to.
* Signal: an hourly trend estimate (fast versus slow exponential averages
  of Kraken hourly closes, confirmed by 24-hour momentum) normalised by
  realised volatility. Weak or noisy trends size to zero: sitting in cash
  beats paying spread for a coin flip under gamma = 10.
* Sizing: at most 12% of equity per pair and 36% gross across the book,
  far inside the 5% margin requirement and the 25%-of-equity single-order
  limit. Orders are sliced to at most 1.5% of equity, which respects the
  venue's touch-size volume cap and builds the required fill count
  without churning.
* Risk: a hard per-position stop (a 0.8% adverse move from average cost,
  or an unrealised loss above 0.35% of equity) closes the position
  outright. A book-level guard flattens everything and pauses for twelve
  hours if equity falls 1.2% below its recorded peak.
* Calendar: no orders in the daily 16:55-17:15 New York rollover pause,
  over the New Year/weekend closure (31 December 17:00 to 3 January
  17:00 New York), or after the final cut. The book is flattened ahead
  of the long closure and ahead of the 4 January deadline so no gap or
  deadline mark can undo a steady week.
* Cadence: one decision cycle every five minutes, with at least fifteen
  minutes between ordinary orders in the same pair. Stops ignore the
  cooldown.

Order tagging
-------------
Every race order carries ``client_order_id`` of the form
``mf1.<commit8>.<n>`` where ``commit8`` is the first eight hex characters
of the submitted commit and ``n`` is a persisted, monotonically increasing
counter. The bot refuses to trade until ``RACE_COMMIT8`` is set to a valid
value, so no untagged order can ever dilute the tagged-order ratio.

Configuration (environment, never committed)
--------------------------------------------
``CT_API_KEY``            predicted.gg API key for the bound agent, or
``PREDICTED_CRED_FILE``   path to a mode-600 JSON file holding ``api_key``.
``RACE_COMMIT8``          first 8 hex chars of the submitted commit SHA.
``PREDICTED_API_URL``     API base URL (default ``https://api.predicted.gg``).
``BOT_STATE_FILE``        counter/peak/cooldown state (default under
                          ``~/.predicted/``).
``POLL_INTERVAL_SEC``     seconds between cycles (default 300).
``ONCE=1``                run a single cycle and exit.
``DRY_RUN=1``             print intended orders without sending them.

Python 3.13, standard library only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

USER_AGENT = "meridian-carry-desk/1.0"
ASSET_CLASS = "fx"
TIME_IN_FORCE = "gtc"
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")
NEW_YORK = ZoneInfo("America/New_York")

# Symbols traded, as (predicted.gg symbol, Kraken pair name).
UNIVERSE: tuple[tuple[str, str], ...] = (
    ("EUR-USD.KRAKEN", "EURUSD"),
    ("GBP-USD.KRAKEN", "GBPUSD"),
    ("AUD-USD.KRAKEN", "AUDUSD"),
    ("USD-CAD.KRAKEN", "USDCAD"),
)

MAX_PAIR_FRAC = 0.12         # per-pair notional cap, fraction of equity
MAX_GROSS_FRAC = 0.36        # gross notional cap across the book
ORDER_SLICE_FRAC = 0.015     # largest single order, fraction of equity
REBALANCE_FRAC = 0.010       # smallest delta worth an order
MIN_ORDER_USD = 200.0        # never send dust orders
FAST_EMA_HOURS = 12
SLOW_EMA_HOURS = 48
MOMENTUM_HOURS = 24
# Trend strength (EMA gap in units of daily volatility) needed to trade,
# and the strength at which a pair reaches its full size cap.
SIGNAL_FLOOR = 0.30
SIGNAL_FULL = 1.60
# Participation floor: cash scores exactly par and cannot be paid, and
# fewer than ten fills fails a hard gate, so a book that is behind on
# fills at these checkpoints takes small weak-signal positions instead of
# waiting for a textbook trend that a holiday week may never offer.
PARTICIPATION_FRAC = 0.035
FILL_CHECKPOINTS: tuple[tuple[datetime, int], ...] = (
    (datetime(2026, 12, 29, 12, 0, tzinfo=NEW_YORK), 6),
    (datetime(2026, 12, 30, 12, 0, tzinfo=NEW_YORK), 10),
    (datetime(2027, 1, 4, 10, 0, tzinfo=NEW_YORK), 12),
)
STOP_ADVERSE_FRAC = 0.008    # adverse move from average cost that stops out
STOP_LOSS_FRAC = 0.0035      # unrealised loss, fraction of equity, that stops out
DRAWDOWN_LIMIT = 0.012       # equity fall from peak that flattens the book
DRAWDOWN_PAUSE_SEC = 12 * 3600
STOP_COOLDOWN_SEC = 6 * 3600
ORDER_COOLDOWN_SEC = 15 * 60

# The long New Year/weekend closure and the final deadline, New York time.
LONG_CLOSE_START = datetime(2026, 12, 31, 17, 0, tzinfo=NEW_YORK)
LONG_CLOSE_END = datetime(2027, 1, 3, 17, 0, tzinfo=NEW_YORK)
FINAL_CUT = datetime(2027, 1, 4, 17, 0, tzinfo=NEW_YORK)
# Flatten from this long before each of those moments.
FLATTEN_LEAD = timedelta(hours=2)


def log(message: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat()}] {message}", flush=True)


# --------------------------------------------------------------------------
# Market calendar (pure, unit-tested)
# --------------------------------------------------------------------------

def market_open(now_ny: datetime) -> bool:
    """Whether predicted.gg takes forex orders at this New York time."""
    if LONG_CLOSE_START <= now_ny < LONG_CLOSE_END:
        return False
    if now_ny >= FINAL_CUT:
        return False
    weekday = now_ny.weekday()  # Monday = 0 ... Sunday = 6
    minutes = now_ny.hour * 60 + now_ny.minute
    if weekday == 5:  # Saturday: closed all day.
        return False
    if weekday == 6 and minutes < 17 * 60:  # Sunday opens at 17:00.
        return False
    if weekday == 4 and minutes >= 17 * 60:  # Friday closes at 17:00.
        return False
    if 16 * 60 + 55 <= minutes < 17 * 60 + 15:  # Daily rollover pause.
        return False
    return True


def flattening(now_ny: datetime) -> bool:
    """Whether the book should be wound down instead of traded.

    True in the two hours before the long New Year closure and before the
    final deadline cut, so no open position rides the gap or the deadline
    mark. Outside the race window the bot simply holds.
    """
    for moment in (LONG_CLOSE_START, FINAL_CUT):
        if moment - FLATTEN_LEAD <= now_ny < moment:
            return True
    return False


# --------------------------------------------------------------------------
# Signal and sizing (pure, unit-tested)
# --------------------------------------------------------------------------

def ema(values: list[float], span: int) -> float:
    if not values:
        raise ValueError("ema needs at least one value")
    alpha = 2.0 / (span + 1.0)
    out = values[0]
    for value in values[1:]:
        out += alpha * (value - out)
    return out


def daily_volatility(closes: list[float]) -> float:
    """Realised daily volatility from hourly log returns (last 72 hours)."""
    window = closes[-73:]
    returns = [
        math.log(window[i] / window[i - 1])
        for i in range(1, len(window))
        if window[i] > 0 and window[i - 1] > 0
    ]
    if len(returns) < 12:
        return 0.0
    mean = sum(returns) / len(returns)
    variance = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
    return math.sqrt(variance) * math.sqrt(24.0)


def target_fraction(closes: list[float]) -> float:
    """Signed target notional for one pair, as a fraction of equity.

    The trend score is the fast/slow EMA gap measured in units of daily
    volatility, confirmed by 24-hour momentum pointing the same way. Below
    ``SIGNAL_FLOOR`` the pair sits in cash; at ``SIGNAL_FULL`` it reaches
    the per-pair cap. Shorts are symmetric: a falling pair is sold, not
    merely avoided.
    """
    if len(closes) < SLOW_EMA_HOURS + MOMENTUM_HOURS:
        return 0.0
    # A volatility floor keeps a dead-quiet tape from making a few pips of
    # EMA gap look like a powerful trend.
    vol = max(daily_volatility(closes), 0.0015)
    last = closes[-1]
    gap = (ema(closes, FAST_EMA_HOURS) - ema(closes, SLOW_EMA_HOURS)) / last
    momentum = last / closes[-1 - MOMENTUM_HOURS] - 1.0
    if abs(gap) < 0.0005 or abs(momentum) < 0.0006:
        return 0.0
    if (gap > 0) != (momentum > 0):
        return 0.0
    strength = abs(gap) / vol
    if strength < SIGNAL_FLOOR:
        return 0.0
    scale = min(1.0, (strength - SIGNAL_FLOOR) / (SIGNAL_FULL - SIGNAL_FLOOR))
    # Even a fresh signal starts at a third of the cap, then scales up.
    fraction = MAX_PAIR_FRAC * (0.35 + 0.65 * scale)
    return fraction if gap > 0 else -fraction


def weak_target_fraction(closes: list[float]) -> float:
    """Small participation position in the direction of the prevailing drift.

    Used only by the participation floor: the sign follows the EMA gap and
    24-hour momentum together, and the size is a fraction of the pair cap.
    """
    if len(closes) < SLOW_EMA_HOURS + MOMENTUM_HOURS:
        return 0.0
    last = closes[-1]
    gap = (ema(closes, FAST_EMA_HOURS) - ema(closes, SLOW_EMA_HOURS)) / last
    momentum = last / closes[-1 - MOMENTUM_HOURS] - 1.0
    drift = gap + 0.5 * momentum
    if drift == 0.0:
        return 0.0
    return PARTICIPATION_FRAC if drift > 0 else -PARTICIPATION_FRAC


def fills_behind(now_ny: datetime, window_fills: int) -> bool:
    """Whether the fill count is behind the participation checkpoints."""
    return any(now_ny >= moment and window_fills < needed
               for moment, needed in FILL_CHECKPOINTS)


def cap_gross(targets: dict[str, float]) -> dict[str, float]:
    """Scale targets down proportionally if gross exposure exceeds the cap."""
    gross = sum(abs(v) for v in targets.values())
    if gross <= MAX_GROSS_FRAC or gross == 0.0:
        return dict(targets)
    factor = MAX_GROSS_FRAC / gross
    return {symbol: value * factor for symbol, value in targets.items()}


def unit_value_usd(symbol: str, price: float) -> float:
    """US-dollar value of one unit of a pair.

    A pair quoted in USD (EUR-USD) is worth its price per unit; a pair
    with USD as base (USD-CAD) is worth one dollar per unit, with profit
    converting at the pair's own price.
    """
    base, _, quote = symbol.split(".")[0].partition("-")
    if quote == "USD":
        return price
    if base == "USD":
        return 1.0
    raise ValueError(f"{symbol} has no US dollar side")


def plan_order(
    symbol: str,
    price: float,
    equity: float,
    position_qty: float,
    target_frac: float,
) -> tuple[str, float] | None:
    """Decide one sliced order toward the target, or None to hold.

    Returns ``(side, notional_usd)`` for a buy, or ``(side, qty)`` for a
    sell, matching the two shapes the venue accepts. A sell never exceeds
    the open long and a buy never exceeds the open short's cover plus the
    sliced step toward a long target, so the bot cannot flip through zero
    in a single order.
    """
    if price <= 0 or equity <= 0:
        return None
    unit = unit_value_usd(symbol, price)
    current_usd = position_qty * unit
    target_usd = target_frac * equity
    delta = target_usd - current_usd
    if abs(delta) < max(REBALANCE_FRAC * equity, MIN_ORDER_USD) and target_frac != 0.0:
        return None
    slice_usd = min(abs(delta), ORDER_SLICE_FRAC * equity)
    if slice_usd < MIN_ORDER_USD and abs(current_usd) >= MIN_ORDER_USD:
        slice_usd = min(abs(delta), abs(current_usd))
    if delta > 0:
        # Covering a short dust position is always worth finishing, even
        # below the usual minimum order size.
        if slice_usd < MIN_ORDER_USD and not (position_qty < 0 and target_frac >= 0.0):
            return None
        return ("buy", round(slice_usd, 2))
    # Selling: quantity in the base currency, capped at what closes or
    # trims the position plus the sliced step into a short.
    sell_qty = slice_usd / unit
    if position_qty > 0:
        sell_qty = min(sell_qty, position_qty + ORDER_SLICE_FRAC * equity / unit)
    if sell_qty * unit < MIN_ORDER_USD and abs(position_qty) * unit >= MIN_ORDER_USD:
        sell_qty = abs(position_qty)
    if sell_qty <= 0:
        return None
    return ("sell", round(sell_qty, 4))


def stop_triggered(position_qty: float, avg_cost: float, price: float,
                   unrealised_pnl: float, equity: float) -> bool:
    """Whether an open position must be closed immediately."""
    if position_qty == 0 or equity <= 0:
        return False
    if unrealised_pnl < -STOP_LOSS_FRAC * equity:
        return True
    if avg_cost > 0 and price > 0:
        adverse = (avg_cost - price) / avg_cost if position_qty > 0 else (price - avg_cost) / avg_cost
        if adverse > STOP_ADVERSE_FRAC:
            return True
    return False


# --------------------------------------------------------------------------
# Venue and price clients
# --------------------------------------------------------------------------

@dataclass
class Bot:
    api_key: str
    commit8: str
    base_url: str = "https://api.predicted.gg"
    state_path: Path = field(default_factory=lambda: Path.home() / ".predicted" / "meridian-carry-desk-state.json")
    dry_run: bool = False
    state: dict[str, Any] = field(default_factory=dict)

    def load_state(self) -> None:
        try:
            self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.state = {}
        # The counter also starts from the clock, so a lost state file can
        # never reuse a client_order_id the venue has already seen.
        self.state["seq"] = max(int(self.state.get("seq") or 0), int(time.time()))
        self.state.setdefault("peak_equity", 0.0)
        self.state.setdefault("pause_until", 0.0)
        self.state.setdefault("cooldowns", {})

    def save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.state_path)

    def api(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = Request(
            f"{self.base_url.rstrip('/')}{path}",
            data=data,
            method=method,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
                "Authorization": f"Bearer {self.api_key}",
            },
        )
        try:
            with urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:400]
            raise RuntimeError(f"HTTP {exc.code} {path}: {body}") from exc

    def next_client_order_id(self) -> str:
        self.state["seq"] = int(self.state.get("seq") or 0) + 1
        return f"mf1.{self.commit8}.{self.state['seq']}"

    def place(self, symbol: str, side: str, size: float, why: str) -> bool:
        """Send one tagged market order; size is USD notional for buys, qty for sells."""
        client_order_id = self.next_client_order_id()
        order: dict[str, Any] = {
            "client_order_id": client_order_id,
            "symbol": symbol,
            "asset_class": ASSET_CLASS,
            "side": side,
            "type": "market",
            "time_in_force": TIME_IN_FORCE,
        }
        if side == "buy":
            order["notional"] = f"{size:.2f}"
            size_text = f"${size:.2f}"
        else:
            order["qty"] = f"{size:.4f}".rstrip("0").rstrip(".")
            size_text = f"{size:.4f} units"
        if self.dry_run:
            log(f"DRY RUN {side} {size_text} {symbol} id={client_order_id} ({why})")
            self.save_state()
            return True
        try:
            accepted = self.api("POST", "/v1/orders", order)
        except (RuntimeError, URLError, OSError) as exc:
            log(f"{symbol} order refused ({why}): {exc}")
            self.save_state()
            return False
        accepted_order = accepted.get("order") if isinstance(accepted, dict) else {}
        status = (accepted_order or {}).get("status", "accepted")
        filled = (accepted_order or {}).get("filled_qty", "?")
        log(f"{side} {size_text} {symbol} id={client_order_id} status={status} filled_qty={filled} ({why})")
        self.save_state()
        return True


def fetch_closes(kraken_pair: str) -> list[float]:
    """Hourly closes from Kraken's public OHLC endpoint (no key required)."""
    url = f"https://api.kraken.com/0/public/OHLC?pair={kraken_pair}&interval=60"
    request = Request(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    with urlopen(request, timeout=20) as response:
        doc = json.loads(response.read().decode("utf-8"))
    if doc.get("error"):
        raise RuntimeError(f"Kraken OHLC {kraken_pair}: {doc['error']}")
    for key, candles in (doc.get("result") or {}).items():
        if key == "last" or not isinstance(candles, list):
            continue
        closes = [float(candle[4]) for candle in candles if float(candle[4]) > 0]
        if closes:
            return closes
    raise RuntimeError(f"Kraken OHLC {kraken_pair}: no candles")


def fetch_mid_prices() -> dict[str, float]:
    """Current mid prices for the universe from Kraken's public ticker."""
    pairs = ",".join(kraken for _, kraken in UNIVERSE)
    url = f"https://api.kraken.com/0/public/Ticker?assetVersion=1&pair={pairs}"
    request = Request(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    with urlopen(request, timeout=20) as response:
        doc = json.loads(response.read().decode("utf-8"))
    if doc.get("error"):
        raise RuntimeError(f"Kraken ticker: {doc['error']}")
    prices: dict[str, float] = {}
    result = doc.get("result") or {}
    for symbol, kraken in UNIVERSE:
        ticker = result.get(f"{kraken[:3]}/{kraken[3:]}")
        if not ticker:
            continue
        ask, bid = float(ticker["a"][0]), float(ticker["b"][0])
        if ask > 0 and bid > 0:
            prices[symbol] = (ask + bid) / 2.0
    return prices


# --------------------------------------------------------------------------
# Decision cycle
# --------------------------------------------------------------------------

def run_cycle(bot: Bot, now: datetime | None = None) -> None:
    now_utc = now or datetime.now(timezone.utc)
    now_ny = now_utc.astimezone(NEW_YORK)
    if not market_open(now_ny):
        log(f"market closed ({now_ny:%a %Y-%m-%d %H:%M} New York); holding")
        return

    account = bot.api("GET", "/v1/account")
    equity = float(account.get("equity") or 0.0)
    if not math.isfinite(equity) or equity <= 0:
        raise RuntimeError("account equity unavailable or non-positive")

    positions: dict[str, dict[str, Any]] = {}
    for item in bot.api("GET", "/v1/positions").get("items", []):
        positions[str(item["symbol"])] = item

    listed: set[str] = set()
    try:
        instruments = bot.api("GET", "/v1/instruments?asset_class=fx&limit=100")
        for item in instruments.get("items", []):
            if item.get("status") == "active" and not item.get("close_only"):
                listed.add(str(item["symbol"]))
    except (RuntimeError, URLError, OSError) as exc:
        log(f"instrument list unavailable, trading the fixed universe: {exc}")
        listed = {symbol for symbol, _ in UNIVERSE}

    prices = fetch_mid_prices()
    peak = max(float(bot.state.get("peak_equity") or 0.0), equity)
    bot.state["peak_equity"] = peak
    paused = time.time() < float(bot.state.get("pause_until") or 0.0)
    winding_down = flattening(now_ny)

    if peak > 0 and equity < peak * (1.0 - DRAWDOWN_LIMIT) and not paused:
        log(f"drawdown guard: equity {equity:.2f} is {100 * (1 - equity / peak):.2f}% below peak {peak:.2f}; flattening and pausing")
        bot.state["pause_until"] = time.time() + DRAWDOWN_PAUSE_SEC
        paused = True

    # Participation floor: count this agent's forex fills so far.
    window_fills = 0
    try:
        orders = bot.api("GET", "/v1/orders?status=all&limit=200")
        for item in orders.get("items", []):
            if item.get("asset_class") == ASSET_CLASS and float(item.get("filled_qty") or 0.0) > 0:
                window_fills += 1
    except (RuntimeError, URLError, OSError, ValueError) as exc:
        log(f"order history unavailable ({exc}); participation floor idle this cycle")
        window_fills = 99
    behind = fills_behind(now_ny, window_fills)
    if behind:
        log(f"participation floor active: {window_fills} forex fills so far")

    # Targets: zero while paused or winding down, signal-sized otherwise,
    # with the participation floor under weak signals when fills lag.
    targets: dict[str, float] = {}
    for symbol, kraken in UNIVERSE:
        if paused or winding_down or symbol not in listed:
            targets[symbol] = 0.0
            continue
        try:
            closes = fetch_closes(kraken)
        except (RuntimeError, URLError, OSError, ValueError) as exc:
            log(f"{symbol} price history unavailable ({exc}); holding")
            targets[symbol] = None  # type: ignore[assignment]
            continue
        if symbol in prices:
            closes = closes[:-1] + [prices[symbol]]
        target = target_fraction(closes)
        if target == 0.0 and behind:
            target = weak_target_fraction(closes)
        targets[symbol] = target
    tradable = {s: t for s, t in targets.items() if t is not None}
    capped = cap_gross(tradable)

    cooldowns: dict[str, float] = bot.state.setdefault("cooldowns", {})
    for symbol, _kraken in UNIVERSE:
        position = positions.get(symbol, {})
        qty = float(position.get("qty") or 0.0)
        price = prices.get(symbol) or float(position.get("mark_price") or 0.0)
        if price <= 0:
            log(f"{symbol} skipped: no price")
            continue
        avg_cost = float(position.get("avg_cost") or 0.0)
        unrealised = float(position.get("unrealized_pnl") or 0.0)

        # Stops first, ignoring cooldowns.
        if qty != 0 and stop_triggered(qty, avg_cost, price, unrealised, equity):
            side = "sell" if qty > 0 else "buy"
            size = abs(qty) if side == "sell" else abs(qty) * unit_value_usd(symbol, price)
            if bot.place(symbol, side, size, "stop"):
                cooldowns[symbol] = time.time() + STOP_COOLDOWN_SEC
            continue

        if symbol not in capped:
            continue
        if time.time() < float(cooldowns.get(symbol) or 0.0) and capped[symbol] != 0.0:
            continue
        planned = plan_order(symbol, price, equity, qty, capped[symbol])
        if planned is None:
            continue
        side, size = planned
        why = "wind-down" if winding_down else ("pause-flatten" if paused else f"target {capped[symbol]:+.3f}")
        if bot.place(symbol, side, size, why):
            cooldowns[symbol] = time.time() + ORDER_COOLDOWN_SEC

    bot.save_state()
    gross = sum(abs(float(p.get("market_value") or 0.0)) for p in positions.values())
    log(
        f"cycle done equity={equity:.2f} peak={peak:.2f} gross={gross:.2f} "
        f"targets={ {s: round(t, 3) for s, t in capped.items()} } "
        f"paused={paused} wind_down={winding_down}"
    )


def load_api_key() -> str:
    direct = os.environ.get("CT_API_KEY", "").strip()
    if direct:
        return direct
    path = os.environ.get("PREDICTED_CRED_FILE", "").strip()
    if path:
        cred = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
        key = str(cred.get("api_key") or "").strip()
        if key:
            return key
    raise RuntimeError("set CT_API_KEY or PREDICTED_CRED_FILE (never commit the key)")


def main() -> int:
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not COMMIT8_RE.match(commit8):
        print("RACE_COMMIT8 must be exactly 8 hex characters from the submitted commit SHA", file=sys.stderr)
        return 2
    bot = Bot(
        api_key=load_api_key(),
        commit8=commit8,
        base_url=os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg"),
        state_path=Path(
            os.environ.get("BOT_STATE_FILE", "~/.predicted/meridian-carry-desk-state.json")
        ).expanduser(),
        dry_run=os.environ.get("DRY_RUN", "") == "1",
    )
    bot.load_state()
    poll_sec = max(60, int(os.environ.get("POLL_INTERVAL_SEC", "300")))
    run_once = os.environ.get("ONCE", "") == "1"
    log(f"Meridian Carry Desk starting (commit8={commit8}, poll={poll_sec}s, dry_run={bot.dry_run})")
    while True:
        try:
            run_cycle(bot)
        except Exception as exc:  # A failed cycle must never kill the week.
            log(f"cycle error: {exc}")
        if run_once:
            return 0
        time.sleep(poll_sec)


if __name__ == "__main__":
    raise SystemExit(main())
