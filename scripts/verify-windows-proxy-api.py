"""WinINet proxy API contract checks; every OS read/write is mocked.

Never changes the real registry, Windows proxy settings or certificates.
"""
from __future__ import annotations

import copy
import ctypes
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from livewatch.wechat_runtime import (WindowsIntegration, RuntimeErrorSafe, _WinInetProxy,
                                     _ProxyOption, _ProxyOptionList)
from livewatch.wechat_proxy import build_pac, ProxyConfigurationError


class Function:
    def __init__(self, implementation): self.implementation = implementation
    def __call__(self, *args): return self.implementation(*args)


class FakeWinInet:
    def __init__(self):
        self.state = {'flags': 3, 2: 'proxy.example:8080', 3: '<local>;internal.example', 4: ''}
        self.events = []
        self.allocated = {}
        self.fail_ui = False
        self.fail_query = False
        self.fail_set = False
        self.fail_notifications = set()
        self.InternetQueryOptionW = Function(self.query)
        self.InternetSetOptionW = Function(self.write)
        self.GlobalFree = Function(self.free)

    def query(self, handle, option, pointer, size):
        assert handle is None and option == 75
        listing = pointer._obj
        assert listing.size == ctypes.sizeof(_ProxyOptionList)
        assert size._obj.value == ctypes.sizeof(_ProxyOptionList)
        assert listing.connection is None and listing.count == 4
        assert [listing.options[i].option for i in range(1, 4)] == [2, 3, 4]
        self.events.append(('query', listing.options[0].option))
        for index in range(1, 4):
            item = listing.options[index]
            text = self.state[item.option]
            if text:
                buffer = ctypes.create_unicode_buffer(text)
                address = ctypes.cast(buffer, ctypes.c_void_p).value
                self.allocated[address] = buffer
                item.value.string = address
        if self.fail_query or (self.fail_ui and listing.options[0].option == 10):
            ctypes.set_last_error(5 if self.fail_query else 87)
            return 0
        listing.options[0].value.number = self.state['flags']
        return 1

    def write(self, handle, option, pointer, size):
        assert handle is None
        if option in (39, 37):
            assert pointer is None and size == 0
            self.events.append(('notify', option))
            return int(option not in self.fail_notifications)
        assert option == 75
        listing = pointer._obj
        assert listing.size == size == ctypes.sizeof(_ProxyOptionList)
        assert listing.connection is None
        values = {}
        for index in range(listing.count):
            item = listing.options[index]
            values[item.option] = item.value.number if item.option == 1 else ctypes.wstring_at(item.value.string)
        self.events.append(('write', values))
        if self.fail_set:
            return 0
        self.state['flags'] = values[1]
        for key in (2, 3, 4):
            if key in values:
                self.state[key] = values[key]
        return 1

    def free(self, address):
        assert address in self.allocated, 'free every returned string exactly once'
        del self.allocated[address]
        return None


class RegistryKey:
    def __enter__(self): return self
    def __exit__(self, *_args): pass


class FakeRegistry:
    HKEY_CURRENT_USER = 1
    KEY_SET_VALUE = 2

    def __init__(self, events):
        self.events = events
        self.values = {'ProxyEnable': [1, 4], 'ProxyServer': ['proxy.example:8080', 1],
                       'ProxyOverride': ['<local>;internal.example', 1]}

    def OpenKey(self, *_args): return RegistryKey()

    def QueryValueEx(self, key, name):
        if name not in self.values:
            raise FileNotFoundError
        return tuple(self.values[name])

    def SetValueEx(self, key, name, reserved, kind, value):
        self.events.append(('registry', name))
        self.values[name] = [value, kind]

    def DeleteValue(self, key, name):
        self.events.append(('delete', name))
        if name not in self.values:
            raise FileNotFoundError
        del self.values[name]


