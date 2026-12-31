"""Price fetcher + broadcaster (Yahoo Finance)."""
import logging
import os
import threading
import time

try:
    import yfinance as yf
except ImportError:
    yf = None

log = logging.getLogger(__name__)

DEFAULT_SYMBOLS = ["KFH.KW", "NBK.KW", "ZAIN.KW", "BURG.KW", "HUMK.KW"]
POLL_INTERVAL = float(os.getenv("MX16_POLL_INTERVAL", "30"))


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
        )
        if df is None or df.empty:
            return
        close = df["Close"]
        now = int(time.time())
        entries = {}
        if getattr(close, "ndim", 1) == 1:
            sym = self.symbols[0]
            series = close.dropna()
            if len(series) >= 2:
                entries[sym] = (float(series.iloc[-1]), float(series.iloc[-2]))
        else:
            for sym in self.symbols:
                if sym not in close.columns:
                    continue
                series = close[sym].dropna()
                if len(series) >= 2:
                    entries[sym] = (float(series.iloc[-1]), float(series.iloc[-2]))
        if not entries:
            return
        with self._lock:
            for sym, (price, prev) in entries.items():
                entry = {"price": price, "change": price - prev, "ts": now}
                self.latest[sym] = entry
                for fn in list(self.subscribers):
                    try:
                        fn(sym, entry)
                    except Exception:
                        log.exception("Subscriber failed")


feed = PriceFeed()
