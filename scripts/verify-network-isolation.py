"""Local-only checks: platform requests and FFmpeg never use capture proxies.

Uses loopback HTTP fixtures and an intentionally failing loopback proxy.
Does not alter Windows proxy settings, certificates, or external services.
"""
from __future__ import annotations

import functools
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'app'))

from livewatch.network import direct_process_environment
from livewatch.playback import Playback
from livewatch.providers import _anonymous_opener, _authorized_monitor_opener, _opener, _share_opener
from livewatch.recorder import Recorder


class FixtureHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path == '/redirect':
            self.send_response(302)
            self.send_header('Location', '/status.json')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        super().do_GET()


class RejectedProxy(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.server.requests += 1
        self.send_response(502)
        self.send_header('Content-Length', '0')
        self.end_headers()

    do_CONNECT = do_GET


class NetworkIsolation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='livewatch-direct-')
        cls.root = Path(cls.temp.name)
        (cls.root / 'status.json').write_text('{"live":true}', encoding='utf-8')
        cls.origin = ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(FixtureHandler, directory=str(cls.root)))
        cls.proxy = ThreadingHTTPServer(('127.0.0.1', 0), RejectedProxy)
        cls.proxy.requests = 0
        cls.threads = []
        for server in (cls.origin, cls.proxy):
            server.daemon_threads = True
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            cls.threads.append(worker)
        cls.origin_url = 'http://127.0.0.1:' + str(cls.origin.server_port)
        cls.proxy_url = 'http://127.0.0.1:' + str(cls.proxy.server_port)

    @classmethod
    def tearDownClass(cls):
        for server in (cls.origin, cls.proxy):
            server.shutdown()
            server.server_close()
        for worker in cls.threads:
            worker.join(3)
        cls.temp.cleanup()

    def proxy_environment(self):
        return {key: ('' if key.lower() == 'no_proxy' else self.proxy_url)
                for key in ('http_proxy', 'HTTP_PROXY', 'https_proxy', 'HTTPS_PROXY',
                            'all_proxy', 'ALL_PROXY', 'no_proxy', 'NO_PROXY')}

    def test_all_provider_transports_ignore_system_and_environment_proxy(self):
        factories = (_anonymous_opener, _opener, lambda: _opener(account_lookup=True),
                     lambda: _authorized_monitor_opener('sessionid=fixture', '123'), _share_opener)
        before = self.proxy.requests
        with patch.dict(os.environ, self.proxy_environment()), \
                patch('urllib.request.getproxies', side_effect=AssertionError('System proxy consulted')), \
                patch('urllib.request.proxy_bypass', return_value=False):
            for factory in factories:
                opener = factory()
                with opener.open(self.origin_url + '/status.json', timeout=2) as response:
                    self.assertEqual(response.read(), b'{"live":true}')
            # Direct routing must also survive a redirect/new connection.
            with _anonymous_opener().open(self.origin_url + '/redirect', timeout=2) as response:
                self.assertEqual(response.read(), b'{"live":true}')
        self.assertEqual(self.proxy.requests, before)

    def test_media_environment_is_private_and_removes_case_variants(self):
        values = {'HtTp_PrOxY': 'http://127.0.0.1:2023', 'HTTPS_PROXY': 'bad',
                  'all_proxy': 'bad', 'ftp_proxy': 'bad', 'NO_PROXY': 'old',
                  'PATH': 'keep-path', 'SystemRoot': 'keep-root'}
        with patch.dict(os.environ, values, clear=True):
            original = dict(os.environ)
            child = direct_process_environment()
            self.assertEqual(dict(os.environ), original)
            self.assertEqual({key.lower() for key in child}, {'path', 'systemroot'})

    def test_real_recording_and_playback_ignore_inherited_proxy(self):
        ffmpeg = PROJECT / 'tools' / 'ffmpeg.exe'
        self.assertTrue(ffmpeg.is_file(), 'Bundled FFmpeg required for media verification')
        fixture = self.root / 'fixture.ts'
        subprocess.run([str(ffmpeg), '-hide_banner', '-loglevel', 'error', '-y',
                        '-f', 'lavfi', '-i', 'testsrc=size=160x90:rate=10',
                        '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=44100',
                        '-t', '2', '-c:v', 'libx264', '-g', '10', '-pix_fmt', 'yuv420p',
                        '-threads', '1', '-c:a', 'aac', '-f', 'mpegts', str(fixture)],
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=15, check=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        source = self.origin_url + '/fixture.ts'
        settings = {'ffmpeg_path': str(ffmpeg), 'max_recordings': 1}
        room = {'id': 'direct-route', 'platform': 'douyin', 'nickname': 'direct-route'}
        before = self.proxy.requests
        recorder = Recorder(self.root / 'recording')
        player = Playback(self.root / 'playback')
        try:
            with patch.dict(os.environ, self.proxy_environment()):
                recorder.start(room, source, {}, settings)
                recorder.jobs[room['id']]['process'].wait(timeout=15)
                recording = recorder.stop(room['id'])
                self.assertTrue(recording['has_media'])
                self.assertGreater(Path(recording['path']).stat().st_size, 188)
                info = player.create(room, {'resolved_stream_url': source}, settings)
                session = player.start(info['id'])
                output, _ = session['process'].communicate(timeout=15)
                self.assertEqual(session['process'].returncode, 0)
                self.assertIn(b'ftyp', output[:64])
                self.assertGreater(len(output), 1024)
            self.assertEqual(self.proxy.requests, before)
        finally:
            recorder.close()
            player.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
