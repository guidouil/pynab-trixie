import asyncio
import base64
import contextlib
import datetime
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, patch

try:
    from websockets.asyncio.server import serve
except ImportError:
    serve = None

if serve is not None:
    spec = importlib.util.spec_from_file_location(
        "gpt_live", Path(__file__).with_name("gpt_live.py")
    )
    live = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(live)


@skipUnless(serve is not None, "Requires the pi's websockets dependency")
class LiveSessionTest(IsolatedAsyncioTestCase):
    def test_existing_install_without_profile_uses_stock_models_and_prompt(
        self,
    ):
        with TemporaryDirectory() as directory:
            profile = live.load_profile(Path(directory))
        session = live.start_event(profile)["session"]
        self.assertEqual(session["model"], "gpt-live-1.1")
        self.assertTrue(
            session["instructions"].startswith(live.DEFAULT_PROMPT)
        )
        self.assertIn("Suis le lapin blanc", session["instructions"])
        self.assertEqual(
            session["delegation"]["responses"]["model"], "gpt-6-luna"
        )

    def test_saved_personality_and_models_configure_session(self):
        data = {
            "first_name": "Émile",
            "last_name": "Grand Terrier",
            "system_prompt": "Réponds avec des phrases courtes.\nTu aimes la météo.",
            "live_model": "gpt-live-1",
            "backend_model": "gpt-6-sol",
        }
        with TemporaryDirectory() as directory:
            credentials = Path(directory)
            (credentials / live.PROFILE_FILE).write_text(
                json.dumps(data, ensure_ascii=False), encoding="utf-8"
            )
            profile = live.load_profile(credentials)
        session = live.start_event(profile)["session"]
        self.assertEqual(session["model"], "gpt-live-1")
        self.assertEqual(
            session["delegation"]["responses"]["model"], "gpt-6-sol"
        )
        self.assertTrue(
            session["instructions"].startswith(data["system_prompt"])
        )
        self.assertIn(
            "Tu t’appelles Émile Grand Terrier.", session["instructions"]
        )
        self.assertIn("<|SpawnThinking|>", session["instructions"])
        self.assertNotIn(live.DEFAULT_PROMPT, session["instructions"])

    def test_start_has_local_date_weather_news_radio_and_hosted_search(self):
        paris = datetime.timezone(datetime.timedelta(hours=2))
        start = datetime.datetime(2026, 8, 29, 0, 5, tzinfo=paris)
        with patch.object(live.datetime, "datetime") as clock:
            clock.now.return_value.astimezone.return_value = start
            session = live.start_event()["session"]
        backend = session["delegation"]["responses"]
        for instructions in (session["instructions"], backend["instructions"]):
            self.assertIn("29/08/2026 (UTC+0200)", instructions)
        self.assertIn({"type": "web_search"}, backend["tools"])
        names = {tool.get("name") for tool in backend["tools"]}
        self.assertTrue(
            {
                "pynab_forecast",
                "pynab_air_quality",
                "news_headlines",
                "pynab_radio",
            }
            <= names
        )

    def test_corrupt_profile_fails_without_logging_values(self):
        with TemporaryDirectory() as directory:
            credentials = Path(directory)
            with self.subTest("invalid type"):
                (credentials / live.PROFILE_FILE).write_text(
                    '{"first_name":false}', encoding="utf-8"
                )
                with self.assertRaisesRegex(live.LiveError, "profil GPT"):
                    live.load_profile(credentials)
            with self.subTest("invalid JSON"):
                (credentials / live.PROFILE_FILE).write_text(
                    "{", encoding="utf-8"
                )
                with self.assertRaisesRegex(live.LiveError, "profil GPT"):
                    live.load_profile(credentials)

    async def test_reserves_rabbit_streams_audio_and_releases_on_click(self):
        captured = b"\x05\x00" * (live.FRAME_BYTES // 2)
        spoken = b"\x03\x00" * (live.FRAME_BYTES // 2)
        cue = b"\x07\x00" * (live.FRAME_BYTES // 2)
        cue_played = asyncio.Event()
        captured_during_cue = asyncio.Event()
        audio_played = asyncio.Event()
        session_closed = asyncio.Event()
        ribbon_released = asyncio.Event()
        animation_stopped = asyncio.Event()

        class Microphone:
            async def readexactly(self, count):
                await asyncio.sleep(0.01)
                if count == len(cue) + live.CUE_TAIL:
                    if not cue_played.is_set():
                        raise AssertionError(
                            "Microphone must discard the queued cue"
                        )
                    captured_during_cue.set()
                return (captured * (count // len(captured) + 1))[:count]

        class Speaker:
            def write(self, data):
                if data.startswith(cue):
                    cue_played.set()
                if data == spoken:
                    audio_played.set()

            async def drain(self):
                pass

        @contextlib.asynccontextmanager
        async def alsa(command):
            yield Microphone() if command == "arecord" else Speaker()

        async def nabd(reader, writer):
            try:
                writer.write(b'{"type":"state","state":"idle"}\n')
                reservation = json.loads(await reader.readline())
                self.assertEqual(reservation["mode"], "interactive")
                self.assertEqual(reservation["events"], ["button"])
                reply = {
                    "type": "response",
                    "request_id": reservation["request_id"],
                    "status": "ok",
                }
                writer.write(json.dumps(reply).encode() + b"\n")
                writer.write(b'{"type":"state","state":"interactive"}\n')
                await writer.drain()
                message = json.loads(await reader.readline())
                self.assertTrue(audio_played.is_set())
                self.assertEqual(message["type"], "message")
                self.assertTrue(message["cancelable"])
                self.assertEqual(
                    message["body"], [{"choreography": live.NATIVE_ANIMATION}]
                )
                writer.write(b'{"type":"button_event","event":"click"}\n')
                await writer.drain()

                cancel = {
                    "type": "cancel",
                    "request_id": message["request_id"],
                }
                self.assertEqual(json.loads(await reader.readline()), cancel)
                ack = {"type": "response", "request_id": cancel["request_id"]}
                writer.write(
                    json.dumps(
                        {
                            **ack,
                            "status": "error",
                            "class": "NotPlaying",
                        }
                    ).encode()
                    + b"\n"
                )
                await writer.drain()
                self.assertEqual(json.loads(await reader.readline()), cancel)
                writer.write(
                    json.dumps({**ack, "status": "canceled"}).encode() + b"\n"
                )
                await writer.drain()
                animation_stopped.set()
                self.assertEqual(await reader.read(), b"")
                ribbon_released.set()
            finally:
                writer.close()
                await writer.wait_closed()

        async def openai(connection):
            header = connection.request.headers["Authorization"]
            self.assertEqual(header, "Bearer sk-test-key")
            event = json.loads(await connection.recv())
            self.assertEqual(event["type"], "session.start")
            session = event["session"]
            self.assertEqual(session["model"], "gpt-live-1.1")
            self.assertIn("Tu t’appelles Lupin.", session["instructions"])
            self.assertEqual(session["audio"]["format"]["rate"], live.RATE)
            self.assertFalse(session["store"])
            backend = session["delegation"]["responses"]
            self.assertEqual(backend["tool_choice"], "auto")
            self.assertIn(
                "pynab_status", {tool.get("name") for tool in backend["tools"]}
            )
            await connection.send('{"type":"session.started"}')
            event = json.loads(await connection.recv())
            self.assertTrue(cue_played.is_set())
            self.assertTrue(captured_during_cue.is_set())
            self.assertEqual(event["type"], "session.input_audio.append")
            self.assertEqual(base64.b64decode(event["audio"]), captured)

            async def responses(kind, **fields):
                await connection.send(
                    json.dumps(
                        {
                            "type": "response.event",
                            "delegation_id": "delegation-1",
                            "event": {"type": kind, **fields},
                        }
                    )
                )

            response = {"id": "response-1", "output": []}
            await responses("response.created", response=response)
            for call_id, name, arguments in (
                ("status", "pynab_status", "{}"),
                ("rabbit", "matrix_easter_egg", '{"code":"white_rabbit"}'),
                ("invalid", "pynab_status", "[]"),
            ):
                await responses(
                    "response.output_item.done",
                    item={
                        "type": "function_call",
                        "call_id": call_id,
                        "name": name,
                        "arguments": arguments,
                    },
                )
            await responses("response.completed", response=response)
            calls = {}
            while True:
                event = json.loads(await connection.recv())
                if event["type"] == "session.input_audio.append":
                    continue
                if event["type"] == "response.create":
                    self.assertEqual(event, {"type": "response.create"})
                    break
                self.assertEqual(event["type"], "response.item.create")
                self.assertEqual(event["item"]["type"], "function_call_output")
                calls[event["item"]["call_id"]] = json.loads(
                    event["item"]["output"]
                )
            self.assertEqual(list(calls), ["status", "rabbit", "invalid"])
            self.assertEqual(calls["status"], {"state": "interactive"})
            self.assertIn("text", calls["rabbit"])
            self.assertEqual(
                calls["invalid"], {"error": "Arguments de fonction invalides."}
            )
            await connection.send(
                json.dumps(
                    {
                        "type": "session.output_audio.delta",
                        "delta": base64.b64encode(spoken).decode(),
                    }
                )
            )
            async for message in connection:
                if json.loads(message)["type"] == "session.close":
                    await connection.send('{"type":"session.closed"}')
                    session_closed.set()
                    return

        async with asyncio.timeout(3):
            async with await asyncio.start_server(nabd, "127.0.0.1", 0) as hw:
                async with serve(openai, "127.0.0.1", 0) as ws:
                    ws_port = ws.sockets[0].getsockname()[1]
                    with (
                        patch.object(
                            live, "NABD", hw.sockets[0].getsockname()
                        ),
                        patch.object(
                            live, "LIVE_URL", f"ws://127.0.0.1:{ws_port}"
                        ),
                        patch.object(live, "alsa_process", alsa),
                        patch.object(
                            live,
                            "listening_sound",
                            AsyncMock(return_value=cue),
                        ),
                        patch.object(
                            live.pynab_tools,
                            "call_tool",
                            AsyncMock(return_value={"state": "interactive"}),
                        ) as call_pynab,
                        patch.object(live, "notify_ready") as ready,
                    ):
                        await live.run("sk-test-key", {"first_name": "Lupin"})
                        ready.assert_called_once()
                        call_pynab.assert_awaited_once_with("pynab_status", {})
                    await session_closed.wait()
                    await ribbon_released.wait()
        self.assertTrue(audio_played.is_set())
        self.assertTrue(animation_stopped.is_set())

    async def test_silent_server_output_keeps_microphone_open(self):
        playback = live.Playback()
        played = asyncio.Event()
        playback.pending.extend(live.SILENCE)

        class Speaker:
            def write(self, data):
                if data == live.SILENCE:
                    played.set()

            async def drain(self):
                pass

        async with asyncio.timeout(1):
            await live.until_first(playback.play(Speaker()), played.wait())
        self.assertEqual(playback.mute_until, 0)
        self.assertFalse(playback.spoken.is_set())

    async def test_radio_handoff_drains_voice_and_button_stops_radio(self):
        active_audio = set()
        voiced = asyncio.Event()
        closed = asyncio.Event()
        radio_started = asyncio.Event()
        radio_stopped = asyncio.Event()
        confirmation = b"\x05\x00" * (live.FRAME_BYTES // 2)

        class FakeAudio:
            async def readexactly(self, count):
                await asyncio.sleep(live.FRAME_TIME)
                return bytes(count)

            def write(self, data):
                if data == confirmation:
                    voiced.set()

            async def drain(self):
                pass

        @contextlib.asynccontextmanager
        async def alsa(command):
            active_audio.add(command)
            try:
                yield FakeAudio()
            finally:
                active_audio.remove(command)

        @contextlib.asynccontextmanager
        async def reserve():
            try:
                yield None, None
            finally:
                self.assertTrue(radio_stopped.is_set())

        class Button:
            def __init__(self, _):
                pass

            async def watch(self, reader, clicked):
                await radio_started.wait()
                clicked.set()
                await asyncio.Future()

            def start(self):
                pass

            async def stop(self):
                pass

        async def play_radio(station, device):
            self.assertEqual(station, "phenix")
            self.assertEqual(device, live.DEVICE)
            self.assertTrue(voiced.is_set() and closed.is_set())
            self.assertEqual(active_audio, set())
            radio_started.set()
            try:
                await asyncio.Future()
            finally:
                radio_stopped.set()

        async def openai(connection):
            await connection.recv()
            await connection.send('{"type":"session.started"}')

            async def responses(kind, body):
                await connection.send(
                    json.dumps(
                        {
                            "type": "response.event",
                            "delegation_id": "radio-del",
                            "event": {"type": kind, **body},
                        }
                    )
                )

            async def audio(samples):
                await connection.send(
                    json.dumps(
                        {
                            "type": "session.output_audio.delta",
                            "delta": base64.b64encode(samples).decode(),
                        }
                    )
                )

            lifecycle = {"response": {"id": "radio"}}
            for kind, body in (
                ("response.created", lifecycle),
                (
                    "response.output_item.done",
                    {
                        "item": {
                            "type": "function_call",
                            "name": "pynab_radio",
                            "call_id": "radio-call",
                            "arguments": '{"station":"phenix"}',
                        }
                    },
                ),
                ("response.completed", lifecycle),
            ):
                await responses(kind, body)
            async for data in connection:
                event = json.loads(data)
                if event["type"] == "response.item.create":
                    self.assertEqual(event["item"]["call_id"], "radio-call")
                    self.assertEqual(
                        json.loads(event["item"]["output"])["status"],
                        "requested",
                    )
                elif event["type"] == "response.create":
                    await audio(b"\x01" * live.FRAME_BYTES)
                    await asyncio.sleep(0.7)
                    continuation = {"response": {"id": "confirmation"}}
                    await responses("response.created", continuation)
                    await responses("response.completed", continuation)
                    await audio(confirmation * 10)
                elif event["type"] == "session.close":
                    self.assertTrue(voiced.is_set())
                    closed.set()
                    await connection.send('{"type":"session.closed"}')
                    return

        async with asyncio.timeout(4), serve(openai, "127.0.0.1", 0) as ws:
            url = f"ws://127.0.0.1:{ws.sockets[0].getsockname()[1]}"
            with (
                patch.object(live, "LIVE_URL", url),
                patch.object(live, "alsa_process", alsa),
                patch.object(live, "announce_listening", AsyncMock()),
                patch.object(
                    live, "listening_sound", AsyncMock(return_value=b"")
                ),
                patch.object(live, "notify_ready"),
                patch.object(live, "reserve_rabbit", reserve),
                patch.object(live, "ReplyAnimation", Button),
                patch.object(live.live_radio, "play", play_radio),
            ):
                await live.run("sk-test-key")
        self.assertTrue(radio_stopped.is_set())

    async def test_reply_animation_ends_on_silence_and_restarts(self):
        playback = live.Playback()
        stopped = asyncio.Event()
        gestures = []

        class Animation:
            def start(self):
                gestures.append("start")

            async def stop(self):
                gestures.append("stop")
                stopped.set()

        async def speak_twice():
            clock = asyncio.get_running_loop()
            for _ in range(2):
                playback.mute_until = clock.time() + 0.02
                playback.spoken.set()
                await stopped.wait()
                stopped.clear()

        async with asyncio.timeout(1):
            await live.until_first(
                playback.animate(Animation()), speak_twice()
            )
        self.assertEqual(gestures[:4], ["start", "stop", "start", "stop"])

    async def test_quota_error_does_not_open_microphone(self):
        async def openai(connection):
            await connection.recv()
            await connection.send(
                '{"type":"error","error":{"code":"credit_balance_exhausted"}}'
            )
            self.assertEqual(
                json.loads(await connection.recv())["type"], "session.close"
            )
            await connection.send('{"type":"session.closed"}')

        async with asyncio.timeout(3):
            async with serve(openai, "127.0.0.1", 0) as ws:
                ws_port = ws.sockets[0].getsockname()[1]
                with (
                    patch.object(
                        live, "LIVE_URL", f"ws://127.0.0.1:{ws_port}"
                    ),
                    patch.object(live, "alsa_process") as alsa,
                ):
                    with self.assertRaisesRegex(live.LiveError, "Crédits API"):
                        await live.converse("sk-test-key")
                alsa.assert_not_called()
