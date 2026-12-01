import asyncio
import datetime
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

spec = importlib.util.spec_from_file_location(
    "pynab_tools", Path(__file__).with_name("pynab_tools.py")
)
pynab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pynab)


class PynabToolsTest(IsolatedAsyncioTestCase):
    async def test_unexpected_name_and_arguments_do_not_reach_local_services(
        self,
    ):
        invalid_calls = [
            ("pynab_status", {"host": "other"}),
            ("pynab_services", {"command": "restart"}),
            ("pynab_services", []),
            ([], {}),
            ({}, {}),
        ]
        with (
            patch.object(pynab, "rabbit_status", AsyncMock()) as status,
            patch.object(pynab, "service_states", AsyncMock()) as services,
        ):
            for name, args in invalid_calls:
                self.assertFalse((await pynab.call_tool(name, args))["ok"])
            status.assert_not_awaited()
            services.assert_not_awaited()

    async def test_status_uses_gestalt_and_filters_its_response(self):
        received = asyncio.get_running_loop().create_future()

        async def nabd(reader, writer):
            packet = json.loads(await reader.readline())
            received.set_result(packet)
            response = {
                "type": "response",
                "request_id": packet["request_id"],
                "state": "interactive",
                "uptime": 1400,
                "hardware": {
                    "model": "2019_TAGTAG",
                    "sound_input": True,
                    "rfid": False,
                    "left_ear_status": "ok (position=4)",
                    "right_ear_status": "broken",
                    "private_value": "not returned",
                },
            }
            writer.write(b'{"type":"state","state":"interactive"}\r\n')
            writer.write(json.dumps(response).encode() + b"\r\n")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        async with await asyncio.start_server(nabd, "127.0.0.1", 0) as server:
            address = server.sockets[0].getsockname()
            with patch.object(pynab, "NABD", address):
                answer = await pynab.call_tool("pynab_status", {})
        self.assertEqual(
            await received, {"type": "gestalt", "request_id": pynab.GESTALT_ID}
        )
        self.assertEqual(
            answer,
            {
                "ok": True,
                "state": "interactive",
                "nabd_uptime_seconds": 1400,
                "hardware_model": "2019_TAGTAG",
                "sound_input": True,
                "rfid": False,
                "left_ear_status": "ok",
                "right_ear_status": "broken",
            },
        )

    async def test_nabd_transport_failure_reports_unavailable(self):
        with patch.object(
            asyncio, "open_connection", side_effect=TimeoutError
        ):
            answer = await pynab.call_tool("pynab_status", {})
        self.assertFalse(answer["ok"])

    async def test_service_states_accept_partial_results_and_hide_unknown_fields(
        self,
    ):
        output = (
            b"Id=nabweatherd.service\nLoadState=loaded\nActiveState=active\n"
            b"UnitFileState=enabled\nOtherField=private-value\n\n"
            b"Id=nabradio.service\nLoadState=not-found\nActiveState=inactive\n\n"
            b"Id=nabweb.service\nLoadState=loaded\nActiveState=unrecognized\n\n"
            b"Id=foreign.service\nLoadState=loaded\nActiveState=active\n"
        )
        process = SimpleNamespace(
            communicate=AsyncMock(return_value=(output, None)), returncode=4
        )
        with patch.object(
            asyncio, "create_subprocess_exec", return_value=process
        ) as run:
            answer = await pynab.call_tool("pynab_services", {})
        command = run.call_args.args
        self.assertEqual(command[:2], ("/usr/bin/systemctl", "show"))
        self.assertEqual(set(command[4:]), set(pynab.SERVICES))
        self.assertTrue(answer["ok"])
        services = {item["service"]: item for item in answer["services"]}
        self.assertEqual(
            services["Météo"],
            {
                "service": "Météo",
                "load": "loaded",
                "runtime": "active",
                "startup": "enabled",
            },
        )
        self.assertEqual(services["Radio par badge RFID"]["load"], "not-found")
        self.assertEqual(services["Terrier"]["runtime"], "unknown")
        self.assertNotIn("private-value", json.dumps(answer))

    async def test_service_state_failure_is_explicit(self):
        with patch.object(
            asyncio, "create_subprocess_exec", side_effect=FileNotFoundError
        ):
            answer = await pynab.call_tool("pynab_services", {})
        self.assertFalse(answer["ok"])

    async def test_clock_returns_pi_local_time_with_offset(self):
        answer = await pynab.call_tool("pynab_clock", {})
        self.assertTrue(answer["ok"])
        local_time = datetime.datetime.fromisoformat(answer["local_time"])
        now = datetime.datetime.now().astimezone()
        self.assertLess(abs((now - local_time).total_seconds()), 2)
        self.assertEqual(local_time.utcoffset(), now.utcoffset())
