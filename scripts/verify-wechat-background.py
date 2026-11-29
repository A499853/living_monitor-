"""Bounded positive-only checks after the WeChat page disconnects, offline."""
from __future__ import annotations

import concurrent.futures
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
from pathlib import Path
import tempfile
import threading
import time
import unittest
import sys

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'app'))
from livewatch.engine import Engine
from livewatch.providers import ProviderRegistry, ProbeResult
from livewatch.storage import Store
from livewatch.wechat import bridge_identity, validate_media_cache

spec = importlib.util.spec_from_file_location('bridge_checks', Path(__file__).with_name('verify-wechat-bridge.py'))
bridge_checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge_checks)


def tag(kind, timestamp, payload):
    size = len(payload)
    return (bytes([kind]) + size.to_bytes(3, 'big') + (timestamp & 0xffffff).to_bytes(3, 'big')
            + bytes([timestamp >> 24]) + b'\0\0\0' + payload + (size + 11).to_bytes(4, 'big'))


class Media:
    def __init__(self):
        self.mode = 'live'
        self.status = 200
        self.base = 1000
        self.calls = 0
        self.bytes = 0
        self.redirect_target = '/other.flv'
        self.headers = []
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args): pass
            def do_GET(self):
                owner.calls += 1
                owner.headers.append(dict(self.headers))
                self.send_response(owner.status)
                if owner.mode == 'finite': self.send_header('Content-Length', '99999')
                if owner.mode == 'redirect': self.send_header('Location', owner.redirect_target)
                self.end_headers()
                if owner.status != 200: return
                def write(data):
                    self.wfile.write(data)
                    self.wfile.flush()
                    owner.bytes += len(data)
                try:
                    write(b'FLV\x01\x05\0\0\0\x09\0\0\0\0')
                    if owner.mode == 'header': return
                    if owner.mode == 'slow':
                        for _ in range(50):
                            write(b'\x09')
                            time.sleep(.1)
                        return
                    base = owner.base
                    if owner.mode != 'replay': owner.base += 10000
                    for index in range(350 if owner.mode == 'burst' else 35):
                        stamp = base + index * 100
                        if owner.mode != 'audio': write(tag(9, stamp, b'\x2c\x01\0\0\0' + b'\x01' * (60000 if owner.mode == 'burst' else 30)))
                        if owner.mode != 'video': write(tag(8, stamp, b'\xaf\x01' + b'\x02' * 20))
                        if owner.mode != 'burst': time.sleep(.1)
                except OSError: pass
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.url = f'http://127.0.0.1:{self.server.server_port}/stream.flv'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)


