"""Exercise the real HTTP server on a loopback-only ephemeral port.

Works with both MX16-control-1.0 (control-only) and MX16-price-hub-1.0
(control + price feed). Detects the deployed version from /health.
"""
from concurrent.futures import ThreadPoolExecutor
import os
import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def main():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(64)
        fd = listener.fileno()
        origin = "http://127.0.0.1:" + str(listener.getsockname()[1])

        def request(path, body=None, method=None):
            """Return (status, headers_dict, parsed_body). Never raises for HTTP errors."""
            data = None if body is None else json.dumps(body).encode()
            req = Request(origin + path, data,
                          headers={"Content-Type": "application/json"},
                          method=method)
            try:
                resp = urlopen(req, timeout=5)
                try:
                    status = resp.status
                    headers = dict(resp.headers)
                    payload = resp.read()
                finally:
                    resp.close()
            except HTTPError as e:
                try:
                    status = e.code
                    headers = dict(e.headers)
                    payload = e.read()
                finally:
                    e.close()

            parsed = None
            if payload:
                try:
                    parsed = json.loads(payload)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    parsed = payload.decode(errors="replace")
            return status, headers, parsed

        def fetch(path, body=None):
            """GET/POST that must return 200 + no-store. Returns parsed JSON."""
            status, headers, data = request(path, body)
            if status != 200:
                raise AssertionError(f"{path}: expected 200, got {status}: {data!r}")
            if headers.get("Cache-Control") != "no-store":
                raise AssertionError(f"{path}: missing Cache-Control: no-store")
            return data

        def fetch_expect(path, body, allowed_statuses):
            """POST that must return one of allowed_statuses. Returns (status, data)."""
            status, headers, data = request(path, body)
            if status not in allowed_statuses:
                raise AssertionError(
                    f"{path}: expected one of {allowed_statuses}, got {status}: {data!r}"
                )
            if headers.get("Cache-Control") != "no-store":
                raise AssertionError(f"{path}: missing Cache-Control: no-store")
            return status, data

        args = [sys.executable, "-m", "gunicorn",
                "-k", "gthread",
                "--bind", f"fd://{fd}",
                "--workers", "1", "--threads", "4", "--preload",
                "--timeout", "30", "--log-level", "warning",
                "app:app"]
        proc = subprocess.Popen(args, pass_fds=(fd,), env={**os.environ,"DO701_FEED_DISABLED":"1","DO701_AI_CHECK":"0"},
                                cwd=Path(__file__).resolve().parent,
                                stderr=subprocess.PIPE)
        try:
            # Robust startup: up to 15s (yfinance + flask_sock import can be slow)
            deadline = time.monotonic() + 15.0
            health = None
            last_error = None
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    err = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
                    raise RuntimeError(
                        f"Gunicorn exited early (code {proc.returncode}):\n{err[-2000:]}"
                    )
                try:
                    status, _, data = request("/health")
                    if status == 200 and isinstance(data, dict) and data.get("ok"):
                        health = data
                        break
                    last_error = f"status={status} body={data!r}"
                except (URLError, TimeoutError, ConnectionError) as e:
                    last_error = str(e)
                time.sleep(0.2)

            if health is None:
                if proc.poll() is not None:
                    err = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
                    raise RuntimeError(
                        f"Gunicorn exited (code {proc.returncode}):\n{err[-2000:]}"
                    )
                raise RuntimeError(f"/health unreachable after 15s: {last_error}")

            # Detect version — works with either deployed app.py
            version = health["version"]
            if version in ("MX16-price-hub-1.0", "DO701-hub-1.1", "DO701-hub-1.2", "DO701-hub-1.3", "DO701-hub-1.5", "DO701-hub-1.6", "DO701-hub-1.7"):
                expected_feed = "yahoo"
                has_price_hub = True
            elif version == "MX16-control-1.0":
                expected_feed = "none"
                has_price_hub = False
            else:
                raise AssertionError(f"Unknown server version: {version!r}")

            if health.get("priceFeed") != expected_feed:
                raise AssertionError(
                    f"/health priceFeed={health.get('priceFeed')!r}, expected {expected_feed!r}"
                )
            if health.get("cloudExecution") is not False:
                raise AssertionError("/health cloudExecution must be False")
            if health.get("sessionConnected") is not False:
                raise AssertionError("/health sessionConnected must be False")

            # Concurrency test: 24 requests across 4 threads
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(fetch, ["/health", "/status"] * 12))
            for r in results:
                if r.get("priceFeed") != expected_feed:
                    raise AssertionError(
                        f"concurrent priceFeed={r.get('priceFeed')!r}, expected {expected_feed!r}"
                    )
                if r.get("sessionConnected") is not False:
                    raise AssertionError("concurrent sessionConnected must be False")

            # /status must not leak amount
            status_data = fetch("/status")
            if "amount" in status_data:
                raise AssertionError("/status must not contain 'amount'")

            # /sync-session: valid POST → 200, OPTIONS → 204
            legacy = fetch("/sync-session", {
                "scope": "preferences-only",
                "accountType": "demo",
                "amount": 5,
            })
            if not legacy.get("ok") or legacy.get("sessionConnected") is not False:
                raise AssertionError(f"/sync-session returned {legacy!r}")

            opt_status, _, _ = request("/sync-session", method="OPTIONS")
            if opt_status != 204:
                raise AssertionError(f"OPTIONS /sync-session: expected 204, got {opt_status}")

            # /api/v1/strategy GET
            state = fetch("/api/v1/strategy")
            if not state.get("ok"):
                raise AssertionError(f"/api/v1/strategy GET: {state!r}")
            if not isinstance(state.get("revision"), str) or len(state["revision"]) != 32:
                raise AssertionError(f"/api/v1/strategy revision invalid: {state.get('revision')!r}")
            if state.get("plan") not in ("trend_break_psar", "qmoving",
                                         "real_breakout", "sum_reasons"):
                raise AssertionError(f"/api/v1/strategy plan invalid: {state.get('plan')!r}")
            if state.get("cloudExecution") is not False:
                raise AssertionError("/api/v1/strategy cloudExecution must be False")

            # /api/v1/strategy POST without auth → 401 or 503
            fetch_expect(
                "/api/v1/strategy",
                {"revision": state["revision"], "plan": "qmoving",
                 "paused": False, "hours": 1},
                {401, 503},
            )

            # /api/signal
            sig = fetch("/api/signal")
            if sig.get("decision") != "WAIT" or sig.get("cloudExecution") is not False:
                raise AssertionError(f"/api/signal unexpected: {sig!r}")

            # Price-hub specific endpoints
            if has_price_hub:
                sym = fetch("/api/symbols")
                if not sym.get("ok") or not isinstance(sym.get("symbols"), list):
                    raise AssertionError(f"/api/symbols invalid: {sym!r}")

                sess_status, sess_data = fetch_expect(
                    "/api/session", {"device": "check-server-test"}, {200, 503}
                )
                if sess_status == 200:
                    if not sess_data.get("ok") or not sess_data.get("token"):
                        raise AssertionError(f"/api/session 200 without token: {sess_data!r}")
                else:  # 503 — secret not configured
                    if "MX16_SESSION_SECRET" not in str(sess_data.get("error", "")):
                        raise AssertionError(f"/api/session 503 unexpected: {sess_data!r}")

            # Security headers
            _, sec_headers, _ = request("/health")
            for header, expected in (
                ("X-Content-Type-Options", "nosniff"),
                ("X-Frame-Options", "DENY"),
                ("Referrer-Policy", "no-referrer"),
                ("X-Robots-Tag", "noindex"),
            ):
                if sec_headers.get(header) != expected:
                    raise AssertionError(
                        f"Security header {header}={sec_headers.get(header)!r}, expected {expected!r}"
                    )
            if "default-src 'none'" not in sec_headers.get("Content-Security-Policy", ""):
                raise AssertionError("Missing CSP default-src 'none'")

            # /admin (HTML)
            admin_status, admin_headers, _ = request("/admin")
            if admin_status != 200:
                raise AssertionError(f"/admin: expected 200, got {admin_status}")
            if "text/html" not in admin_headers.get("Content-Type", ""):
                raise AssertionError(
                    f"/admin Content-Type: {admin_headers.get('Content-Type')!r}"
                )

            extras = ", /api/symbols, /api/session" if has_price_hub else ""
            print(
                f"PASS: version={version}, priceFeed={expected_feed}, "
                f"24 concurrent health/status, /sync-session POST+OPTIONS, "
                f"/api/v1/strategy GET+POST, /api/signal, /admin, "
                f"security headers{extras}"
            )
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            if proc.stderr:
                try:
                    proc.stderr.close()
                except Exception:
                    pass


if __name__ == "__main__":
    main()
