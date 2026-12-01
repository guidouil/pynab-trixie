import asyncio
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

import live_radio


class LiveRadioTest(IsolatedAsyncioTestCase):
    def test_requests_only_catalogued_stations(self):
        self.assertEqual(
            live_radio.station_request({"station": "phenix"}), "phenix"
        )
        for arguments in (
            {},
            {"station": None},
            {"station": "https://example.test/stream"},
            {"station": "inconnue"},
            {"station": "phenix", "url": "https://example.test/stream"},
        ):
            self.assertIsNone(live_radio.station_request(arguments))

    def processes(self):
        network = SimpleNamespace(
            returncode=None,
            stdout=asyncio.StreamReader(),
            terminate=Mock(),
            communicate=AsyncMock(),
        )
        player = SimpleNamespace(
            returncode=None,
            stdin=SimpleNamespace(write=Mock(), drain=AsyncMock()),
            terminate=Mock(),
            communicate=AsyncMock(),
        )
        start = self.enterContext(
            patch.object(
                asyncio,
                "create_subprocess_exec",
                side_effect=[network, player],
            )
        )
        return network, player, start

    async def test_cancellation_closes_the_stream_and_alsa_player(self):
        network, player, start = self.processes()
        network.stdout.feed_data(b"station audio")
        written = asyncio.Event()
        player.stdin.drain.side_effect = written.set
        playing = asyncio.create_task(live_radio.play("phenix", "fixture"))
        await asyncio.wait_for(written.wait(), 1)
        playing.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await playing
        player.stdin.write.assert_called_once_with(b"station audio")
        network.terminate.assert_called_once_with()
        player.terminate.assert_called_once_with()
        network.communicate.assert_awaited_once()
        player.communicate.assert_awaited_once()
        self.assertEqual(
            start.call_args_list[0].args[-1],
            "https://live.radio-campus.org:8002/caen.mp3",
        )
        self.assertEqual(
            start.call_args_list[1].args[-3:], ("-a", "fixture", "-")
        )

    async def test_startup_timeout_reaps_children(self):
        network, player, _ = self.processes()
        with (
            patch.object(live_radio, "START_TIMEOUT", 0.01),
            self.assertRaisesRegex(live_radio.RadioError, "pas démarré"),
        ):
            await live_radio.play("fip", "fixture")
        network.terminate.assert_called_once_with()
        player.terminate.assert_called_once_with()
        player.stdin.write.assert_not_called()

    async def test_total_time_limit_ends_playback_normally(self):
        network, player, _ = self.processes()
        network.stdout.feed_data(b"station audio")
        with patch.object(live_radio, "MAX_PLAY_TIME", 0.01):
            await live_radio.play("nova", "fixture")
        player.stdin.write.assert_called_once()
        network.terminate.assert_called_once_with()
        player.terminate.assert_called_once_with()
