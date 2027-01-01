"""Price fetcher + broadcaster (Yahoo Finance)."""
import logging
import math
import os
import threading
import time

try:
    import yfinance as yf
except ImportError:
    yf = None

log = logging.getLogger(__name__)

DEFAULT_SYMBOLS = ["KFH.KW", "NBK.KW", "ZAIN.KW", "BURG.KW", "HUMK.KW"]
try:
    interval = float(os.getenv("MX16_POLL_INTERVAL", "30"))
except ValueError:
    interval = 30
POLL_INTERVAL = max(15, min(interval, 3600)) if math.isfinite(interval) else 30


def _symbols():
    raw = os.getenv("MX16_SYMBOLS", "")
    if not raw:
        return list(DEFAULT_SYMBOLS)
    return [s.strip() for s in raw.split(",") if s.strip()]


class PriceFeed:
    def __init__(self):
        self.symbols = _symbols()
        self.latest = {}
        self.subscribers = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if yf is None:
            log.warning("yfinance not installed; price feed disabled")
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def subscribe(self, fn):
        with self._lock:
            self.subscribers.add(fn)

    def unsubscribe(self, fn):
        with self._lock:
            self.subscribers.discard(fn)

    def get_latest(self, symbol=None):
        with self._lock:
            if symbol:
                return self.latest.get(symbol)
            return dict(self.latest)

    def _run(self):
        while not self._stop.is_set():
            try:
                self._poll()
            except Exception:
                log.exception("Price poll failed")
            self._stop.wait(POLL_INTERVAL)

    def _poll(self):
        if not self.symbols:
            return
        df = yf.download(
            tickers=" ".join(self.symbols),
            period="5d",
            interval="5m",
            progress=False,
            auto_adjust=False,
            threads=False,
            timeout=8,
            ignore_tz=False,
        )
        if df is None or df.empty:
            return
        close = df["Close"]
        now = int(time.time())
        changes = {}
        for sym in self.symbols:
            if getattr(close, "ndim", 1) == 1:
                if len(self.symbols) != 1:
                    return
                series = close.dropna()
            elif sym in close.columns:
                series = close[sym].dropna()
            else:
                continue
            if len(series) < 2:
                continue
            last = series.index[-1]
            if getattr(last, "tzinfo", None) is None:
                continue
            ts = int(last.timestamp())
            price, prev = float(series.iloc[-1]), float(series.iloc[-2])
            if ts <= 0 or ts > now + 2 or not all(math.isfinite(x) and x > 0 for x in (price, prev)):
                continue
            # Source time stays unchanged on stale polls, weekends and market closures.
            changes[sym] = {"price": price, "change": price - prev, "ts": ts}
        pending = []
        with self._lock:
            for sym, entry in changes.items():
                old = self.latest.get(sym)
                if old and (entry == old or entry["ts"] < old["ts"]):
                    continue
                self.latest[sym] = entry
                pending.append((sym, entry))
            listeners = tuple(self.subscribers)
        # Never hold the price-cache lock during I/O.
        for sym, entry in pending:
            for fn in listeners:
                try:
                    fn(sym, entry.copy())
                except Exception:
                    log.exception("Subscriber failed")


feed = PriceFeed()
