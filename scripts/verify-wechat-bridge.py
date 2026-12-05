"""Offline WeChat bridge checks using real loopback HTTP and temporary data.

No WeChat account, remote bridge, system proxy, or existing database is used.
"""
from __future__ import annotations

import concurrent.futures
import copy
import csv
from datetime import datetime
import http.client
import importlib.util
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import re
from urllib.parse import parse_qs, urlsplit

PROJECT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(PROJECT / 'app'))
from livewatch.engine import Engine
from livewatch.providers import ProviderRegistry
from livewatch.storage import Store, room_directory
from livewatch.wechat_capture import WechatCapture

spec = importlib.util.spec_from_file_location('project_checks', Path(__file__).with_name('verify-project.py'))
checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checks)

START = 1700000000
END = 1700000600
SESSION = '18446744073709551610'
OBJECT = '18446744073709551611'
USERNAME = 'v2_test@finder'


class Bridge:
    def __init__(self):
        owner = self
        self.lock = threading.Lock()
        self.calls = []
        self.body = {}
        self.status = 200
        self.location = ''

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                with owner.lock:
                    owner.calls.append((self.path, dict(self.headers)))
                    value, status, location = copy.deepcopy(owner.body), owner.status, owner.location
                body = value if isinstance(value, bytes) else json.dumps(value).encode('utf-8')
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                if location:
                    self.send_header('Location', location)
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.set_live()

    def set_live(self, live=True):
        self.set_body({'code': 0, 'data': {'errCode': 0, 'data': {
            'baseResponse': {'Ret': 0},
            'liveInfo': {'liveId': SESSION, 'liveStatus': 1 if live else 2,
                         'streamUrl': self.origin + '/live.flv', 'startTime': START,
                         'endTime': 0 if live else END},
            'liveSdkInfo': {'liveId': SESSION, 'liveCdnUrl': self.origin + '/live.flv'},
        }}})

    def set_body(self, value, status=200, location=''):
        with self.lock:
            self.body, self.status, self.location = value, status, location

    def room(self, **values):
        return {'platform': 'wechat', 'room_input': 'wx:' + USERNAME, 'nickname': '视频号测试',
                'monitor_enabled': True, 'record_enabled': False,
                'transfer_options': {'wechat_bridge': {
                    'api_base': self.origin, 'object_id': OBJECT, 'nonce_id': 'nonce',
                    'live_id': SESSION, 'username': USERNAME}}, **values}

    def snapshot_calls(self):
        with self.lock:
            return list(self.calls)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)