class WindowsProxyChecks(unittest.TestCase):
    def setUp(self):
        self.api = FakeWinInet()
        self.registry = FakeRegistry(self.api.events)
        self.dll = patch('livewatch.wechat_runtime.ctypes.WinDLL', side_effect=self.load_dll)
        self.modules = patch.dict(sys.modules, {'winreg': self.registry})
        self.dll.start()
        self.modules.start()

    def tearDown(self):
        self.dll.stop()
        self.modules.stop()
        self.assertEqual(self.api.allocated, {}, 'query must release all WinINet-owned strings')

    def load_dll(self, name, **_kwargs):
        self.assertIn(name, ('wininet', 'kernel32'))
        return self.api

    def test_native_layout_matches_windows_abi(self):
        pointer_size = ctypes.sizeof(ctypes.c_void_p)
        self.assertEqual(ctypes.sizeof(_ProxyOption), 16 if pointer_size == 8 else 12)
        self.assertEqual(ctypes.sizeof(_ProxyOptionList), 32 if pointer_size == 8 else 20)

    def test_query_uses_effective_wpad_flags_even_when_registry_says_disabled(self):
        self.registry.values['AutoDetect'] = [0, 4]
        self.api.state['flags'] = 9
        settings = WindowsIntegration.registry_read()
        self.assertEqual(settings['AutoDetect'], [1, 4])
        self.assertEqual(settings['ProxyEnable'], [0, 4])
        self.assertEqual(self.api.events, [('query', 10)])
        with self.assertRaises(ProxyConfigurationError):
            build_pac(settings)

    def test_query_overlays_effective_pac_server_and_bypass(self):
        self.api.state.update({2: 'actual.example:9090', 3: 'actual.internal', 4: 'https://example.test/proxy.pac', 'flags': 5})
        settings = WindowsIntegration.registry_read()
        self.assertEqual(settings['ProxyServer'], ['actual.example:9090', 1])
        self.assertEqual(settings['ProxyOverride'], ['actual.internal', 1])
        self.assertEqual(settings['AutoConfigURL'], ['https://example.test/proxy.pac', 1])
        with self.assertRaises(ProxyConfigurationError):
            build_pac(settings)

    def test_disabled_pac_with_retained_url_is_not_reported_as_enabled(self):
        self.api.state[4] = 'http://127.0.0.1:12345/owned.pac'
        self.assertFalse(WindowsIntegration.automatic_proxy_enabled())
        self.api.state['flags'] |= 4
        self.assertTrue(WindowsIntegration.automatic_proxy_enabled())

    def test_query_preserves_absent_empty_values_and_matching_registry_type(self):
        self.registry.values = {'ProxyServer': ['proxy.example:8080', 2]}
        self.api.state.update({3: '', 'flags': 1})
        settings = WindowsIntegration.registry_read()
        self.assertIsNone(settings['ProxyEnable'])
        self.assertIsNone(settings['ProxyOverride'])
        self.assertIsNone(settings['AutoConfigURL'])
        self.assertEqual(settings['ProxyServer'], ['proxy.example:8080', 2])
        self.assertEqual(settings['AutoDetect'], [0, 4])

    def test_flags_ui_falls_back_only_when_not_supported(self):
        self.api.fail_ui = True
        settings = WindowsIntegration.registry_read()
        self.assertEqual(settings['ProxyEnable'], [1, 4])
        self.assertEqual(self.api.events, [('query', 10), ('query', 1)])

    def test_query_failure_does_not_write_or_silently_assume_direct(self):
        self.api.fail_query = True
        with self.assertRaisesRegex(RuntimeErrorSafe, '实际代理配置'):
            WindowsIntegration.registry_read()
        self.assertEqual(self.api.events, [('query', 10)])

    def test_pac_write_updates_url_and_flags_together_preserving_other_fields(self):
        self.api.state['flags'] = 0x20 | 11
        old_server, old_bypass = self.api.state[2], self.api.state[3]
        WindowsIntegration.registry_write('AutoConfigURL', ['http://127.0.0.1:12345/owned.pac', 1])
        self.assertEqual(self.api.state['flags'], 0x20 | 15)
        self.assertEqual(self.api.events[1], ('write', {1: 0x20 | 15, 4: 'http://127.0.0.1:12345/owned.pac'}))
        WindowsIntegration.registry_write('AutoDetect', [0, 4])
        WindowsIntegration.registry_write('ProxyEnable', [0, 4])
        WindowsIntegration.notify_proxy()
        self.assertEqual(self.api.state['flags'], 0x20 | 5)
        self.assertEqual((self.api.state[2], self.api.state[3]), (old_server, old_bypass))
        self.assertEqual(self.api.events[-2:], [('notify', 39), ('notify', 37)])

    def test_restore_round_trip_keeps_manual_route_and_removes_originally_absent_pac(self):
        before = copy.deepcopy(self.api.state)
        backup = WindowsIntegration.registry_read()
        applied = {'AutoConfigURL': ['http://127.0.0.1:12345/owned.pac', 1], 'AutoDetect': [0, 4], 'ProxyEnable': [0, 4]}
        for key, value in applied.items():
            WindowsIntegration.registry_write(key, value)
        WindowsIntegration.notify_proxy()
        self.assertEqual(self.api.state['flags'], 5)
        for key in reversed(applied):
            WindowsIntegration.registry_write(key, backup[key])
        WindowsIntegration.notify_proxy()
        self.assertEqual(self.api.state, before)
        self.assertNotIn('AutoConfigURL', self.registry.values)
        self.assertEqual(WindowsIntegration.registry_read(), backup)

    def test_wpad_write_changes_connection_flags_and_can_restore_enabled_state(self):
        WindowsIntegration.registry_write('AutoDetect', [1, 4])
        self.assertEqual(self.api.state['flags'], 11)
        WindowsIntegration.registry_write('AutoDetect', None)
        self.assertEqual(self.api.state['flags'], 3)
        self.assertNotIn('AutoDetect', self.registry.values)

    def test_disabling_last_route_produces_direct_not_empty_flags(self):
        self.api.state['flags'] = 2
        WindowsIntegration.registry_write('ProxyEnable', [0, 4])
        self.assertEqual(self.api.state['flags'], 1)

    def test_api_failure_does_not_write_registry_and_leaves_error_for_recovery(self):
        before = copy.deepcopy(self.registry.values)
        self.api.fail_set = True
        with self.assertRaisesRegex(RuntimeErrorSafe, '恢复记录'):
            WindowsIntegration.registry_write('AutoConfigURL', ['http://127.0.0.1:12345/owned.pac', 1])
        self.assertEqual(self.registry.values, before)
        self.assertFalse(any(event[0] in ('registry', 'delete') for event in self.api.events))

    def test_notification_failure_is_reported(self):
        self.api.fail_notifications.add(37)
        with self.assertRaisesRegex(RuntimeErrorSafe, '刷新通知失败'):
            WindowsIntegration.notify_proxy()
        self.assertEqual(self.api.events, [('notify', 39), ('notify', 37)])

    def test_invalid_restore_values_do_not_touch_windows(self):
        for key, value in [('Unknown', [1, 4]), ('AutoDetect', [3, 4]), ('ProxyEnable', ['1', 1]),
                           ('AutoConfigURL', [1, 4]), ('ProxyServer', ['proxy:123', 4])]:
            with self.subTest(key=key, value=value):
                with self.assertRaises(RuntimeErrorSafe):
                    WindowsIntegration.registry_write(key, value)
        self.assertEqual(self.api.events, [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
