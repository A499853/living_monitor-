"""Execute generated PAC rules in Node and exercise its loopback HTTP service.

No registry, certificates, DNS, or external network is changed or contacted.
"""
from __future__ import annotations

import http.client
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'app'))
from livewatch.wechat_proxy import CAPTURE_HOSTS, ProxyConfigurationError, WechatProxyPAC, build_pac


NODE_RUNNER = r'''
const fs = require('node:fs'), vm = require('node:vm');
const data = JSON.parse(fs.readFileSync(0, 'utf8'));
const scope = {shExpMatch(value, pattern) {
  const re = pattern.split('').map(c => c === '*' ? '.*' : c === '?' ? '.' : c.replace(/[\\^$+?.()|{}[\]]/g, '\\$&')).join('');
  return new RegExp('^' + re + '$').test(value);
}};
vm.createContext(scope);
vm.runInContext(data.script, scope, {timeout: 1000});
const result = data.cases.map(([url, host]) => scope.FindProxyForURL(url, host || new URL(url).hostname));
process.stdout.write(JSON.stringify(result));
'''


def settings(proxy='', bypass='', enabled=None):
    return {'ProxyEnable': [bool(proxy) if enabled is None else enabled, 4],
            'ProxyServer': [proxy, 1], 'ProxyOverride': [bypass, 1],
            'AutoConfigURL': None, 'AutoDetect': [0, 4]}


