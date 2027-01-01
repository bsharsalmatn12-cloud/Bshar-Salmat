"""No-network tests of delivery, expiration, overload and resource reclamation."""
import json
import unittest
from unittest.mock import patch
from app import app
import live_control as live


class Client:
    def __init__(self, responder):
        self.connected = True
        self.records = []
        self.reason = None
        self.respond = responder

    def send(self, text):
        self.records.append(json.loads(text))

    def receive(self, timeout):
        return self.respond(self, timeout)

    def close(self, reason, message):
        self.connected = False
        self.reason = reason


class StreamTest(unittest.TestCase):
    def setUp(self):
        self.base = dict(paused=False, revision='a'*32, expiresAt=-1, serverMs=100)
        self.context = app.test_request_context('/ws/control')
        self.context.push()
        self.addCleanup(self.context.pop)
        self.addCleanup(self.assertEqual, live._listeners, set())

    def test_push_after_update(self):
        def respond(client, timeout):
            if len(client.records) == 1:
                live.announce()
                return 'ack:1'
            client.connected = False
            return 'ack:2'
        client = Client(respond)
        with patch.object(live, 'current', side_effect=[self.base, dict(self.base, revision='b'*32, paused=True)]):
            live.stream(client)
        self.assertEqual(client.records, [
            dict(v=1, seq=1, revision='a'*32, paused=False),
            dict(v=1, seq=2, revision='b'*32, paused=True)])

    def test_expiry_fires_without_new_request(self):
        def respond(client, timeout):
            if timeout < live.ACK_TIMEOUT:
                live.time.sleep(timeout)
                return None
            if len(client.records) == 1:
                return 'ack:1'
            client.connected = False
            return 'ack:2'
        client = Client(respond)
        with patch.object(live, 'current', side_effect=[dict(self.base, expiresAt=101), dict(self.base, paused=True)]):
            live.stream(client)
        self.assertTrue(client.records[-1]['paused'])

    def test_missing_or_invalid_ack_is_terminal(self):
        for value in (None, 'ack:0', {}, 'ack:1x', b'ack:1'):
            client = Client(lambda *args: value)
            with patch.object(live, 'current', return_value=self.base):
                live.stream(client)
            self.assertEqual(client.reason, 1008)
            self.assertEqual(len(client.records), 1)

    def test_reserved_http_capacity(self):
        client = Client(None)
        with patch.object(live, 'CAPACITY', 0):
            live.stream(client)
        self.assertEqual(client.records, [])
        self.assertEqual(client.reason, 1013)

    def test_no_query_string(self):
        client = Client(None)
        with app.test_request_context('/ws/control?value=demo'):
            live.stream(client)
        self.assertEqual(client.reason, 1008)
        self.assertFalse(client.records)

    def test_store_outage(self):
        client = Client(None)
        with patch.object(live, 'current', side_effect=live.sqlite3.DataError()):
            live.stream(client)
        self.assertEqual(client.reason, 1011)

    def test_declaration(self):
        with patch('price_feed.feed.start'), patch('advisor.check_on_boot'):
            state = app.test_client().get('/health').get_json()
        self.assertEqual(state['pushControl'], 1)
        self.assertFalse(state['cloudExecution'])
        self.assertFalse(state['sessionConnected'])
