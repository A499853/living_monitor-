"""Import opened Channels broadcasts in the background; capture is not status.

The optional upstream proxy injects our user script. Only identity and opaque
capture-event fields cross this boundary. Monitoring still uses fresh probes.
"""
from __future__ import annotations

from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import secrets
import threading
import time

from .wechat import validate_bridge
from .wechat_runtime import WechatRuntime, RuntimeErrorSafe


class CaptureServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(5)
        return connection, address


class CaptureHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def valid_origin(self):
        return self.headers.get('Origin', '') in ('', 'https://channels.weixin.qq.com')

    def reply(self, status, value):
        body = json.dumps(value, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        if self.headers.get('Origin') == 'https://channels.weixin.qq.com':
            self.send_header('Access-Control-Allow-Origin', 'https://channels.weixin.qq.com')
            self.send_header('Vary', 'Origin')
            self.send_header('Access-Control-Allow-Methods', 'POST, OPTIONS')
            self.send_header('Access-Control-Allow-Headers', 'Content-Type')
            self.send_header('Access-Control-Allow-Private-Network', 'true')
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def authorized(self):
        expected = f'127.0.0.1:{self.server.server_port}'
        return (self.valid_origin() and self.headers.get('Host') == expected
                and secrets.compare_digest(self.path, '/capture/' + self.server.capture_token))

    def do_OPTIONS(self):
        self.reply(200 if self.authorized() else 403, {})

    def do_POST(self):
        if not self.authorized():
            return self.reply(403, {'code': 403, 'msg': '捕获会话无效，请重新生成脚本。'})
        try:
            if self.headers.get('Transfer-Encoding'):
                raise ValueError('不支持分块请求。')
            if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
                raise ValueError('请使用 JSON 请求。')
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= 16384:
                raise ValueError('捕获信息过大或为空。')
            payload = json.loads(self.rfile.read(size))
            candidate = self.server.capture_manager.receive(payload, self.server.capture_token)
            self.reply(200, {'code': 0, 'data': {'received': True, 'id': candidate['id'],
                'imported': bool(candidate.get('room_id')), 'room_id': candidate.get('room_id', '')}})
        except (ValueError, UnicodeError, TimeoutError):
            self.reply(400, {'code': 400, 'msg': '直播标识无效或捕获已停止，请重新打开直播。'})
        except Exception as exc:
            logging.getLogger('livewatch').error('WeChat automatic import failed: %s', type(exc).__name__)
            self.server.capture_manager.import_failed()
            self.reply(503, {'code': 503, 'msg': '本地导入暂未完成，后台将有限重试。'})


class WechatCapture:
    def __init__(self, root, store, engine):
        self.root, self.store, self.engine = Path(root), store, engine
        self.lock = threading.RLock()
        self.lifecycle_lock = threading.RLock()
        self.status_lock = threading.Lock()
        self.closed = False
        self.server = None
        self.thread = None
        self.candidates = {}
        self.promoted_captures = {}
        self.retired_sessions = {}
        self.auto_import = True
        self.task = None
        self.task_status = dict(phase='idle', busy=False, stage='未启动', progress=0,
                               message='微信后台捕获未启动。', error='', imported_count=0,
                               last_imported=None)
        self.bridge_api = 'http://127.0.0.1:2022'
        self.script_path = self.root / 'data' / 'wechat-capture' / 'global.js'
        self.runtime = WechatRuntime(self.root)
        self.runtime_error = ''
        try:
            # Restore networking promptly at startup. Any remaining Windows
            # certificate confirmation is retried explicitly from this panel.
            self.runtime.recover(defer_certificate_confirmation=True)
        except RuntimeErrorSafe as exc:
            self.runtime_error = str(exc)

    def _status(self, **values):
        with self.status_lock:
            self.task_status.update(values)

    def summary(self):
        # Deliberately never acquire lifecycle_lock or runtime.lock: setup can
        # be waiting for Windows while the main page keeps polling this state.
        runtime = self.runtime.snapshot()
        with self.status_lock:
            state = dict(self.task_status)
        state.update(running=self.server is not None, runtime_running=runtime['running'],
                     recovery_pending=runtime['recovery_pending'], auto_import=self.auto_import,
                     certificate_retained=runtime.get('certificate_retained', False),
                     certificate_cleanup_pending=runtime.get('certificate_cleanup_pending', False))
        if not state['busy']:
            error = self.runtime_error or runtime.get('last_error') or state['error']
            if error:
                state.update(phase='error', error=error, message=error, stage='需要处理')
            elif state['running']:
                state.update(phase='running', stage='后台接收中', progress=100,
                             message='打开微信直播后将自动加入监控。' if self.auto_import else '后台接收中，手动选择候选加入监控。')
            else:
                state.update(phase='idle', stage='接收已停止', progress=0,
                             message='直播接收已停止，已添加直播继续检查。' if runtime['running'] else '微信后台捕获未启动。')
        return state

    @staticmethod
    def api_base(value):
        # One canonical validator for both the UI and provider configuration.
        return validate_bridge(dict(api_base=value, object_id='1', nonce_id='test',
                                    live_id='1', username=''))['api_base']

    def snapshot(self):
        summary = self.summary()
        with self.lock:
            self._expire()
            return dict(running=self.server is not None,
                        port=self.server.server_port if self.server else None,
                        script_path=str(self.script_path) if self.script_path.exists() else '',
                        bridge_api=self.bridge_api,
                        runtime=self.runtime.snapshot(),
                        runtime_error=self.runtime_error,
                        candidates=[{k: item[k] for k in ('id', 'nickname', 'username', 'live_id', 'captured_at')}
                                    for item in reversed(list(self.candidates.values()))],
                        **{key: value for key, value in summary.items() if key != 'running'})

    def request(self, action, bridge_api='http://127.0.0.1:2022', managed=False, consent=False, auto_import=True):
        """Queue a user-requested lifecycle action and return immediately."""
        if action not in ('start', 'stop', 'stop-bridge', 'remove-certificate'):
            raise ValueError('视频号操作无效。')
        if action == 'start':
            bridge_api = self.api_base(bridge_api)
            if managed and not consent:
                raise ValueError('启动内置捕获需要先同意复用本机证书与视频号域名分流设置。')
            if managed and bridge_api != self.runtime.api_base:
                raise ValueError('内置捕获使用固定的本机地址，请恢复默认地址。')
        with self.status_lock:
            if self.closed:
                raise ValueError('软件正在退出，不能重新启动视频号接收。')
            if self.task_status['busy']:
                raise ValueError('视频号后台操作正在进行，请等待当前步骤完成。')
            self.task_status.update(phase='starting' if action == 'start' else 'stopping', busy=True,
                stage='准备接收' if action == 'start' else '正在停止', progress=5,
                message='正在后台准备直播接收。' if action == 'start' else '正在后台停止接收并处理恢复事项。', error='')

        def run():
            try:
                if action == 'start':
                    self.start(bridge_api, managed=managed, consent=consent, auto_import=auto_import)
                elif action == 'stop':
                    self.stop()
                elif action == 'remove-certificate':
                    self.remove_certificate()
                else:
                    self.stop_bridge()
                self._status(busy=False, error='')
            except Exception as exc:
                message = str(exc) if isinstance(exc, (ValueError, RuntimeErrorSafe)) else '视频号后台操作失败，请重试。'
                self._status(phase='error', busy=False, stage='操作未完成', progress=0, error=message, message=message)
                logging.getLogger('livewatch').warning('WeChat background action failed: %s', type(exc).__name__)
        self.task = threading.Thread(target=run, daemon=True, name='wechat-capture-action')
        self.task.start()
        return self.snapshot()

    def start(self, bridge_api, managed=False, consent=False, auto_import=True):
        with self.lifecycle_lock:
            if self.closed:
                raise ValueError('软件正在退出，不能重新启动视频号接收。')
            if managed and not consent:
                raise ValueError('启动内置捕获需要先同意复用本机证书与视频号域名分流设置。')
            if managed and self.api_base(bridge_api) != self.runtime.api_base:
                raise ValueError('内置捕获使用固定的本机地址，请恢复默认地址。')
            self.auto_import = bool(auto_import)
            self._status(stage='正在启动本机接收', progress=20, message='正在后台准备微信直播接收。', error='')
            self._start(bridge_api)
            if managed:
                try:
                    self._status(stage='正在配置内置桥接', progress=55,
                                 message='正在连接微信桥接；首次安装证书可能需要 Windows 确认，后续启动复用证书。')
                    self.runtime.start(self.script_path)
                    self.runtime_error = ''
                except RuntimeErrorSafe as exc:
                    self.runtime_error = str(exc)
                    self._stop()
                    raise ValueError(str(exc)) from None
            self._status(phase='running', stage='后台接收中', progress=100,
                         message='打开微信直播后将自动加入监控。', error='')
            return self.snapshot()

    def _start(self, bridge_api):
        api = self.api_base(bridge_api)
        with self.lock:
            if self.server:
                if api != self.bridge_api:
                    raise ValueError('请先停止接收，再更改桥接地址。')
                return self.snapshot()
            self.bridge_api = api
            self.candidates.clear()
            try:
                server = CaptureServer(('127.0.0.1', 13949), CaptureHandler)
            except OSError:
                server = CaptureServer(('127.0.0.1', 0), CaptureHandler)
            server.capture_manager = self
            server.capture_token = secrets.token_urlsafe(32)
            endpoint = f'http://127.0.0.1:{server.server_port}/capture/{server.capture_token}'
            try:
                script = Path(__file__).with_name('wechat_capture.js').read_text('utf-8')
                script = script.replace('__LIVEWATCH_CAPTURE_ENDPOINT__', json.dumps(endpoint))
                self.script_path.parent.mkdir(parents=True, exist_ok=True)
                self.script_path.write_text(script, encoding='utf-8')
                self.server = server
                self.thread = threading.Thread(target=server.serve_forever,
                                               kwargs={'poll_interval': 0.1}, daemon=True,
                                               name='wechat-capture')
                self.thread.start()
            except BaseException:
                self.server = None
                server.server_close()
                raise
            return self.snapshot()

    def stop(self):
        with self.lifecycle_lock:
            return self._stop()

    def close(self):
        # Publish closing before waiting for an in-flight start to finish.
        with self.status_lock:
            self.closed = True
        with self.lifecycle_lock:
            self._stop()
            try:
                self.runtime.stop()
                self.runtime_error = ''
            except RuntimeErrorSafe as exc:
                self.runtime_error = str(exc)
                import logging
                logging.getLogger('livewatch').error('WeChat cleanup pending: %s', exc)
            return self.snapshot()

    def stop_bridge(self):
        with self.lifecycle_lock:
            self._stop()
            try:
                self._status(stage='正在恢复网络', progress=60,
                             message='正在恢复原网络设置；捕获证书保留供下次复用。')
                self.runtime.stop()
                self.runtime_error = ''
            except RuntimeErrorSafe as exc:
                self.runtime_error = str(exc)
                raise ValueError(str(exc)) from None
            return self.snapshot()

    def remove_certificate(self):
        with self.lifecycle_lock:
            self._stop()
            try:
                self._status(stage='正在移除捕获证书', progress=60,
                             message='先恢复网络，再移除捕获证书；如 Windows 显示确认，请完成确认。')
                self.runtime.remove_certificate()
                self.runtime_error = ''
            except RuntimeErrorSafe as exc:
                self.runtime_error = str(exc)
                raise ValueError(str(exc)) from None
            return self.snapshot()

    def _stop(self):
        with self.lock:
            server, self.server = self.server, None
            thread, self.thread = self.thread, None
            self.candidates.clear()
        if server:
            server.shutdown()
            server.server_close()
            if thread:
                thread.join(timeout=2)
        return self.snapshot()

    def _expire(self):
        now = time.monotonic()
        self.candidates = {key: item for key, item in self.candidates.items()
                           if now - item['_received'] < 900}

    def receive(self, payload, token):
        if not isinstance(payload, dict) or set(payload) - {'object_id', 'nonce_id', 'live_id', 'username', 'nickname', 'capture_id'}:
            raise ValueError('仅接收直播标识。')
        capture_id = payload.get('capture_id', '')
        if (not isinstance(capture_id, str) or len(capture_id) > 96
                or any(not (char.isascii() and (char.isalnum() or char in '-_')) for char in capture_id)):
            raise ValueError('捕获标识无效。')
        nickname = payload.get('nickname', '')
        if not isinstance(nickname, str) or len(nickname) > 160 or any(ord(c) < 32 for c in nickname):
            raise ValueError('昵称无效。')
        with self.lock:
            if not self.server or not secrets.compare_digest(token, self.server.capture_token):
                raise ValueError('捕获已停止。')
            config = validate_bridge({key: payload.get(key, '') for key in
                                      ('object_id', 'nonce_id', 'live_id', 'username')}
                                     | {'api_base': self.bridge_api})
            if config['live_id'] in self.retired_sessions.get(config['username'], set()):
                raise ValueError('此账号已切换到新的直播场次。')
            self._expire()
            # A newly captured session replaces the previous candidate for the
            # same account. Remove its opaque ID too, so a stale browser row
            # cannot rebind monitoring back to an older broadcast.
            if config['username']:
                self.candidates = {key: item for key, item in self.candidates.items()
                                   if item['username'] != config['username']
                                   or self._scene_key(item['config']) == self._scene_key(config)}
            existing = next((item for item in self.candidates.values()
                             if self._binding_key(item['config']) == self._binding_key(config)), None)
            key = existing['id'] if existing else secrets.token_hex(12)
            if len(self.candidates) >= 100 and not existing:
                self.candidates.pop(next(iter(self.candidates)))
            item = dict(id=key, nickname=nickname.strip(), username=config['username'],
                        live_id=config['live_id'], config=config, capture_id=capture_id,
                        captured_at=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                        _received=time.monotonic())
            self.candidates[key] = item
            if self.auto_import:
                # Legacy scripts have no event ID. Treat a newly discovered
                # candidate or a quiet minute as a new visit, never each retry.
                legacy_visit = not capture_id and (existing is None or item['_received'] - existing['_received'] >= 60)
                result = self._import(item, promote=legacy_visit)
                item['room_id'] = result['room']['id']
            return item

    def import_failed(self):
        self._status(error='微信直播已发现，但本地导入暂未完成，后台将有限重试。')

    def add(self, candidate_id):
        with self.lock:
            self._expire()
            item = self.candidates.get(candidate_id) if isinstance(candidate_id, str) else None
            if not item:
                raise ValueError('候选已过期或已停止捕获，请在微信直播中重新捕获。')
            return self._import(item, promote=True)

    def _import(self, item, promote=False):
        config = dict(item['config'])
        capture_id = item.get('capture_id', '')
        capture_key = (capture_id, self._scene_key(config)) if capture_id else None
        new_capture = capture_key is not None and capture_key not in self.promoted_captures
        identity = config['username'] or ('session:' + config['live_id'])
        room_input = 'wx:' + identity
        # Capture carries identity only. A successful import does not assert a
        # live status: the engine still needs an independent successful probe.
        with self.engine.lock:
            rooms = self.store.list_rooms()
            existing = next((room for room in rooms
                             if room['platform'] == 'wechat' and room['room_input'] == room_input), None)
            if existing is None and config['username']:
                existing = next((room for room in rooms if room['platform'] == 'wechat'
                    and (room.get('transfer_options') or {}).get('wechat_account_alias') == config['username']), None)
            if existing is None:
                existing = next((room for room in rooms if room['platform'] == 'wechat'
                    and self._scene_key((room.get('transfer_options') or {}).get('wechat_bridge', {})) == self._scene_key(config)), None)
            previous = (existing.get('transfer_options') or {}).get('wechat_bridge', {}) if existing else {}
            # Incidental display or nonce changes on the same captured session
            # must not reset a recorder or enqueue another monitoring request.
            changed = self._binding_key(previous) != self._binding_key(config)
            if existing:
                if (self._scene_key(previous) == self._scene_key(config)
                        and (not previous.get('username') or not config.get('username'))):
                    # Late account metadata is an alias, not a source change.
                    # Keep both room_input and bridge identity stable so an
                    # active recording/session cannot be reset. A future new
                    # scene resolves this alias and then legitimately rebinds.
                    changed = False
                    room = existing
                    options = dict(existing.get('transfer_options') or {})
                    if config['username'] and options.get('wechat_account_alias') != config['username']:
                        options['wechat_account_alias'] = config['username']
                        room = self.store.update_room(existing['id'], {'transfer_options': options})
                elif changed:
                    options = dict(existing.get('transfer_options') or {})
                    options['wechat_bridge'] = config
                    room = self.store.update_room(existing['id'], dict(
                        room_input=room_input, transfer_options=options, nickname=item['nickname'] or existing['nickname'],
                        stream_url='', status_url=''))
                    if config['username'] and previous.get('live_id') and previous['live_id'] != config['live_id']:
                        retired = self.retired_sessions.setdefault(config['username'], [])
                        if previous['live_id'] not in retired:
                            retired.append(previous['live_id'])
                        del retired[:-32]
                        if len(self.retired_sessions) > 100:
                            self.retired_sessions.pop(next(iter(self.retired_sessions)))
                else:
                    room = existing
            else:
                room = self.store.add_room(dict(platform='wechat', room_input=room_input,
                    nickname=item['nickname'], monitor_enabled=True, record_enabled=False,
                    transfer_options={'wechat_bridge': config}))
            promoted = existing is not None and (changed or promote or new_capture)
            if promoted:
                self.store.promote_room(room['id'])
            if changed:
                self.engine.room_changed(room['id'])
                self.engine.refresh([room['id']])
        if capture_key is not None:
            self.promoted_captures[capture_key] = True
            while len(self.promoted_captures) > 2048:
                self.promoted_captures.pop(next(iter(self.promoted_captures)))
        item['room_id'] = room['id']
        if changed or promoted:
            with self.status_lock:
                if changed:
                    self.task_status['imported_count'] += 1
                self.task_status['last_imported'] = dict(nickname=room['nickname'], room_id=room['id'],
                    updated=existing is not None, at=datetime.now(timezone.utc).isoformat(timespec='microseconds'))
        self._status(error='')
        return dict(ok=True, room={'id': room['id']}, updated=existing is not None, changed=changed)

    @staticmethod
    def _binding_key(config):
        return tuple(config.get(key, '') for key in ('api_base', 'object_id', 'live_id', 'username'))

    @staticmethod
    def _scene_key(config):
        return tuple(config.get(key, '') for key in ('api_base', 'object_id', 'live_id'))

    def check(self, bridge_api):
        # The provider's deadline-aware transport avoids proxy loops and remote
        # redirects. No personal account or stream information is returned here.
        from .wechat import bridge_status
        return bridge_status(self.api_base(bridge_api))
