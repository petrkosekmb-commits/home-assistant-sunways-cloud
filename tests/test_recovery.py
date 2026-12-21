"""Execute production function bodies with offline HA boundary doubles."""
import ast
import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock
from urllib.parse import urljoin

ROOT = Path(__file__).resolve().parents[1] / 'custom_components/sunways'

def function(file, name, context, owner=None):
    tree = ast.parse((ROOT / file).read_text(encoding='utf-8'))
    nodes = tree.body if owner is None else next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == owner).body
    node = next(n for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)
    module = ast.Module(body=[ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0), node], type_ignores=[])
    ast.fix_missing_locations(module)
    exec(compile(module, str(ROOT / file), 'exec'), context)
    return context[name]

class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_device_list_is_retried(self):
        run = function("coordinator.py", "_async_update_devices",
                       dict(asyncio=asyncio, LoginFailed=LookupError, SunwaysClientException=OSError,
                            normalize_device=lambda device, info: info), "SunwaysDataUpdateCoordinator")
        client = NS(get_devices=AsyncMock(side_effect=[[], [{"id": "test"}]]),
                    get_device_info=AsyncMock(return_value={"frequency": 50}))
        owner = NS(_device_list=None, client=client, station_id="test")
        self.assertEqual(await run(owner), [])
        self.assertEqual(await run(owner), [{"frequency": 50}])
        self.assertEqual(await run(owner), [{"frequency": 50}])
        self.assertEqual(client.get_devices.await_count, 2)

    async def test_device_failure_clears_stale_values(self):
        class LoginFailed(Exception): pass
        class ApiFailed(Exception): pass
        run = function('coordinator.py', '_async_update_devices', dict(asyncio=asyncio, LoginFailed=LoginFailed,
            SunwaysClientException=ApiFailed, ConfigEntryAuthFailed=RuntimeError, _LOGGER=logging.getLogger('test')),
            'SunwaysDataUpdateCoordinator')
        owner = NS(_device_list=[{'id': 'synthetic'}], client=NS(get_device_info=AsyncMock(side_effect=TimeoutError())),
                   data={'devices': [{'sensors': {'temperature': 99}}]})
        self.assertEqual(await run(owner), [])

    async def test_late_devices_added_once_and_listener_removed_on_unload(self):
        listeners = []
        unregister = Mock()
        coordinator = NS(data={'devices': []}, async_add_listener=lambda callback: (listeners.append(callback), unregister)[1])
        entry = NS(runtime_data=NS(coordinator=coordinator), async_on_unload=Mock())
        added = []
        run = function('sensor.py', 'async_setup_entry', dict(DESCRIPTIONS=[],
            DEVICE_DESCRIPTIONS=[NS(key='frequency')], callback=lambda f: f,
            SunwaysSensor=Mock(), SunwaysDeviceSensor=lambda c,e,d,s: (d['id'],s.key)))
        await run(None, entry, added.extend)
        self.assertEqual(added, [])
        coordinator.data = {'devices': [{'id': 'synthetic', 'sensors': {'frequency': 50}}]}
        listeners[0]()
        listeners[0]()
        self.assertEqual(added, [('synthetic', 'frequency')])
        entry.async_on_unload.assert_called_once_with(unregister)

    async def test_reauth_removes_old_initial_token(self):
        client = NS(get_stations=AsyncMock(return_value=[]))
        factory = Mock(return_value=client)
        run = function('config_flow.py', 'async_step_reauth_confirm', dict(create_sunways_client=factory,
            CONF_INITIAL_TOKEN='initial_token'), 'SunwaysConfigFlow')
        entry = object()
        owner = NS(_data={'initial_token': 'synthetic-old', 'station_id': '1'}, hass=None,
                   _get_reauth_entry=lambda: entry, async_update_reload_and_abort=Mock(return_value='ok'))
        self.assertEqual(await run(owner, {'password': 'synthetic-new'}), 'ok')
        data = factory.call_args.args[1]
        self.assertNotIn('initial_token', data)
        self.assertEqual(data['station_id'], '1')
        owner.async_update_reload_and_abort.assert_called_once_with(entry, data=data)


class PortalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.host = "https://portal.invalid"
        context = dict(urljoin=urljoin, time=NS(time=lambda: 18000), _API_HOST=self.host,
                       _API_AUTH_INFO="/monitor/auth/info",
                       _API_LOGIN="/monitor/auth/login", ASSUMED_TOKEN_LIFETIME=3600,
                       RequestFailed=RuntimeError, LoginFailed=PermissionError, ConnectionFailed=ConnectionError,
                       client_exceptions=NS(ClientConnectionError=ConnectionError, ClientError=OSError),
                       TokenJar=lambda value, issued: NS(token=value, issued=issued))
        check = function("api/connection.py", "_check_application_errors", context, "SunwaysApiConnection")
        self.request = function("api/connection.py", "_do_request", context, "SunwaysApiConnection")
        self.check_login = function("api/connection.py", "_check_login", context, "SunwaysApiConnection")
        self.session = MagicMock()
        self.api = NS(_url=self.host, _get_session=AsyncMock(return_value=self.session),
                      _default_headers={}, _token_jar=NS(token="test-only"), _verify_ssl=True,
                      _check_application_errors=lambda content: check(None, content))
        self.reply = self.session.request.return_value.__aenter__.return_value
        self.reply.status = 200
        self.reply.content_type = "application/json"
        self.reply.headers = {}

    def test_application_errors_do_not_echo_portal_data(self):
        for value, error in [
            (None, RuntimeError), ({"data": "private-fixture"}, RuntimeError),
            ({"code": None, "msg": "private-fixture"}, RuntimeError),
            ({"code": 42, "msg": "private-fixture"}, RuntimeError),
            ({"code": "AUTH_private-fixture"}, PermissionError),
        ]:
            with self.subTest(value=value), self.assertRaises(error) as failure:
                self.api._check_application_errors(value)
            self.assertNotIn("private-fixture", str(failure.exception))

    async def test_requests_stay_on_portal_and_do_not_follow_redirects(self):
        for target in ("https://other.invalid/monitor/info", "//other.invalid/monitor/info", "/other"):
            with self.assertRaises(RuntimeError):
                await self.request(self.api, "get", target)
        self.api._get_session.assert_not_awaited()
        self.reply.status = 307
        with self.assertRaises(RuntimeError):
            await self.request(self.api, "post", "/monitor/auth/login")
        self.session.request.assert_called_once()
        self.assertFalse(self.session.request.call_args.kwargs["allow_redirects"])
        self.assertNotIn("token", self.session.request.call_args.kwargs["headers"])

    async def test_successful_response_refreshes_token_and_interval(self):
        self.api._token_ttl = 0
        self.reply.headers = {"token": "test-replacement"}
        self.reply.json = AsyncMock(return_value={"code": "1000000", "data": {"ok": True}})
        result = await self.request(self.api, "get", "/monitor/info")
        self.assertEqual(result, {"ok": True})
        self.assertEqual(self.api._token_jar.token, "test-replacement")
        self.assertEqual(self.api._token_ttl, 3600)
        self.assertTrue(self.session.request.call_args.kwargs["ssl"])

    async def test_invalid_json_and_connection_errors_are_private(self):
        for error, expected in ((ValueError, RuntimeError), (ConnectionError, ConnectionError)):
            self.reply.json = AsyncMock(side_effect=error("private-fixture"))
            with self.assertRaises(expected) as failure:
                await self.request(self.api, "get", "/monitor/info")
            self.assertNotIn("private-fixture", str(failure.exception))
            self.assertTrue(failure.exception.__suppress_context__)

    async def test_auth_check_after_a_long_pause_uses_one_fresh_interval(self):
        self.api._token_jar.issued = 0
        self.api._token_ttl = 3600
        self.api._do_request = AsyncMock(return_value={"userInfo": True})
        self.assertTrue(await self.check_login(self.api))
        self.assertTrue(await self.check_login(self.api))
        self.api._do_request.assert_awaited_once()
        self.assertEqual(self.api._token_ttl, 18000 + 3600)