class ProviderBridgeChecks(unittest.TestCase):
    def setUp(self):
        self.bridge = Bridge()
        self.addCleanup(self.bridge.close)
        self.provider = ProviderRegistry()

    def probe(self, room=None):
        return self.provider.check(room or self.bridge.room(), {
            '_status_only': True, '_probe_deadline': time.monotonic() + 3,
            'monitor_identity_isolation': True})

    def test_each_check_reads_active_profile_and_keeps_large_identifiers(self):
        for _ in range(2):
            result = self.probe()
            self.assertIs(result.live, True, result.message)
            self.assertEqual(result.live_session_id, SESSION)
            self.assertEqual(result.live_started_at, '2023-11-14T22:13:20+00:00')
        calls = self.bridge.snapshot_calls()
        self.assertEqual(len(calls), 2)
        for path, _headers in calls:
            parsed = urlsplit(path)
            self.assertEqual(parsed.path, '/api/channels/live/profile')
            self.assertEqual(parse_qs(parsed.query), {'oid': [OBJECT], 'nid': ['nonce'], 'id': [SESSION]})
        self.assertFalse(any('/live.flv' in path for path, _ in calls), 'status checks must not download media')

    def test_explicit_ended_response_provides_platform_end_time(self):
        self.bridge.set_live(False)
        result = self.probe()
        self.assertIs(result.live, False, result.message)
        self.assertEqual(result.live_session_id, SESSION)
        self.assertEqual(result.live_ended_at, '2023-11-14T22:23:20+00:00')

    def test_errors_and_incomplete_status_are_unknown(self):
        original = copy.deepcopy(self.bridge.body)
        bad = []
        for key, value in [('code', 1), ('code', '0')]:
            item = copy.deepcopy(original); item[key] = value; bad.append(item)
        item = copy.deepcopy(original); item['data']['errCode'] = 1; bad.append(item)
        item = copy.deepcopy(original); item['data']['data']['baseResponse']['Ret'] = 1; bad.append(item)
        item = copy.deepcopy(original); item['data']['data']['liveInfo']['liveStatus'] = 2; bad.append(item)
        item = copy.deepcopy(original); item['data']['data']['liveInfo']['liveStatus'] = '1'; bad.append(item)
        bad.extend([{}, {'code': 0, 'data': {}}, b'<html>please login</html>'])
        for index, body in enumerate(bad):
            with self.subTest(index=index):
                self.bridge.set_body(body)
                result = self.probe()
                self.assertIsNone(result.live, result.message)
        self.bridge.set_body(original, status=403)
        self.assertIsNone(self.probe().live)

    def test_other_session_cannot_replace_selected_broadcast(self):
        item = copy.deepcopy(self.bridge.body)
        item['data']['data']['liveInfo']['liveId'] = '9999999999999999999'
        item['data']['data']['liveSdkInfo']['liveId'] = '9999999999999999999'
        self.bridge.set_body(item)
        self.assertIsNone(self.probe().live)

    def test_stale_server_time_and_contradictory_end_are_unknown(self):
        original = copy.deepcopy(self.bridge.body)
        item = copy.deepcopy(original)
        item['data']['data']['serverTime'] = int(time.time()) - 600
        self.bridge.set_body(item)
        self.assertIsNone(self.probe().live)
        item = copy.deepcopy(original)
        item['data']['data']['liveInfo']['endTime'] = END
        self.bridge.set_body(item)
        self.assertIsNone(self.probe().live, 'live status with an end timestamp is inconsistent')
        item = copy.deepcopy(original)
        item['data']['data']['liveInfo'].update(liveStatus=2, endTime=START - 1)
        self.bridge.set_body(item)
        self.assertIsNone(self.probe().live, 'end before start cannot close a session')

    def test_bridge_redirect_is_rejected_without_visiting_target(self):
        target = Bridge()
        self.addCleanup(target.close)
        self.bridge.set_body({}, status=302, location=target.origin + '/redirected')
        self.assertIsNone(self.probe().live)
        self.assertEqual(target.snapshot_calls(), [])

    def test_non_loopback_bridge_and_credentials_are_rejected(self):
        for base in ('http://192.0.2.1:2022', 'http://example.invalid:2022',
                     'http://127.0.0.1.example.invalid:2022', 'http://user:pass@127.0.0.1:2022'):
            with self.subTest(base=base):
                room = self.bridge.room()
                room['transfer_options']['wechat_bridge']['api_base'] = base
                self.assertIsNone(self.probe(room).live)
        self.assertEqual(self.bridge.snapshot_calls(), [])

    def test_recording_gets_current_source_without_media_fetch(self):
        room = self.bridge.room(record_enabled=True)
        result = self.probe(room)
        self.assertIs(result.live, True, result.message)
        self.assertEqual(result.stream_url, self.bridge.origin + '/live.flv')
        self.assertTrue(result.stream_variants)
        self.assertEqual(len(self.bridge.snapshot_calls()), 1)
        updated = copy.deepcopy(self.bridge.body)
        for obj, key in [('liveInfo', 'streamUrl'), ('liveSdkInfo', 'liveCdnUrl')]:
            updated['data']['data'][obj][key] = self.bridge.origin + '/live.flv?signature=new'
        self.bridge.set_body(updated)
        result = self.probe(room)
        self.assertEqual(result.stream_url, self.bridge.origin + '/live.flv?signature=new')


class FakeRecorder:
    def __init__(self):
        self.value = None
        self.starts = []
        self.stops = 0

    def status(self, _rid):
        return self.value

    def available(self, _settings):
        return True

    def start(self, room, url, headers, settings):
        self.starts.append(url)
        self.value = dict(running=True, has_media=True, duration_seconds=3,
                          path='', task_id='bridge-test-task', last_progress=time.monotonic())

    def stop(self, _rid):
        self.stops += 1
        value, self.value = self.value, None
        return value

    def close(self):
        return []


