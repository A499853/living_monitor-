"""Fresh official checks, with positive-only media evidence after page closure.

A cached source never proves live by itself. Only newly advancing media for the
previously confirmed, identity-bound session can maintain a live observation.
Media failure is unknown; only the official API may confirm a broadcast ended.
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
import http.client
import threading


def _validate_base(base):
    if not isinstance(base, str) or not re.fullmatch(r'http://127\.0\.0\.1:[0-9]{1,5}/?', base):
        raise ValueError('视频号桥接地址必须是 http://127.0.0.1:端口。')
    port = int(base.removesuffix('/').rsplit(':', 1)[1])
    if not 1 <= port <= 65535:
        raise ValueError('视频号桥接端口无效。')
    return f'http://127.0.0.1:{port}'


def validate_bridge(config):
    """Return a normalized bridge configuration, or raise safe ValueError.

    No network access occurs. Unknown fields are rejected so captured cookies,
    response bodies and arbitrary URLs cannot become part of this contract.
    """
    fields = {'api_base', 'object_id', 'nonce_id', 'live_id', 'username'}
    if not isinstance(config, dict) or set(config) - fields:
        raise ValueError('视频号桥接配置字段无效。')
    result = {'api_base': _validate_base(config.get('api_base', 'http://127.0.0.1:2022'))}
    for key in ('object_id', 'live_id'):
        value = config.get(key)
        if not isinstance(value, str) or not re.fullmatch(r'[1-9][0-9]{0,31}', value):
            raise ValueError('视频号场次和作品 ID 必须为有效的十进制字符串。')
        result[key] = value
    nonce = config.get('nonce_id')
    if not isinstance(nonce, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,512}', nonce):
        raise ValueError('视频号场次校验标识无效，请重新捕获。')
    result['nonce_id'] = nonce
    username = config.get('username', '')
    if not isinstance(username, str) or (username and not re.fullmatch(r'[A-Za-z0-9_.-]{1,240}@finder', username)):
        raise ValueError('视频号账号标识无效，请重新捕获。')
    result['username'] = username
    return result


def bridge_identity(room):
    """Stable tuple used to fence checks after capture or endpoint changes."""
    options = room.get('transfer_options')
    if not isinstance(options, dict) or 'wechat_bridge' not in options:
        return ()
    config = options['wechat_bridge']
    if not isinstance(config, dict):
        return ('invalid',)
    return tuple(str(config.get(key, '')) for key in ('api_base', 'object_id', 'nonce_id', 'live_id', 'username'))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A local service must not redirect requests or session IDs elsewhere.
        return None


def _zero(value):
    return type(value) is int and value == 0


def _identifier(value):
    if type(value) is int and value > 0:
        return str(value)
    if isinstance(value, str) and re.fullmatch(r'[1-9][0-9]{0,31}', value):
        return value
    return ''


def _seconds(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,12}', value):
        return int(value)
    return None


def bridge_status(api_base):
    """Check page-bridge availability, with a three-second hard deadline.

    Always returns {available: bool, message: str}. Availability means that a
    page is connected, not that any captured broadcast is live.
    """
    from .providers import ProbeError, _DeadlineHTTPHandler, _PROBE_CONTEXT, _request
    previous = getattr(_PROBE_CONTEXT, 'deadline', None)
    deadline = time.monotonic() + 3
    if type(previous) in (int, float):
        deadline = min(deadline, previous)
    _PROBE_CONTEXT.deadline = deadline
    try:
        url = _validate_base(api_base) + '/api/channels/status'
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect(), _DeadlineHTTPHandler())
        body, _, resolved = _request(url, {'Accept': 'application/json', 'Cache-Control': 'no-cache'}, limit=65536, opener=opener)
        payload = json.loads(body.decode('utf-8-sig'))
        if (resolved != url or not isinstance(payload, dict) or not _zero(payload.get('code'))
                or not isinstance(payload.get('data'), dict) or type(payload['data'].get('available')) is not bool):
            return {'available': False, 'message': '视频号桥接未返回有效连接状态。'}
        available = payload['data']['available']
        return {'available': available, 'message': '已连接微信视频号页面。' if available else '本机桥接已启动，请打开微信视频号页面。'}
    except (ProbeError, ValueError, UnicodeError, RecursionError):
        return {'available': False, 'message': '无法连接视频号桥接，请检查本机地址并启动捕获工具。'}
    finally:
        _PROBE_CONTEXT.deadline = previous


def _check_official(room, settings):
    """Execute one local joinLive request and return a tri-state ProbeResult.

    ProviderRegistry owns the deadline context. No media is fetched, even for
    recording or high-frequency checks. Failures never confirm an offline state.
    """
    from .providers import (ProbeError, ProbeResult, _DeadlineHTTPHandler,
                            _platform_time, _request, validate_headers, validate_url)

    def unknown(message, code='wechat_bridge_invalid_response', diagnostic=''):
        return ProbeResult(None, message=message, error_code=code, diagnostic=diagnostic)

    try:
        config = validate_bridge(room.get('transfer_options', {}).get('wechat_bridge'))
    except (ValueError, AttributeError):
        return unknown('视频号桥接配置无效，请重新捕获直播。', 'wechat_bridge_invalid_config')
    query = urllib.parse.urlencode({'oid': config['object_id'], 'nid': config['nonce_id'], 'id': config['live_id']})
    url = config['api_base'] + '/api/channels/live/profile?' + query
    # Explicitly disable environment/system proxies, including when NO_PROXY is
    # absent. Preserve the application's cancellable socket/deadline handler.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect(), _DeadlineHTTPHandler())
    try:
        body, _, resolved = _request(url, {'Accept': 'application/json', 'Cache-Control': 'no-cache'}, opener=opener)
        if resolved != url:
            return unknown('视频号桥接返回了重定向地址，无法确认直播状态。')
        payload = json.loads(body.decode('utf-8-sig'))
    except ProbeError as exc:
        return unknown('视频号桥接连接失败或超时，请保持本机捕获工具和微信视频号页面打开。',
                       'wechat_bridge_unavailable', exc.diagnostic)
    except (ValueError, UnicodeError, RecursionError):
        return unknown('视频号桥接未返回有效 JSON，无法确认直播状态。')
    if not isinstance(payload, dict) or not _zero(payload.get('code')):
        return unknown('视频号桥接尚未就绪，请保持微信视频号页面打开。', 'wechat_bridge_unavailable')
    envelope = payload.get('data')
    if not isinstance(envelope, dict) or not _zero(envelope.get('errCode')):
        return unknown('微信视频号查询未成功，请检查页面连接或重新捕获直播。')
    data = envelope.get('data')
    if not isinstance(data, dict) or not isinstance(data.get('baseResponse'), dict) or not _zero(data['baseResponse'].get('Ret')):
        return unknown('微信视频号未返回明确成功结果，无法确认直播状态。')
    info = data.get('liveInfo')
    if not isinstance(info, dict) or _identifier(info.get('liveId')) != config['live_id']:
        return unknown('微信视频号返回的场次不匹配，请重新捕获当前直播。', 'wechat_bridge_session_mismatch')
    sdk = data.get('liveSdkInfo', {})
    if not isinstance(sdk, dict) or ('liveId' in sdk and _identifier(sdk['liveId']) != config['live_id']):
        return unknown('微信视频号播放信息的场次不匹配。', 'wechat_bridge_session_mismatch')
    echoed = envelope.get('payload', {})
    if not isinstance(echoed, dict) or any(key in echoed and str(echoed[key]) != config[field]
            for key, field in (('liveId', 'live_id'), ('objectId', 'object_id'), ('objectNonceId', 'nonce_id'))):
        return unknown('微信视频号查询标识不匹配，请重新捕获。', 'wechat_bridge_session_mismatch')
    server_time = _seconds(data.get('serverTime'))
    if 'serverTime' in data and (server_time is None or abs(time.time() - server_time) > 300):
        return unknown('微信视频号返回的状态时间已过期或无效，请重新检查。', 'wechat_bridge_stale')
    status = info.get('liveStatus')
    ended_seconds = _seconds(info.get('endTime'))
    started_seconds = _seconds(info.get('startTime'))
    started = _platform_time(started_seconds) if started_seconds is not None else ''
    ended = _platform_time(ended_seconds) if ended_seconds else ''
    metadata = dict(live_session_id=config['live_id'], live_started_at=started, status_source='wechat.joinLive',
                    started_at_source='wechat.joinLive.startTime' if started else '')
    if type(status) is not int:
        return unknown('微信视频号直播状态字段无效，暂不能判断。')
    if status == 1 and ended_seconds == 0:
        live = True
    elif status != 1 and ended and started and ended_seconds > started_seconds:
        # No offline enum is guessed: a valid explicit end for this same session
        # is required, together with a non-live status and coherent start time.
        return ProbeResult(False, live_ended_at=ended, **metadata)
    else:
        return unknown('微信视频号尚未提供一致的开播或结束信息，暂不能判断。')
    stream = ''
    for value in (info.get('streamUrl'), sdk.get('liveCdnUrl')):
        if not value:
            continue
        try:
            stream = validate_url(value)
            break
        except ProbeError:
            pass
    try:
        headers = validate_headers(room.get('request_headers') or {}) if stream else {}
    except ProbeError:
        stream, headers = '', {}
    path = urllib.parse.urlsplit(stream).path.lower() if stream else ''
    protocol = next((kind for kind in ('flv', 'ts', 'mp4') if path.endswith('.' + kind)), 'hls')
    variants = [{'quality': 'unknown', 'label': '视频号当前直播源', 'protocol': protocol,
                 'url': stream, 'source_key': 'wechat_bridge'}] if stream else []
    message = '已重新查询本场直播；下一场需重新捕获。' if stream else '本场已开播，但未返回可用直播源；下一场需重新捕获。'
    return ProbeResult(live, stream_url=stream, headers=headers, stream_variants=variants, message=message, **metadata)


def validate_media_cache(room, cache):
    """Reject saved media from another account, scene, endpoint, or session."""
    from .providers import validate_url, validate_headers
    try:
        config = validate_bridge(room.get('transfer_options', {}).get('wechat_bridge'))
        if (not isinstance(cache, dict) or cache.get('identity') != list(bridge_identity(room))
                or cache.get('live_session_id') != config['live_id']):
            return None
        url = validate_url(cache.get('url', ''))
        if not urllib.parse.urlsplit(url).path.lower().endswith('.flv'):
            return None
        headers = validate_headers(cache.get('headers') or {})
        cursors = {key: cache.get(key) for key in ('media_timestamp', 'media_first_timestamp', 'media_first_audio_timestamp')}
        if any(value is not None and (type(value) is not int or not 0 <= value <= 0xffffffff) for value in cursors.values()):
            return None
        return dict(identity=list(bridge_identity(room)), live_session_id=config['live_id'],
                    url=url, headers=headers, **cursors,
                    live_started_at=str(cache.get('live_started_at') or '')[:80],
                    started_at_source=str(cache.get('started_at_source') or '')[:160])
    except (ValueError, TypeError, AttributeError):
        return None


def media_result(cache, *, recording=False, timestamps=None):
    from .providers import ProbeResult
    return ProbeResult(True, stream_url=cache['url'], headers=cache['headers'],
        live_session_id=cache['live_session_id'], live_started_at=cache['live_started_at'],
        started_at_source=cache['started_at_source'],
        stream_variants=[{'quality': 'unknown', 'label': '视频号本场直播源', 'protocol': 'flv',
                          'url': cache['url'], 'source_key': 'wechat_bridge'}],
        status_source='wechat.recording' if recording else 'wechat.media', **(timestamps or {}),
        message='微信页面状态暂不可用；本场音视频仍在传输，继续监控录制。下播须由平台状态确认。')


def _probe_media(cache):
    """Read bounded FLV tags, never treat an HTTP success or header as live.

    Require actual video and audio packets spanning at least 500 ms, received
    across real elapsed time, and advancement beyond the previous observation.
    Reject finite files, repeated prefixes and all ambiguous failures. CDN
    redirects share the deadline and may not carry authentication across hosts.
    """
    from .providers import (_DeadlineHTTPHandler, _DeadlineHTTPSHandler, _PROBE_CONTEXT,
                            _remaining_probe_time, USER_AGENT, SafeRedirect)
    class MediaRedirect(SafeRedirect):
        max_redirections = 3
        max_repeats = 1
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), MediaRedirect(),
                                        _DeadlineHTTPHandler(), _DeadlineHTTPSHandler())
    previous_watchdogs = getattr(_PROBE_CONTEXT, 'watchdogs', None)
    watchdogs = _PROBE_CONTEXT.watchdogs = []
    response = None
    media_timer = None
    received = 0
    limit = 2 * 1024 * 1024
    started = time.monotonic()

    def read(size):
        nonlocal received
        if size < 0 or received + size > limit:
            raise ValueError('media byte budget exhausted')
        result = bytearray()
        while len(result) < size:
            _remaining_probe_time()
            data = response.read1(min(32768, size - len(result)))
            _remaining_probe_time()
            if not data:
                raise ValueError('media ended without a platform end status')
            received += len(data)
            result.extend(data)
        return bytes(result)

    try:
        request = urllib.request.Request(cache['url'], headers={'User-Agent': USER_AGENT,
            'Accept-Encoding': 'identity', 'Cache-Control': 'no-cache'} | cache['headers'])
        response = opener.open(request, timeout=_remaining_probe_time())
        upstream = response.fp.raw._sock
        # Windows buffered socket readers can retain a makefile reference after
        # normal close(). Interrupt a slow-drip read at the absolute deadline.
        media_timer = threading.Timer(_remaining_probe_time(), upstream._real_close)
        media_timer.daemon = True
        media_timer.start()
        if response.status != 200 or response.headers.get('Content-Length') is not None:
            return None
        header = read(9)
        offset = int.from_bytes(header[5:9], 'big')
        if header[:4] != b'FLV\x01' or not 9 <= offset <= 65536:
            return None
        read(offset - 9 + 4)
        clocks = {8: [], 9: []}
        paced_sample = None
        for _ in range(2048):
            tag = read(11)
            size = int.from_bytes(tag[1:4], 'big')
            payload = read(size)
            if int.from_bytes(read(4), 'big') != size + 11:
                return None
            timestamp = (tag[7] << 24) | int.from_bytes(tag[4:7], 'big')
            kind = tag[0]
            if kind == 9 and len(payload) > 16:
                video = ((payload[0] & 0x80 and payload[0] & 15 in (1, 3)
                          and payload[1:5] in (b'hvc1', b'av01', b'vp09'))
                         or (not payload[0] & 0x80 and payload[0] & 15 in (7, 12) and payload[1] == 1))
                if video: clocks[9].append(timestamp)
            elif kind == 8 and len(payload) > 4 and payload[0] >> 4 == 10 and payload[1] == 1:
                clocks[8].append(timestamp)
            if all(len(values) >= 2 for values in clocks.values()):
                video = clocks[9]
                advance = (video[-1] - video[0]) & 0xffffffff
                audio_advance = (clocks[8][-1] - clocks[8][0]) & 0xffffffff
                prior = cache.get('media_timestamp')
                newer = prior is None or 100 <= (video[-1] - prior) & 0xffffffff < 0x80000000
                # Advancing farther into the same cached prefix is not a new
                # live observation. The connection's *first* media window must
                # move forward for both tracks, not only its last packet.
                first_video = cache.get('media_first_timestamp')
                first_audio = cache.get('media_first_audio_timestamp')
                prior_video = first_video if first_video is not None else prior
                prior_audio = first_audio if first_audio is not None else prior
                window_newer = all(old is None or 100 <= (current - old) & 0xffffffff < 0x80000000
                                   for current, old in ((video[0], prior_video), (clocks[8][0], prior_audio)))
                if not window_newer:
                    return None
                if 500 <= advance < 60000 and 500 <= audio_advance < 60000 and newer:
                    # CDNs often burst several seconds of keyframe catch-up in
                    # under half a second. Do not burn the byte budget merely
                    # waiting for wall time: pace once, then require a later
                    # packet from *both* tracks before the final observation.
                    elapsed = time.monotonic() - started
                    if elapsed < .5:
                        paced_sample = (video[-1], clocks[8][-1])
                        time.sleep(min(.5 - elapsed, _remaining_probe_time()))
                        continue
                    if paced_sample and any((current - before) & 0xffffffff == 0
                                            for current, before in zip((video[-1], clocks[8][-1]), paced_sample)):
                        continue
                    return dict(media_timestamp=video[-1], media_first_timestamp=video[0],
                                media_first_audio_timestamp=clocks[8][0])
        return None
    except urllib.error.HTTPError as exc:
        exc.close()
        return None
    except (OSError, ValueError, TimeoutError, http.client.HTTPException):
        return None
    finally:
        if media_timer is not None:
            media_timer.cancel()
        if response is not None:
            response.close()
        for timer in watchdogs:
            timer.cancel()
        _PROBE_CONTEXT.watchdogs = previous_watchdogs


def check_bridge(room, settings):
    """Official API takes precedence; fallback can only provide positive live."""
    from .providers import _PROBE_CONTEXT, ProbeResult
    cache = validate_media_cache(room, settings.get('_wechat_media_cache'))
    previous = getattr(_PROBE_CONTEXT, 'deadline', None)
    # Reserve most of the existing check budget for direct media when the page
    # has disappeared. Without a captured source, retain the original API budget.
    if cache:
        now = time.monotonic()
        remaining = (previous or now + 8) - now
        official_budget = max(.1, min(3, remaining - .5 if settings.get('_wechat_recording_active') else remaining / 2))
        _PROBE_CONTEXT.deadline = min(previous or now + 8, now + official_budget)
    try:
        result = _check_official(room, settings)
    finally:
        _PROBE_CONTEXT.deadline = previous
    if (result.live is not None or not cache
            or result.error_code in ('wechat_bridge_session_mismatch', 'wechat_bridge_invalid_config')):
        return result
    if settings.get('_wechat_recording_active'):
        # The coordinator rechecks the owned recorder *after* this result,
        # never trusts a media snapshot carried through a slow worker request.
        return result
    fallback_deadline = min(previous or time.monotonic() + 5, time.monotonic() + 5)
    _PROBE_CONTEXT.deadline = fallback_deadline
    try:
        timestamps = _probe_media(cache)
    finally:
        _PROBE_CONTEXT.deadline = previous
    if timestamps is not None:
        return media_result(cache, timestamps=timestamps)
    return ProbeResult(None, message='微信页面未连接，且本场媒体暂未确认继续传输；保留当前场次并自动重试。源失效时重新打开直播刷新。',
                       error_code='wechat_media_unavailable', status_source='wechat.media')
