"""Small PAC control plane: only Channels page/scripts enter the capture proxy.

The PAC is evaluated in each client. This HTTP server never forwards traffic.
An existing manual proxy/bypass list is preserved in the fallback rules. An
existing automatic configuration is not replaced: its routing cannot safely be
represented by a frozen copy of another PAC or by silently selecting DIRECT.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import re
import secrets
import socket
import threading


CAPTURE_HOSTS = ('channels.weixin.qq.com', 'res.wx.qq.com')


class ProxyConfigurationError(ValueError):
    pass


def _value(settings, name, default=None):
    entry = settings.get(name)
    return entry[0] if entry else default


def _endpoint(value):
    # Windows' manual proxy notation, not a URL or a PAC program.
    match = re.fullmatch(r'(\[[0-9a-fA-F:]+\]|[a-zA-Z0-9._-]+):([0-9]{1,5})', value)
    if not match or not 1 <= int(match[2]) <= 65535:
        raise ProxyConfigurationError('现有手动代理格式不支持安全分流，未更改网络；请使用外部桥接。')
    host = match[1].lower().rstrip('.').strip('[]')
    loopback = host == 'localhost'
    try:
        address = ipaddress.ip_address(host)
        loopback = address.is_loopback or bool(getattr(address, 'ipv4_mapped', None) and address.ipv4_mapped.is_loopback)
    except ValueError:
        # inet_aton parses legacy numeric IPv4 forms (127.1, 2130706433,
        # 0x7f000001) without DNS or network traffic.
        try:
            loopback = ipaddress.ip_address(socket.inet_aton(host)).is_loopback
        except OSError:
            pass
    if loopback and int(match[2]) == 2023:
        raise ProxyConfigurationError('现有代理已指向捕获端口，请先恢复原网络设置。')
    return value


def build_pac(settings):
    if _value(settings, 'AutoConfigURL', '') or _value(settings, 'AutoDetect', 0):
        raise ProxyConfigurationError('检测到已有自动代理/PAC 配置，未覆盖其网络规则。请使用外部桥接，或先在系统中关闭已有自动代理后再启动。')
    fallback = {}
    if _value(settings, 'ProxyEnable', 0):
        proxy = str(_value(settings, 'ProxyServer', '')).strip()
        if '=' not in proxy:
            fallback = {'http': 'PROXY ' + _endpoint(proxy), 'https': 'PROXY ' + _endpoint(proxy),
                        'ftp': 'PROXY ' + _endpoint(proxy)}
        else:
            for part in proxy.split(';'):
                if not part.strip():
                    continue
                protocol, separator, address = part.strip().partition('=')
                protocol = protocol.lower()
                if not separator or protocol not in ('http', 'https', 'ftp', 'socks') or protocol in fallback:
                    raise ProxyConfigurationError('现有手动代理规则无法安全复用，未更改网络；请使用外部桥接。')
                fallback[protocol] = ('SOCKS ' if protocol == 'socks' else 'PROXY ') + _endpoint(address.strip())
    bypass = [item.strip() for item in str(_value(settings, 'ProxyOverride', '')).split(';') if item.strip()]
    if len(bypass) > 256 or any(len(item) > 512 or any(ord(c) < 32 for c in item) for item in bypass):
        raise ProxyConfigurationError('现有代理例外规则无效，未更改网络。')
    return '''// LiveWatch: exact page/script hosts only; no DNS lookups or traffic relay.
function FindProxyForURL(url, host) {
  host = host.toLowerCase().replace(/\\.$/, "");
  var capture = %s;
  for (var i = 0; i < capture.length; i++) {
    if (host === capture[i]) return "PROXY 127.0.0.1:2023; DIRECT";
  }
  var bypass = %s;
  var scheme = url.split(":")[0].toLowerCase();
  var authority = url.split("://")[1] || "";
  var explicitPort = authority.split(/[/?#]/)[0].match(/:([0-9]+)$/);
  var port = explicitPort ? explicitPort[1] : ({http:"80", https:"443", ftp:"21"}[scheme] || "");
  for (var j = 0; j < bypass.length; j++) {
    var rule = bypass[j].toLowerCase();
    if (rule === "<local>" && host.indexOf(".") < 0 && host.indexOf(":") < 0) return "DIRECT";
    var target = rule.indexOf("://") >= 0 ? url.toLowerCase() : (/:([0-9*?]+)$/.test(rule) ? host + ":" + port : host);
    if (rule !== "<local>" && shExpMatch(target, rule)) return "DIRECT";
  }
  var original = %s;
  return original[scheme] || original.socks || "DIRECT";
}
''' % (json.dumps(CAPTURE_HOSTS), json.dumps(bypass), json.dumps(fallback))


class _PacServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    max_clients = 8
    request_queue_size = 16

    def __init__(self, *args, **kwargs):
        self._slots = threading.BoundedSemaphore(self.max_clients)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(3)
        return connection, address


class _PacHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def handle(self):
        try:
            super().handle()
        except (ConnectionError, TimeoutError):
            # Clients may close while the bounded PAC response is being sent.
            pass

    def do_GET(self):
        if self.path != self.server.pac_path or self.headers.get_all('Host') != [f'127.0.0.1:{self.server.server_port}']:
            self.send_error(404)
            return
        body = self.server.pac_body
        self.send_response(200)
        self.send_header('Content-Type', 'application/x-ns-proxy-autoconfig')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Connection', 'close')
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass


class WechatProxyPAC:
    def __init__(self, settings):
        body = build_pac(settings).encode('utf-8')
        self.server = _PacServer(('127.0.0.1', 0), _PacHandler)
        self.server.pac_body = body
        self.server.pac_path = '/wechat-' + secrets.token_hex(16) + '.pac'
        self.url = f'http://127.0.0.1:{self.server.server_port}' + self.server.pac_path
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .1},
                                       daemon=True, name='wechat-pac')
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