class EngineBridgeChecks(unittest.TestCase):
    def test_rebinding_rejects_an_inflight_result_from_previous_session(self):
        bridge = Bridge()
        self.addCleanup(bridge.close)
        with tempfile.TemporaryDirectory(prefix='livewatch-wechat-rebind-') as directory:
            store = Store(directory)
            engine = None
            try:
                store.update_settings({'sound_enabled': False})
                room = store.add_room(bridge.room())
                provider = ProviderRegistry()
                engine = Engine(store, providers=provider)
                engine._state(room)
                result = provider.check(room, {'_probe_deadline': time.monotonic() + 3})
                self.assertIs(result.live, True)
                future = concurrent.futures.Future()
                future.set_result(result)
                submission = (future, engine._identity(room), engine.auth_generation)
                options = copy.deepcopy(room['transfer_options'])
                options['wechat_bridge']['live_id'] = '777'
                updated = store.update_room(room['id'], {'transfer_options': options})
                self.assertNotEqual(engine._identity(room), engine._identity(updated))
                engine.room_changed(room['id'])
                engine._accept_finished(room['id'], future, submission)
                self.assertIsNone(engine.states[room['id']]['confirmed_live'])
                self.assertIsNone(store.get_open_session(room['id']))
                self.assertFalse(any(event['kind'] == 'live_started' for event in store.list_events()))
            finally:
                if engine:
                    engine.close()
                store.close()

    def test_active_confirmations_recording_errors_and_csv(self):
        with tempfile.TemporaryDirectory(prefix='livewatch-wechat-engine-') as directory:
            bridge = Bridge()
            store = Store(directory)
            engine = None
            try:
                store.update_settings({'sound_enabled': False, 'min_free_disk_gib': 0})
                room = store.add_room(bridge.room(record_enabled=True))
                recorder = FakeRecorder()
                provider = ProviderRegistry()
                engine = Engine(store, providers=provider, recorder=recorder)

                def finish():
                    result = provider.check(store.get_room(room['id']), {'_status_only': True,
                        '_probe_deadline': time.monotonic() + 3})
                    future = concurrent.futures.Future()
                    future.set_result(result)
                    current = store.get_room(room['id'])
                    engine._accept_finished(room['id'], future,
                        (future, engine._identity(current), engine.auth_generation))
                    return result

                self.assertIs(finish().live, True)
                self.assertEqual(len(recorder.starts), 1)
                session = store.get_open_session(room['id'])
                self.assertIsNotNone(session)
                bridge.set_live(False)
                self.assertIs(finish().live, False)
                self.assertEqual(engine.states[room['id']]['offline_checks'], 1)
                self.assertEqual(recorder.stops, 0)
                bridge.set_body({}, status=503)
                self.assertIsNone(finish().live)
                self.assertEqual(engine.states[room['id']]['offline_checks'], 0)
                self.assertEqual(recorder.stops, 0)
                self.assertEqual(store.get_open_session(room['id'])['id'], session['id'])
                bridge.set_live(False)
                finish()
                self.assertEqual(recorder.stops, 0)
                finish()
                self.assertEqual(recorder.stops, 1)
                self.assertIsNone(store.get_open_session(room['id']))
                kinds = [event['kind'] for event in store.list_events()]
                self.assertEqual(kinds.count('live_started'), 1)
                self.assertEqual(kinds.count('live_ended'), 1)
                path = Path(directory) / 'time_begin_over' / room_directory(room) / 'events.csv'
                with path.open(encoding='utf-8-sig', newline='') as handle:
                    events = list(csv.DictReader(handle))
                self.assertEqual(sum(event['event'] == 'start' for event in events), 1)
                self.assertEqual(sum(event['event'] == 'end' for event in events), 1)
                saved_session = dict(store.db.execute('SELECT * FROM sessions WHERE id=?',
                    (session['id'],)).fetchone())
                self.assertEqual(datetime.fromisoformat(saved_session['actual_started_at']).timestamp(), START)
                self.assertEqual(datetime.fromisoformat(saved_session['actual_ended_at']).timestamp(), END)
                self.assertEqual(saved_session['ended_at_source'], 'wechat.joinLive.endTime')
                self.assertEqual(len(bridge.snapshot_calls()), 5)
            finally:
                if engine:
                    engine.close()
                store.close()
                bridge.close()


