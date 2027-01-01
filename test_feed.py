"""Offline deterministic price-feed checks. No downloads or trading accounts."""
from unittest import TestCase
from unittest.mock import patch
from datetime import datetime, timezone
from types import SimpleNamespace
import price_feed as pf


class Frame:
    empty = False
    ndim = 1

    def __init__(self, stamp, value):
        self.index = [datetime.fromtimestamp(stamp, tz=timezone.utc)]
        self.iloc = [19.5, value]

    def __len__(self):
        return 2

    def __getitem__(self, key):
        if key != "Close":
            raise ValueError
        return self

    def dropna(self):
        return self


class SourceTimes(TestCase):
    def test_old_poll_is_never_stamped_as_new_price(self):
        f = pf.PriceFeed()
        f.symbols = ["TEST"]
        messages = []

        def callback(name, row):
            messages.append((name, row, f._lock.locked()))

        f.subscribe(callback)
        for stamp, value in [(100, 20), (100, 20), (99, 19), (90, 21), (101, float("nan")),
                             (103, float("inf")), (110, -1), (999, 25), (120, 24)]:
            mock = SimpleNamespace(download=lambda **kw: Frame(stamp, value))
            with patch.object(pf, "yf", mock), patch.object(pf.time, "time", return_value=500):
                f._poll()
        self.assertEqual(len(messages), 2)
        self.assertFalse(any(m[2] for m in messages))
        self.assertEqual(f.get_latest("TEST"), {"price": 24, "ts": 120, "change": 4.5})
        f.unsubscribe(callback)