class WechatProxyChecks(unittest.TestCase):
    def evaluate(self, config, cases):
        node = shutil.which('node')
        self.assertTrue(node, 'Node.js is required to execute the PAC rather than inspect its text')
        result = subprocess.run([node, '-e', NODE_RUNNER],
            input=json.dumps({'script': build_pac(config), 'cases': cases}),
            text=True, encoding='utf-8', stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=10, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_exact_capture_hosts_only(self):
        self.assertEqual(CAPTURE_HOSTS, ('channels.weixin.qq.com', 'res.wx.qq.com'))
        capture = [(f'https://{host}/path', None) for host in CAPTURE_HOSTS]
        capture += [('https://CHANNELS.WEIXIN.QQ.COM./', 'CHANNELS.WEIXIN.QQ.COM.')]
        direct = [(f'https://{host}/path', None) for host in (
            'channels.weixin.qq.com.evil.example', 'sub.channels.weixin.qq.com',
            'evilchannels.weixin.qq.com', 'res.wx.qq.com.evil.example',
            'live.douyin.com', 'www.douyin.com', 'pull-flv-l1.douyincdn.com',
            'finder.video.qq.com', 'liveplay.video.qq.com', 'example.com',
            'localhost', '127.0.0.1')]
        actual = self.evaluate(settings(), capture + direct)
        self.assertEqual(actual, ['PROXY 127.0.0.1:2023; DIRECT'] * len(capture) + ['DIRECT'] * len(direct))

    def test_generic_manual_proxy_preserved_and_capture_takes_precedence(self):
        config = settings('proxy.example:8080', '*.example;<local>;channels.weixin.qq.com')
        self.assertEqual(self.evaluate(config, [
            ('https://live.douyin.com/', None), ('http://site.test/', None),
            ('ftp://download.test/', None), ('https://private.example/', None),
            ('http://intranet/', None), ('https://channels.weixin.qq.com/', None),
        ]), ['PROXY proxy.example:8080'] * 3 + ['DIRECT', 'DIRECT', 'PROXY 127.0.0.1:2023; DIRECT'])

    def test_protocol_proxies_and_socks_fallback(self):
        config = settings('http=http-proxy.example:80;https=https-proxy.example:443;ftp=ftp-proxy.example:21;socks=[2001:db8::1]:1080')
        self.assertEqual(self.evaluate(config, [(url, None) for url in (
            'http://site.test/', 'https://site.test/', 'ftp://site.test/', 'ws://site.test/')]),
            ['PROXY http-proxy.example:80', 'PROXY https-proxy.example:443',
             'PROXY ftp-proxy.example:21', 'SOCKS [2001:db8::1]:1080'])
        self.assertEqual(self.evaluate(settings('https=secure.example:443'), [
            ('http://site.test/', None), ('https://site.test/', None)]),
            ['DIRECT', 'PROXY secure.example:443'])
        self.assertEqual(self.evaluate(settings('socks=127.0.0.1:1080'), [('https://site.test/', None)]),
                         ['SOCKS 127.0.0.1:1080'])

    def test_manual_bypass_port_url_case_and_local_rules(self):
        config = settings('proxy.example:8080',
            '<local>;*.corp.example;intranet.example:8443;secure.example:443;https://url.example/*;[::1]:8080')
        cases = [(url, None) for url in (
            'http://intranet/', 'https://HOST.CORP.EXAMPLE/', 'https://intranet.example:8443/',
            'https://intranet.example:8444/', 'https://secure.example/', 'http://secure.example/',
            'https://url.example/test', 'http://url.example/test', 'http://[::1]:8080/',
            'http://[::1]:8081/', 'https://notcorp.example/')]
        self.assertEqual(self.evaluate(config, cases), [
            'DIRECT', 'DIRECT', 'DIRECT', 'PROXY proxy.example:8080', 'DIRECT',
            'PROXY proxy.example:8080', 'DIRECT', 'PROXY proxy.example:8080',
            'DIRECT', 'PROXY proxy.example:8080', 'PROXY proxy.example:8080'])

    def test_disabled_manual_proxy_is_not_used(self):
        self.assertEqual(self.evaluate(settings('127.0.0.1:2023', enabled=0), [('https://site.test/', None)]), ['DIRECT'])

    def test_existing_auto_configuration_is_rejected(self):
        for entry in ({'AutoConfigURL': ['http://config.example/proxy.pac', 1]}, {'AutoDetect': [1, 4]}):
            with self.subTest(entry=entry), self.assertRaises(ProxyConfigurationError):
                build_pac(settings() | entry)

    def test_loopback_capture_fallback_rejected_without_dns(self):
        addresses = ['127.0.0.1', '127.0.0.2', 'localhost', 'LOCALHOST.', '[::1]',
                     '[0:0:0:0:0:0:0:1]', '127.1', '2130706433', '0x7f000001']
        with patch('socket.getaddrinfo', side_effect=AssertionError('No DNS in PAC preparation')):
            for address in addresses:
                with self.subTest(address=address), self.assertRaises(ProxyConfigurationError):
                    build_pac(settings(address + ':2023'))
            with self.assertRaises(ProxyConfigurationError):
                build_pac(settings('http=proxy.example:80;socks=127.0.0.1:2023'))

    def test_unsupported_proxy_configuration_rejected(self):
        for proxy in ('', 'https://proxy.example:8080', 'proxy.example:0', 'proxy.example:65536',
                      'proxy.example:80; DIRECT', 'http=a:80;http=b:80', 'unknown=a:80'):
            with self.subTest(proxy=proxy), self.assertRaises(ProxyConfigurationError):
                build_pac(settings(proxy, enabled=1))
        for bypass in ('bad\nrule', ';'.join('host' + str(i) for i in range(257)), 'x' * 513):
            with self.subTest(bypass=bypass[:30]), self.assertRaises(ProxyConfigurationError):
                build_pac(settings('proxy.example:80', bypass))

    def test_http_is_loopback_exact_host_path_and_not_a_proxy(self):
        pac = WechatProxyPAC(settings())
        try:
            self.assertEqual(pac.server.server_address[0], '127.0.0.1')
            parsed = urlsplit(pac.url)
            def request(path, host=None, method='GET'):
                connection = http.client.HTTPConnection('127.0.0.1', parsed.port, timeout=2)
                try:
                    connection.request(method, path, headers={} if host is None else {'Host': host})
                    response = connection.getresponse()
                    return response.status, dict(response.getheaders()), response.read()
                finally:
                    connection.close()
            status, headers, body = request(parsed.path)
            self.assertEqual(status, 200)
            self.assertEqual(headers['Content-Type'], 'application/x-ns-proxy-autoconfig')
            self.assertEqual(headers['Cache-Control'], 'no-store')
            self.assertEqual(body, build_pac(settings()).encode('utf-8'))
            for path, host in ((parsed.path + '?x=1', None), ('/unknown.pac', None),
                               (parsed.path, 'localhost:' + str(parsed.port)),
                               (parsed.path, 'evil.example'), ('https://example.com/', None)):
                self.assertEqual(request(path, host)[0], 404)
            self.assertEqual(request('example.com:443', method='CONNECT')[0], 501)
            connection = http.client.HTTPConnection('127.0.0.1', parsed.port, timeout=2)
            try:
                connection.putrequest('GET', parsed.path, skip_host=True)
                connection.putheader('Host', parsed.netloc)
                connection.putheader('Host', 'evil.example')
                connection.endheaders()
                response = connection.getresponse()
                self.assertEqual(response.status, 404)
                response.read()
            finally:
                connection.close()
        finally:
            pac.close()
        self.assertFalse(pac.thread.is_alive())

    def test_concurrency_bound_releases_slots_and_shutdown(self):
        pac = WechatProxyPAC(settings())
        clients = []
        handled, completed = [], []
        started = threading.Event()
        all_complete = threading.Event()
        original = pac.server.process_request_thread
        def tracked(request, address):
            handled.append(threading.current_thread())
            if len(handled) == pac.server.max_clients:
                started.set()
            try:
                original(request, address)
            finally:
                completed.append(threading.current_thread())
                if len(completed) == pac.server.max_clients:
                    all_complete.set()
        pac.server.process_request_thread = tracked
        try:
            for _ in range(pac.server.max_clients):
                client = socket.create_connection(pac.server.server_address, timeout=2)
                client.sendall(b'GET / HTTP/1.1\r\n')  # incomplete headers hold a slot
                clients.append(client)
            self.assertTrue(started.wait(2))
            extra = socket.create_connection(pac.server.server_address, timeout=2)
            try:
                self.assertEqual(extra.recv(1), b'')
            except ConnectionResetError:
                pass
            finally:
                extra.close()
            self.assertEqual(len(handled), pac.server.max_clients)
            for client in clients:
                client.close()
            clients.clear()
            self.assertTrue(all_complete.wait(2))
            for worker in handled:
                worker.join(2)
                self.assertFalse(worker.is_alive())
            connection = http.client.HTTPConnection(*pac.server.server_address, timeout=2)
            try:
                connection.request('GET', urlsplit(pac.url).path)
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                response.read()
            finally:
                connection.close()
        finally:
            for client in clients:
                client.close()
            pac.close()
        self.assertFalse(pac.thread.is_alive())
        for worker in handled:
            worker.join(2)
            self.assertFalse(worker.is_alive())


if __name__ == '__main__':
    unittest.main(verbosity=2)