class BackendBridgeChecks(unittest.TestCase):
    def test_capture_automatically_imports_only_identities_and_preserves_user_settings(self):
        bridge = Bridge()
        self.addCleanup(bridge.close)
        bridge.set_body({'code': 1})
        with tempfile.TemporaryDirectory(prefix='livewatch-wechat-capture-') as directory:
            backend = checks.Backend(Path(directory) / 'capture isolated')
            try:
                backend.start()
                backend.json('PUT', '/api/settings', {'sound_enabled': False})
                body = {'bridge_api': bridge.origin}
                self.assertEqual(backend.request('POST', '/api/wechat/capture/start', body,
                    {'X-LiveWatch-Token': 'wrong'})[0], 403)
                state = backend.json('POST', '/api/wechat/capture/start', body)
                deadline = time.monotonic() + 5
                while state.get('busy') and time.monotonic() < deadline:
                    time.sleep(.02)
                    state = backend.json('GET', '/api/wechat/capture')
                self.assertTrue(state['running'])
                self.assertEqual(state['candidates'], [])
                script = Path(state['script_path']).read_text('utf-8')
                match = re.search(r'http://127\.0\.0\.1:[0-9]+/capture/[A-Za-z0-9_-]+', script)
                self.assertIsNotNone(match)
                endpoint = urlsplit(match.group())
                payload = {'object_id': OBJECT, 'nonce_id': 'nonce', 'live_id': SESSION,
                           'username': USERNAME, 'nickname': '捕获测试'}

                def capture(value, headers=None, path=None):
                    connection = http.client.HTTPConnection(endpoint.hostname, endpoint.port, timeout=3)
                    try:
                        request_headers = {'Content-Type': 'application/json', **(headers or {})}
                        connection.request('POST', path or endpoint.path,
                            json.dumps(value).encode('utf-8'), request_headers)
                        response = connection.getresponse()
                        return response.status, json.loads(response.read())
                    finally:
                        connection.close()

                self.assertEqual(capture(payload, {'Origin': 'https://example.invalid'})[0], 403)
                self.assertEqual(capture(payload, {'Host': 'localhost'})[0], 403)
                self.assertEqual(capture(payload, path='/capture/wrong')[0], 403)
                self.assertEqual(capture(payload | {'request_headers': {'Cookie': 'private'}})[0], 400)
                status, result = capture(payload, {'Origin': 'https://channels.weixin.qq.com'})
                self.assertEqual(status, 200)
                self.assertEqual(result['code'], 0)
                candidate_id = result['data']['id']
                state = backend.json('GET', '/api/wechat/capture')
                self.assertEqual(len(state['candidates']), 1)
                self.assertNotIn('nonce_id', state['candidates'][0])
                self.assertNotIn('object_id', state['candidates'][0])
                snapshot = backend.json('GET', '/api/state')
                self.assertEqual(len(snapshot['rooms']), 1, 'opening a broadcast must import without a second click')
                self.assertEqual(snapshot['wechat_capture']['imported_count'], 1)
                self.assertTrue(result['data']['imported'])
                self.assertEqual(capture(payload)[1]['data']['id'], candidate_id)
                added = backend.json('POST', '/api/wechat/capture/add', {'candidate_id': candidate_id})
                rid = added['room']['id']
                self.assertTrue(added['updated'])
                self.assertFalse(added['changed'])
                deadline = time.monotonic() + 5
                while not bridge.snapshot_calls() and time.monotonic() < deadline:
                    time.sleep(.05)
                self.assertTrue(bridge.snapshot_calls())
                snapshot = backend.json('GET', '/api/state')
                room = snapshot['rooms'][0]
                self.assertEqual(room['room_input'], 'wx:' + USERNAME)
                self.assertNotEqual(room['room_status'], 'live')
                self.assertFalse(any(item['kind'] == 'live_started' for item in snapshot['events']))
                backend.json('PUT', '/api/rooms/' + rid, {'monitor_enabled': False, 'record_enabled': True})
                updated = backend.json('POST', '/api/wechat/capture/add', {'candidate_id': candidate_id})
                self.assertTrue(updated['updated'])
                self.assertEqual(updated['room']['id'], rid)
                self.assertEqual(len(backend.json('GET', '/api/state')['rooms']), 1)
                next_payload = payload | {'object_id': '777', 'nonce_id': 'next', 'live_id': '888'}
                _, next_capture = capture(next_payload)
                next_id = next_capture['data']['id']
                self.assertNotEqual(next_id, candidate_id)
                candidates = backend.json('GET', '/api/wechat/capture')['candidates']
                self.assertEqual([item['id'] for item in candidates], [next_id])
                self.assertEqual(capture(next_payload)[1]['data']['id'], next_id)
                rebound = backend.json('POST', '/api/wechat/capture/add', {'candidate_id': next_id})
                self.assertTrue(rebound['updated'])
                self.assertEqual(rebound['room']['id'], rid)
                self.assertEqual(backend.request('POST', '/api/wechat/capture/add',
                    {'candidate_id': candidate_id})[0], 400, 'stale UI must not restore the older session')
                current_binding = backend.json('GET', '/api/room-source/' + rid)['room']['transfer_options']['wechat_bridge']
                self.assertEqual(current_binding['live_id'], '888')
                room = backend.json('GET', '/api/room-source/' + rid)['room']
                self.assertFalse(room['monitor_enabled'])
                self.assertTrue(room['record_enabled'])
                self.assertEqual(capture(payload)[0], 400, 'old page must not rebind the previous session')
                stopped = backend.json('POST', '/api/wechat/capture/stop', {})
                deadline = time.monotonic() + 5
                while stopped.get('busy') and time.monotonic() < deadline:
                    time.sleep(.02)
                    stopped = backend.json('GET', '/api/wechat/capture')
                self.assertFalse(stopped['running'])
                self.assertEqual(stopped['candidates'], [])
                self.assertEqual(backend.request('POST', '/api/wechat/capture/add',
                    {'candidate_id': candidate_id})[0], 400)
            finally:
                backend.stop()

    def test_real_backend_process_isolation_live_offline_and_saved_binding(self):
        bridge = Bridge()
        self.addCleanup(bridge.close)
        with tempfile.TemporaryDirectory(prefix='livewatch-wechat-api-') as directory:
            root = Path(directory) / '隔离 数据'
            backend = checks.Backend(root)
            try:
                backend.start()
                backend.json('PUT', '/api/settings', {'sound_enabled': False, 'status_poll_interval_seconds': 1})
                rid = backend.json('POST', '/api/rooms', bridge.room(), expected=201)['room']['id']

                def wait_status(expected, timeout=10):
                    deadline = time.monotonic() + timeout
                    while time.monotonic() < deadline:
                        state = backend.json('GET', '/api/state')
                        room = next(item for item in state['rooms'] if item['id'] == rid)
                        if room['room_status'] == expected and not room.get('pending_offline_confirmation'):
                            return state, room
                        time.sleep(.05)
                    self.fail(f'Backend did not reach {expected}: {room.get("last_error", "")}')

                state, room = wait_status('live')
                self.assertEqual(room['live_session_id'], SESSION)
                self.assertTrue(room['last_success_at'])
                count_before = len(bridge.snapshot_calls())
                bridge.set_live(False)
                backend.json('POST', '/api/refresh', {'ids': [rid]})
                state, room = wait_status('waiting')
                self.assertGreaterEqual(len(bridge.snapshot_calls()) - count_before, 2)
                self.assertEqual(sum(item['kind'] == 'live_started' for item in state['events']), 1)
                self.assertEqual(sum(item['kind'] == 'live_ended' for item in state['events']), 1)
                binding = backend.json('GET', '/api/room-source/' + rid)['room']['transfer_options']['wechat_bridge']
                self.assertEqual(binding['object_id'], OBJECT)
                self.assertEqual(binding['live_id'], SESSION)
                self.assertEqual(backend.stop(), 0)
                self.assertTrue(list((root / 'time_begin_over').rglob('*.csv')))
                backend.start()
                restored = backend.json('GET', '/api/room-source/' + rid)['room']['transfer_options']['wechat_bridge']
                self.assertEqual(restored, binding)
            finally:
                backend.stop()


