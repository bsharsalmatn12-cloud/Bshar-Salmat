"""Verify push, HTTP capacity and backpressure on a local production-style worker."""
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import Request, urlopen

from simple_websocket import Client, ConnectionClosed


def check():
    with socket.socket() as listener, tempfile.TemporaryDirectory() as directory:
        listener.bind(('127.0.0.1', 0))
        listener.listen(64)
        host = '127.0.0.1:' + str(listener.getsockname()[1])
        fd = listener.fileno()
        key = secrets.token_hex(32)
        env = dict(os.environ, MX16_ADMIN_KEY=key, MX16_STATE_DIR=directory,
                   DO701_FEED_DISABLED='1', DO701_AI_CHECK='0', XPL_API_KEY='')
        server = subprocess.Popen([sys.executable, '-m', 'gunicorn', '-k', 'gthread',
            '--workers', '1', '--threads', '16', '--bind', 'fd://' + str(fd),
            '--log-level', 'error', 'app:app'], env=env, cwd=Path(__file__).parent, pass_fds=(fd,))
        clients = []

        def policy(body=None):
            request = Request('http://' + host + '/api/v1/strategy')
            if body:
                request.data = json.dumps(body).encode()
                request.add_header('Content-Type', 'application/json')
                request.add_header('Authorization', 'Bearer ' + key)
            with urlopen(request, timeout=12) as reply:
                return json.load(reply)

        def read(client, number, state):
            data = json.loads(client.receive(timeout=3))
            assert data == dict(seq=number, v=1, revision=state['revision'], paused=state['paused'])
            client.send('ack:' + str(number))

        try:
            state = policy()
            url = 'ws://' + host + '/ws/control'
            for _ in range(6):
                client = Client.connect(url)
                clients.append(client)
                read(client, 1, state)
            extra = Client.connect(url)
            clients.append(extra)
            try:
                extra.receive(timeout=3)
            except ConnectionClosed as exc:
                assert int(exc.reason) == 1013
            else:
                raise AssertionError('Excess listener accepted')
            for sequence, paused in [(2, False), (3, True)]:
                start = time.monotonic()
                state = policy(dict(revision=state['revision'], plan='real_breakout', paused=paused, hours=1))
                assert state['paused'] == paused
                for client in clients[:6]:
                    read(client, sequence, state)
                print('PASS local Gunicorn: six listeners received', 'pause' if paused else 'plan',
                      'in', round(1000 * (time.monotonic()-start)), 'ms. Extra connection used HTTP fallback.')
        finally:
            for client in clients:
                try:
                    client.close()
                except (ConnectionClosed, OSError):
                    pass
            server.terminate()
            try:
                server.wait(8)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


if __name__ == '__main__':
    check()
