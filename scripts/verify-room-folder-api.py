"""Room folder API checks without opening Explorer or accessing user recordings."""
from __future__ import annotations

import http.client
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(PROJECT / 'app'))
from livewatch.server import Handler
from livewatch.storage import Store


class RoomFolderApi(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='livewatch-folder-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / '应用 中文'
        self.store = Store(self.root)
        self.addCleanup(self.store.close)
        self.room = self.store.add_room(dict(platform='douyin', room_input='folder-test',
                                            nickname='主播 / 测试', monitor_enabled=False))
        self.runtime = dict(self.room, record_path='')
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.root = self.root
        self.server.store = self.store
        self.server.engine = SimpleNamespace(snapshot=lambda: {'rooms': [self.runtime]})
        self.server.token = 'folder-test-token'
        self.server.origin = f'http://127.0.0.1:{self.server.server_port}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.launcher = self.enterContext(patch('livewatch.server.os.startfile', create=True))

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)

    def request(self, body, token=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        try:
            connection.request('POST', '/api/open-folder', json.dumps(body), {
                'Content-Type': 'application/json',
                'X-LiveWatch-Token': self.server.token if token is None else token,
            })
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def assert_opened(self, body, expected):
        self.launcher.reset_mock()
        status, result = self.request(body)
        self.assertEqual((status, result), (200, {'ok': True}))
        self.assertTrue(expected.is_dir())
        if os.name == 'nt':
            self.launcher.assert_called_once_with(str(expected))

    def test_global_button_still_opens_configured_root(self):
        self.assert_opened({'kind': 'video'}, self.root / 'video')
        self.store.update_settings({'recording_directory': '全部 录像'})
        self.assert_opened({'kind': 'video'}, self.root / '全部 录像')

    def test_room_button_opens_sanitized_child_before_first_recording(self):
        self.assert_opened({'kind': 'video', 'room_id': self.room['id']},
                           self.root / 'video' / '主播 _ 测试_douyin')

    def test_global_and_room_custom_destinations(self):
        self.store.update_settings({'recording_directory': '全局 录像'})
        body = {'kind': 'video', 'room_id': self.room['id']}
        self.assert_opened(body, self.root / '全局 录像' / '主播 _ 测试_douyin')
        target = Path(self.temp.name) / '其他磁盘 录像'
        self.store.update_room(self.room['id'], {'record_directory': str(target)})
        self.assert_opened(body, target / '主播 _ 测试_douyin')

    def test_actual_output_directory_survives_name_and_setting_changes(self):
        original = Path(self.temp.name) / '原始位置' / '旧名称_douyin'
        original.mkdir(parents=True)
        output = original / '2026-11-29_08-00-00.ts'
        output.write_bytes(b'recording')
        self.runtime['record_path'] = str(output)
        self.store.update_room(self.room['id'], {'nickname': '新名称', 'record_directory': '新位置'})
        self.assert_opened({'kind': 'video', 'room_id': self.room['id']}, original)
        self.assertEqual(output.read_bytes(), b'recording')
        self.assertFalse((self.root / '新位置').exists())

    def test_missing_previous_directory_falls_back_to_current_destination(self):
        missing = Path(self.temp.name) / '已移走的目录'
        self.runtime['record_path'] = str(missing / 'old.ts')
        self.assert_opened({'kind': 'video', 'room_id': self.room['id']},
                           self.root / 'video' / '主播 _ 测试_douyin')
        self.assertFalse(missing.exists())

    def test_invalid_room_and_unauthorized_requests_do_not_open_folders(self):
        existing = set(self.root.rglob('*'))
        for body in ({'kind': 'video', 'room_id': 'missing'},
                     {'kind': 'video', 'room_id': []},
                     {'kind': 'video', 'room_id': ''},
                     {'kind': 'logs', 'room_id': self.room['id']},
                     {'kind': '../outside'}):
            with self.subTest(body=body):
                self.assertEqual(self.request(body)[0], 400)
        self.assertEqual(self.request({'kind': 'video'}, token='wrong')[0], 403)
        self.launcher.assert_not_called()
        self.assertEqual(set(self.root.rglob('*')), existing)


if __name__ == '__main__':
    unittest.main(verbosity=2)