class CaptureLifecycleChecks(unittest.TestCase):
    def test_certificate_removal_api_is_async_exclusive_and_retryable(self):
        from livewatch.server import LocalServer
        from livewatch.wechat_runtime import CertificateConfirmationPending
        with tempfile.TemporaryDirectory(prefix='livewatch-wechat-remove-cert-') as directory:
            store = Store(directory)
            engine = Engine(store, providers=object())
            server = LocalServer(Path(directory), store, engine)
            capture = server.wechat_capture
            thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
            thread.start()
            entered, proceed = threading.Event(), threading.Event()
            metadata = {'remove_pending': False}
            attempts = []
            # A private metadata marker, never an installed certificate. Keep
            # runtime.snapshot real so its flags reach both API serializers.
            capture.runtime.certificate_path.parent.mkdir(parents=True, exist_ok=True)
            capture.runtime.certificate_path.write_text('{}', encoding='utf-8')

            def slow_remove():
                with capture.runtime.lock:
                    attempts.append('remove')
                    metadata['remove_pending'] = True
                    entered.set()
                    self.assertTrue(proceed.wait(5), 'test must release certificate wait')
                    if len(attempts) == 1:
                        raise CertificateConfirmationPending('测试：证书移除待确认')
                    metadata['remove_pending'] = False
                    capture.runtime.certificate_path.unlink()

            def api(method, path, value=None, token=None):
                connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=.75)
                try:
                    headers = {'Content-Type': 'application/json', 'X-LiveWatch-Token': server.token if token is None else token}
                    connection.request(method, path, json.dumps(value) if value is not None else None, headers)
                    response = connection.getresponse()
                    return response.status, json.loads(response.read())
                finally:
                    connection.close()
            try:
                with patch.object(capture.runtime, '_load_certificate', side_effect=lambda: dict(metadata)), \
                        patch.object(capture.runtime, 'remove_certificate', side_effect=slow_remove) as removed:
                    capture.start('http://127.0.0.1:2022')
                    self.assertTrue(capture.summary()['certificate_retained'])
                    self.assertFalse(capture.summary()['certificate_cleanup_pending'])
                    self.assertEqual(api('POST', '/api/wechat/capture/remove-certificate', {}, token='wrong')[0], 403)
                    removed.assert_not_called()
                    before = time.monotonic()
                    status, state = api('POST', '/api/wechat/capture/remove-certificate', {})
                    self.assertEqual(status, 200)
                    self.assertLess(time.monotonic() - before, .75)
                    self.assertTrue(state['busy'])
                    self.assertTrue(entered.wait(1))
                    self.assertEqual(api('GET', '/api/health')[0], 200)
                    for path in ('/api/state', '/api/wechat/capture'):
                        status, state = api('GET', path)
                        self.assertEqual(status, 200)
                        summary = state['wechat_capture'] if path == '/api/state' else state
                        self.assertTrue(summary['busy'])
                        self.assertEqual(summary['phase'], 'stopping')
                        self.assertFalse(summary['running'], 'stop receiving before waiting for Windows')
                        self.assertTrue(summary['certificate_retained'])
                        self.assertTrue(summary['certificate_cleanup_pending'])
                        if 'runtime' in summary:
                            self.assertTrue(summary['runtime']['certificate_cleanup_pending'])
                    for action in ('remove-certificate', 'stop', 'stop-bridge', 'start'):
                        self.assertEqual(api('POST', '/api/wechat/capture/' + action, {})[0], 400)
                    self.assertEqual(removed.call_count, 1)
                    proceed.set()
                    capture.task.join(2)
                    self.assertFalse(capture.task.is_alive())
                    status, state = api('GET', '/api/wechat/capture')
                    self.assertEqual(status, 200)
                    self.assertFalse(state['busy'])
                    self.assertEqual(state['phase'], 'error')
                    self.assertIn('证书移除待确认', state['error'])
                    self.assertTrue(state['certificate_retained'])
                    self.assertTrue(state['certificate_cleanup_pending'])
                    self.assertEqual(api('POST', '/api/wechat/capture/remove-certificate', {})[0], 200)
                    capture.task.join(2)
                    self.assertFalse(capture.task.is_alive())
                    self.assertEqual(removed.call_count, 2)
                    for path in ('/api/state', '/api/wechat/capture'):
                        status, state = api('GET', path)
                        self.assertEqual(status, 200)
                        summary = state['wechat_capture'] if path == '/api/state' else state
                        self.assertFalse(summary['busy'])
                        self.assertFalse(summary['certificate_retained'])
                        self.assertFalse(summary['certificate_cleanup_pending'])
                        self.assertEqual(summary['error'], '')
                        self.assertEqual(summary['phase'], 'idle')
            finally:
                proceed.set()
                if capture.task: capture.task.join(3)
                capture.runtime.certificate_path.unlink(missing_ok=True)
                server.shutdown()
                server.server_close()
                thread.join(2)
                engine.close()
                store.close()

    def test_duplicate_capture_does_not_reset_or_refresh_monitoring(self):
        with tempfile.TemporaryDirectory(prefix='livewatch-wechat-idempotence-') as directory:
            store = Store(directory)
            engine = Engine(store, providers=object())
            capture = WechatCapture(directory, store, engine)
            try:
                capture.start('http://127.0.0.1:2022')
                payload = {'object_id': OBJECT, 'nonce_id': 'nonce', 'live_id': SESSION,
                           'username': USERNAME, 'nickname': '自动导入测试'}
                with patch.object(engine, 'room_changed', wraps=engine.room_changed) as changed, \
                        patch.object(engine, 'refresh', wraps=engine.refresh) as refresh:
                    first = capture.receive(payload, capture.server.capture_token)
                    stamp = capture.summary()['last_imported']['at']
                    for _ in range(8):
                        capture.receive(payload, capture.server.capture_token)
                    capture.receive(payload | {'nonce_id': 'incidental-change', 'nickname': '页面昵称变化'},
                                    capture.server.capture_token)
                    self.assertEqual(changed.call_count, 1)
                    self.assertEqual(refresh.call_count, 1)
                    self.assertEqual(capture.summary()['last_imported']['at'], stamp)
                    self.assertEqual(capture.summary()['imported_count'], 1)
                    rid = first['room_id']
                    store.update_room(rid, {'monitor_enabled': False, 'record_enabled': True})
                    capture.receive(payload | {'object_id': '777', 'nonce_id': 'next', 'live_id': '888'},
                                    capture.server.capture_token)
                    self.assertEqual(changed.call_count, 2)
                    self.assertEqual(refresh.call_count, 2)
                    self.assertEqual(len(store.list_rooms()), 1)
                    self.assertFalse(store.get_room(rid)['monitor_enabled'])
                    self.assertTrue(store.get_room(rid)['record_enabled'])
            finally:
                capture.close()
                engine.close()
                store.close()

    def test_recapture_promotes_within_status_group_without_reset_or_retry_churn(self):
        with tempfile.TemporaryDirectory(prefix='livewatch-wechat-promote-') as directory:
            store = Store(directory)
            engine = Engine(store, providers=object())
            capture = WechatCapture(directory, store, engine)
            try:
                capture.start('http://127.0.0.1:2022')
                token = capture.server.capture_token
                payload = {'object_id': OBJECT, 'nonce_id': 'nonce', 'live_id': SESSION,
                           'username': USERNAME, 'nickname': '重新捕获测试', 'capture_id': 'page-one-1'}
                with patch.object(engine, 'room_changed', wraps=engine.room_changed) as changed, \
                        patch.object(engine, 'refresh', wraps=engine.refresh) as refresh:
                    rid = capture.receive(payload, token)['room_id']
                    other = store.add_room(dict(platform='wechat', room_input='other-room', monitor_enabled=True))
                    disabled = store.add_room(dict(platform='wechat', room_input='disabled-room', monitor_enabled=False))
                    engine._state(other).update(confirmed_live=True, live_status='live')
                    engine.states[rid].update(confirmed_live=True, live_status='live')
                    self.assertEqual([r['id'] for r in engine.snapshot()['rooms']], [other['id'], rid, disabled['id']])
                    capture.receive(payload, token)
                    self.assertEqual(engine.snapshot()['rooms'][0]['id'], other['id'], 'a delivery retry must not steal the top')
                    reopened = dict(payload, capture_id='page-two-1')
                    capture.receive(reopened, token)
                    self.assertEqual([r['id'] for r in engine.snapshot()['rooms']], [rid, other['id'], disabled['id']])
                    rank = store.get_room(rid)['sort_order']
                    store.promote_room(other['id'])
                    for _ in range(4):
                        capture.receive(reopened, token)
                        capture.receive(payload, token)
                        capture.receive(dict(reopened, nonce_id='fresh-nonce', nickname='新昵称'), token)
                    self.assertEqual(store.get_room(rid)['sort_order'], rank)
                    self.assertEqual(engine.snapshot()['rooms'][0]['id'], other['id'])
                    self.assertEqual(changed.call_count, 1)
                    self.assertEqual(refresh.call_count, 1)
                    self.assertEqual(capture.summary()['imported_count'], 1)
                    capture.receive(dict(reopened, object_id='777', live_id='888'), token)
                    self.assertEqual(store.list_rooms()[0]['id'], rid, 'new broadcast bindings also promote')
                    self.assertEqual(changed.call_count, 2)
                    self.assertEqual(refresh.call_count, 2)
                    self.assertEqual(len(store.list_rooms()), 3)
                    with self.assertRaisesRegex(ValueError, '新的直播场次'):
                        capture.receive(dict(payload, capture_id='old-scene-page'), token)
            finally:
                capture.close()
                engine.close()
                store.close()

    def test_manual_and_legacy_recapture_promote_without_changing_monitor_settings(self):
        with tempfile.TemporaryDirectory(prefix='livewatch-wechat-legacy-promote-') as directory:
            store = Store(directory)
            engine = Engine(store, providers=object())
            capture = WechatCapture(directory, store, engine)
            try:
                capture.start('http://127.0.0.1:2022')
                token = capture.server.capture_token
                payload = {'object_id': OBJECT, 'nonce_id': 'nonce', 'live_id': SESSION,
                           'username': USERNAME, 'nickname': '兼容导入'}
                first = capture.receive(payload, token)
                rid = first['room_id']
                store.update_room(rid, {'monitor_enabled': False, 'record_enabled': True})
                other = store.add_room(dict(platform='wechat', room_input='other-room', monitor_enabled=False))
                capture.receive(payload, token)
                self.assertEqual(store.list_rooms()[0]['id'], other['id'])
                capture.candidates[first['id']]['_received'] -= 61
                with patch.object(engine, 'room_changed', wraps=engine.room_changed) as changed, \
                        patch.object(engine, 'refresh', wraps=engine.refresh) as refresh:
                    capture.receive(payload, token)
                    self.assertEqual(store.list_rooms()[0]['id'], rid)
                    store.promote_room(other['id'])
                    capture.auto_import = False
                    candidate = capture.receive(payload, token)
                    self.assertEqual(store.list_rooms()[0]['id'], other['id'])
                    capture.add(candidate['id'])
                    self.assertEqual(store.list_rooms()[0]['id'], rid)
                    self.assertFalse(store.get_room(rid)['monitor_enabled'])
                    self.assertTrue(store.get_room(rid)['record_enabled'])
                    changed.assert_not_called()
                    refresh.assert_not_called()
                for invalid in (True, [], 'x' * 97, 'bad value', '\n', '中文'):
                    with self.subTest(capture_id=invalid), self.assertRaisesRegex(ValueError, '捕获标识'):
                        capture.receive(dict(payload, capture_id=invalid), token)
            finally:
                capture.close()
                engine.close()
                store.close()

    def test_async_start_requires_consent_and_polling_remains_responsive(self):
        from livewatch.server import LocalServer
        with tempfile.TemporaryDirectory(prefix='livewatch-wechat-async-') as directory:
            store = Store(directory)
            engine = Engine(store, providers=object())
            server = LocalServer(Path(directory), store, engine)
            capture = server.wechat_capture
            thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
            thread.start()
            entered, proceed = threading.Event(), threading.Event()

            def slow_start(_script):
                with capture.runtime.lock:
                    entered.set()
                    self.assertTrue(proceed.wait(3))

            def api(method, path, value=None):
                connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=.75)
                try:
                    headers = {'Content-Type': 'application/json', 'X-LiveWatch-Token': server.token}
                    connection.request(method, path, json.dumps(value) if value is not None else None, headers)
                    response = connection.getresponse()
                    return response.status, json.loads(response.read())
                finally:
                    connection.close()
            try:
                with patch.object(capture.runtime, 'start', side_effect=slow_start) as started:
                    self.assertEqual(api('POST', '/api/wechat/capture/start', {'managed': True})[0], 400)
                    started.assert_not_called()
                    before = time.monotonic()
                    status, state = api('POST', '/api/wechat/capture/start', {'managed': True, 'consent': True})
                    self.assertEqual(status, 200)
                    self.assertLess(time.monotonic() - before, .75)
                    self.assertTrue(entered.wait(1))
                    self.assertTrue(state['busy'])
                    self.assertEqual(api('GET', '/api/health')[0], 200)
                    status, state = api('GET', '/api/state')
                    self.assertEqual(status, 200)
                    self.assertTrue(state['wechat_capture']['busy'])
                    self.assertEqual(state['wechat_capture']['phase'], 'starting')
                    self.assertEqual(api('GET', '/api/wechat/capture')[0], 200)
                    self.assertEqual(api('POST', '/api/wechat/capture/start', {'managed': True, 'consent': True})[0], 400)
                    proceed.set()
                    capture.task.join(2)
                    self.assertFalse(capture.summary()['busy'])
                    self.assertEqual(capture.summary()['phase'], 'running')
            finally:
                proceed.set()
                if capture.task: capture.task.join(3)
                server.shutdown()
                server.server_close()
                thread.join(2)
                engine.close()
                store.close()

    def test_late_account_metadata_keeps_recording_identity_and_session(self):
        with tempfile.TemporaryDirectory(prefix='livewatch-wechat-contact-') as directory:
            store = Store(directory)
            store.update_settings({'sound_enabled': False, 'min_free_disk_gib': 0})
            recorder = FakeRecorder()
            engine = Engine(store, providers=object(), recorder=recorder)
            capture = WechatCapture(directory, store, engine)
            try:
                capture.start('http://127.0.0.1:2022')
                payload = {'object_id': OBJECT, 'nonce_id': 'nonce', 'live_id': SESSION,
                           'username': '', 'nickname': ''}
                rid = capture.receive(payload, capture.server.capture_token)['room_id']
                room = store.update_room(rid, {'record_enabled': True})
                original_identity = engine._identity(room)
                from livewatch.providers import ProbeResult
                future = concurrent.futures.Future()
                future.set_result(ProbeResult(True, stream_url='http://127.0.0.1/live.flv',
                    live_session_id=SESSION, live_started_at='2023-11-14T22:13:20+00:00',
                    started_at_source='wechat.joinLive.startTime', status_source='wechat.joinLive'))
                engine._accept_finished(rid, future, (future, original_identity, engine.auth_generation))
                self.assertEqual(len(recorder.starts), 1)
                session_id = store.get_open_session(rid)['id']
                item = capture.receive(payload | {'username': USERNAME, 'nickname': '完整昵称'},
                                       capture.server.capture_token)
                self.assertEqual(item['room_id'], rid)
                self.assertEqual(len(store.list_rooms()), 1)
                room = store.get_room(rid)
                self.assertEqual(room['room_input'], 'wx:session:' + SESSION)
                self.assertEqual(room['transfer_options']['wechat_account_alias'], USERNAME)
                self.assertEqual(engine._identity(room), original_identity)
                self.assertEqual(store.get_open_session(rid)['id'], session_id)
                self.assertEqual(recorder.stops, 0)
                self.assertEqual(len(recorder.starts), 1)
                self.assertTrue(recorder.status(rid)['running'])
                self.assertTrue(room['monitor_enabled'])
                self.assertTrue(room['record_enabled'])
                rebound = capture.receive(payload | {'username': USERNAME, 'object_id': '777', 'live_id': '888'},
                                          capture.server.capture_token)
                self.assertEqual(rebound['room_id'], rid)
                self.assertEqual(len(store.list_rooms()), 1)
                self.assertEqual(store.get_room(rid)['room_input'], 'wx:' + USERNAME)
                self.assertEqual(store.get_room(rid)['transfer_options']['wechat_bridge']['live_id'], '888')
            finally:
                capture.close()
                engine.close()
                store.close()

    def test_async_failure_is_visible_and_manual_mode_does_not_start_runtime(self):
        from livewatch.wechat_runtime import RuntimeErrorSafe
        with tempfile.TemporaryDirectory(prefix='livewatch-wechat-error-') as directory:
            store = Store(directory)
            engine = Engine(store, providers=object())
            capture = WechatCapture(directory, store, engine)
            try:
                with patch.object(capture.runtime, 'start', side_effect=RuntimeErrorSafe('测试桥接失败')) as started:
                    capture.request('start', managed=True, consent=True)
                    capture.task.join(2)
                    self.assertFalse(capture.summary()['busy'])
                    self.assertEqual(capture.summary()['phase'], 'error')
                    self.assertIn('测试桥接失败', capture.summary()['error'])
                    self.assertFalse(capture.summary()['running'])
                    self.assertEqual(started.call_count, 1)
                    capture.runtime_error = ''
                    capture.request('start', auto_import=False)
                    capture.task.join(2)
                    self.assertEqual(started.call_count, 1)
                    capture.receive({'object_id': OBJECT, 'nonce_id': 'nonce', 'live_id': SESSION,
                                     'username': USERNAME, 'nickname': '手动模式'}, capture.server.capture_token)
                    self.assertEqual(store.list_rooms(), [])
            finally:
                if capture.task: capture.task.join(3)
                capture.close()
                engine.close()
                store.close()

    def test_stop_serializes_with_start_and_close_prevents_restart(self):
        with tempfile.TemporaryDirectory(prefix='livewatch-wechat-lifecycle-') as directory:
            store = Store(directory)
            engine = Engine(store, providers=object())
            capture = WechatCapture(directory, store, engine)
            entered, proceed, started = threading.Event(), threading.Event(), threading.Event()
            threads = []
            outcomes, errors = {}, []
            try:
                capture.start('http://127.0.0.1:2022')
                old_server = capture.server
                original_shutdown = old_server.shutdown

                def blocked_shutdown():
                    entered.set()
                    if not proceed.wait(3):
                        raise AssertionError('test did not release shutdown')
                    original_shutdown()

                old_server.shutdown = blocked_shutdown

                def stop():
                    try:
                        outcomes['stopped'] = capture.stop()
                    except Exception as exc:
                        errors.append(exc)

                def start():
                    try:
                        outcomes['restarted'] = capture.start('http://127.0.0.1:2022')
                        started.set()
                    except Exception as exc:
                        errors.append(exc)

                threads.append(threading.Thread(target=stop))
                threads[-1].start()
                self.assertTrue(entered.wait(2))
                threads.append(threading.Thread(target=start))
                threads[-1].start()
                self.assertFalse(started.wait(.1), 'start must wait for the previous listener to close')
                proceed.set()
                for thread in threads:
                    thread.join(3)
                    self.assertFalse(thread.is_alive())
                self.assertEqual(errors, [])
                self.assertFalse(outcomes['stopped']['running'])
                self.assertTrue(outcomes['restarted']['running'])
                self.assertIsNot(capture.server, old_server)
                capture.close()
                self.assertFalse(capture.snapshot()['running'])
                with self.assertRaises(ValueError):
                    capture.start('http://127.0.0.1:2022')
                capture.stop()
                with self.assertRaises(ValueError):
                    capture.start('http://127.0.0.1:2022')
            finally:
                proceed.set()
                for thread in threads:
                    thread.join(3)
                capture.close()
                engine.close()
                store.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
