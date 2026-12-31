"""Exercise the real HTTP server on a loopback-only ephemeral port (Linux/macOS)."""
from concurrent.futures import ThreadPoolExecutor
import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import URLError

def main():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(64)
        fd = listener.fileno()
        origin = "http://127.0.0.1:" + str(listener.getsockname()[1])
        def fetch(path, body=None):
            data = None if body is None else json.dumps(body).encode()
            req = Request(origin + path, data, headers={"Content-Type": "application/json"})
            with urlopen(req, timeout=5) as response:
                if response.status != 200 or response.headers.get("Cache-Control") != "no-store":
                    raise AssertionError("Unexpected status or cache policy")
                return json.load(response)
        args = [sys.executable,"-m","gunicorn","--bind",f"fd://{fd}","--workers","1",
                "--threads","4","--timeout","30","--log-level","warning","app:app"]
        proc = subprocess.Popen(args, pass_fds=(fd,), cwd=Path(__file__).resolve().parent)
        try:
            for _ in range(3):
                if proc.poll() is not None:
                    raise RuntimeError("Gunicorn failed during startup")
                try:
                    response = fetch("/health")
                    break
                except (URLError, TimeoutError):
                    time.sleep(.2)
            else:
                raise RuntimeError("Health endpoint unreachable")
            assert response["ok"] and not response["cloudExecution"]
            assert response["version"] == "MX16-control-1.0"
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(fetch, ["/health","/status"]*12))
            assert all(r["ok"] and r["priceFeed"]=="none" and not r["sessionConnected"] for r in results)
            legacy=fetch("/sync-session", {"scope":"preferences-only","accountType":"demo","amount":5})
            assert legacy["ok"] and not legacy["sessionConnected"]
            assert "amount" not in fetch("/status")
            print("PASS Gunicorn HTTP on loopback: 24 concurrent-batch health/status responses, legacy ACK, no saved amount")
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

if __name__=="__main__":
    main()