class BackgroundChecks(unittest.TestCase):
    def setUp(self):
        self.bridge = bridge_checks.Bridge()
        self.media = Media()
        self.addCleanup(self.bridge.close)
        self.addCleanup(self.media.close)
        self.room = self.bridge.room()
        self.cache = dict(identity=list(bridge_identity(self.room)), live_session_id=bridge_checks.SESSION,
                          url=self.media.url, headers={}, live_started_at='2023-11-14T22:13:20+00:00',
                          started_at_source='wechat.joinLive.startTime', media_timestamp=None)
        self.bridge.set_body({'code': 400, 'msg': 'no client available'})
        self.provider = ProviderRegistry()

    def probe(self, cache=None, timeout=2):
        return self.provider.check(self.room, dict(_status_only=True, _probe_deadline=time.monotonic()+timeout,
            _wechat_media_cache=copy.deepcopy(self.cache if cache is None else cache)))

    def test_fresh_audio_video_can_confirm_live_without_page_in_status_mode(self):
        result = self.probe()
        self.assertIs(result.live, True, result.message)
        self.assertEqual(result.status_source, 'wechat.media')
        self.assertEqual(result.live_session_id, bridge_checks.SESSION)
        self.assertGreater(result.media_timestamp, 1000)
        for key in ('media_timestamp','media_first_timestamp','media_first_audio_timestamp'):
            self.cache[key] = getattr(result,key)
        self.assertIs(self.probe().live, True)

    def test_same_long_replay_prefix_cannot_extend_live_across_probes(self):
        self.media.mode = 'replay'
        first = self.probe()
        self.assertIs(first.live, True)
        self.assertEqual(first.media_first_timestamp, 1000)
        for key in ('media_timestamp','media_first_timestamp','media_first_audio_timestamp'):
            self.cache[key] = getattr(first,key)
        for _ in range(3):
            self.assertIsNone(self.probe().live, 'reading further into the same prefix is not live progress')

    def test_cdn_catchup_burst_is_paced_without_consuming_byte_budget(self):
        self.media.mode = 'burst'
        started = time.monotonic()
        result = self.probe()
        self.assertIs(result.live,True,result.message)
        self.assertLess(time.monotonic()-started,1.5)
        self.assertLess(result.media_timestamp-result.media_first_timestamp,1500)

    def test_worker_process_receives_cache_and_returns_media_evidence(self):
        from livewatch.probe_pool import ProbePool
        pool = ProbePool(self.provider, max_workers=1)
        self.addCleanup(pool.shutdown)
        result = pool.submit(self.provider.check, self.room, dict(_status_only=True,
            _probe_budget_seconds=3, _wechat_media_cache=self.cache)).result(timeout=8)
        self.assertIs(result.live, True, result.message)
        self.assertEqual(result.status_source, 'wechat.media')
        self.assertGreater(result.media_timestamp, 1000)
        self.assertEqual(result.media_first_timestamp,1000)
        self.assertEqual(result.media_first_audio_timestamp,1000)

    def test_old_prefix_and_media_headers_alone_are_never_live(self):
        self.media.mode = 'replay'
        self.cache['media_timestamp'] = 100000
        self.assertIsNone(self.probe(timeout=.9).live)
        for mode in ('header', 'finite', 'audio', 'video'):
            with self.subTest(mode=mode):
                self.media.mode = mode
                self.assertIsNone(self.probe(timeout=.8).live)

    def test_access_failures_and_redirects_never_confirm_offline(self):
        for status in (403, 404, 410, 500, 302):
            with self.subTest(status=status):
                self.media.status = status
                self.media.mode = 'redirect' if status == 302 else 'live'
                self.assertIsNone(self.probe().live)

    def test_cdn_redirect_can_probe_media_without_forwarding_credentials(self):
        target = Media()
        self.addCleanup(target.close)
        self.media.mode = 'redirect'
        self.media.status = 302
        self.media.redirect_target = target.url
        self.cache['headers'] = {'Authorization':'test-only-token','Cookie':'test-only-cookie'}
        result = self.probe()
        self.assertIs(result.live, True, result.message)
        self.assertTrue(target.headers)
        forwarded = {name.lower() for name in target.headers[-1]}
        self.assertNotIn('authorization',forwarded)
        self.assertNotIn('cookie',forwarded)

    def test_slow_partial_packet_obeys_absolute_deadline_and_byte_bound(self):
        self.media.mode = 'slow'
        started = time.monotonic()
        result = self.probe(timeout=.6)
        self.assertIsNone(result.live)
        self.assertLess(time.monotonic()-started, 1.4)
        self.assertLess(self.media.bytes, 1000)

    def test_cache_from_different_identity_or_session_is_not_requested(self):
        for key, value in [('identity', ['other']), ('live_session_id', '888'), ('url', 'file:///bad')]:
            altered = dict(self.cache, **{key:value})
            self.assertIsNone(self.probe(cache=altered).live)
        self.assertEqual(self.media.calls, 0)

    def test_official_end_takes_precedence_and_signature_refresh_is_used(self):
        self.bridge.set_live(False)
        self.assertIs(self.probe().live, False)
        self.assertEqual(self.media.calls, 0)
        self.bridge.set_live()
        with self.bridge.lock:
            self.bridge.body['data']['data']['liveInfo']['streamUrl'] = self.media.url + '?signature=new'
        result = self.probe()
        self.assertIs(result.live, True)
        self.assertEqual(result.status_source, 'wechat.joinLive')
        self.assertTrue(result.stream_url.endswith('?signature=new'))
        self.assertEqual(self.media.calls, 0)

    def test_engine_persists_private_cache_and_rechecks_recorder_after_probe(self):
        with tempfile.TemporaryDirectory(prefix='wechat-background-') as temporary:
            store = Store(temporary)
            self.addCleanup(store.close)
            store.update_settings({'sound_enabled':False, 'min_free_disk_gib':0})
            room = store.add_room(self.room)
            recorder = bridge_checks.FakeRecorder()
            engine = Engine(store, providers=self.provider, recorder=recorder)
            self.addCleanup(engine.close)
            def accept(result):
                future=concurrent.futures.Future()
                future.set_result(result)
                engine._accept_finished(room['id'],future,(future,engine._identity(room),engine.auth_generation))
            self.bridge.set_live()
            with self.bridge.lock:
                self.bridge.body['data']['data']['liveInfo']['streamUrl'] = self.media.url
            official=self.provider.check(room,{'_probe_deadline':time.monotonic()+2})
            accept(official)
            state=engine.states[room['id']]
            self.assertEqual(store.get_runtime(room['id'])['wechat_media_cache']['url'],self.media.url)
            self.assertNotIn('_wechat_media_cache',engine.snapshot()['rooms'][0])
            options=engine._probe_settings(room,store.get_settings(),time.monotonic()+2)
            self.assertEqual(validate_media_cache(room,options['_wechat_media_cache'])['url'],self.media.url)
            recorder.value=dict(running=True,has_media=True,media_advancing=True,stopping=False,last_progress=time.monotonic())
            accept(ProbeResult(None,error_code='wechat_bridge_unavailable',message='page closed'))
            self.assertEqual(state['live_status'],'live')
            self.assertEqual(state['status_source'],'wechat.recording')
            recorder.value['last_progress']=time.monotonic()-10
            accept(ProbeResult(None,error_code='wechat_bridge_unavailable',message='page closed'))
            self.assertEqual(state['live_status'],'error')
            self.assertTrue(state['confirmed_live'])
            self.assertIsNotNone(store.get_open_session(room['id']))
            recorder.value=None
            engine.close()
            restored=Engine(store,providers=self.provider,recorder=recorder)
            self.addCleanup(restored.close)
            self.assertEqual(restored.states[room['id']]['_wechat_media_cache']['url'],self.media.url)
            self.assertEqual(restored.states[room['id']]['live_status'],'checking')
            restored.close()
            store.close()


if __name__ == '__main__': unittest.main(verbosity=2)
