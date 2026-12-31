# ASTRA MX cloud health service

خدمة مستقلة لمراقبة استجابة الخادم. لا تتصل بكويتكس ولا تنفذ صفقات ولا تحفظ بيانات الحساب.

## Render

- Runtime: Python
- Build command: `pip install -r requirements.txt`
- Start command: `gunicorn --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 30 app:app`
- Health check: `/health`
- Plan: Free for testing. Free instances can sleep during inactivity. Continuous uptime requires an appropriate hosting plan.

## Local verification

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python -m unittest test_app.py
```

`/status` reports HTTP service availability. It does not establish a broker session. `/api/signal` returns WAIT because there is no market feed. The compatibility endpoint `/sync-session` discards its validated input.
