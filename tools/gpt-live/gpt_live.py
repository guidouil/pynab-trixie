#!/usr/bin/env python3
"""One on-demand GPT-Live voice conversation using the rabbit's audio card."""

import asyncio
import base64
import contextlib
import datetime
import json
import os
import signal
import socket
import sys
from pathlib import Path

import easter_eggs
import pynab_tools
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus, WebSocketException

NABD = ("127.0.0.1", 10543)
LIVE_URL = "wss://api.openai.com/v1/live/sessions"
DEVICE = "plughw:CARD=tagtagtagsound,DEV=0"
RATE = 16000
FRAME_TIME = 0.04
FRAME_BYTES = 1280
SILENCE = bytes(FRAME_BYTES)
MAX_OUTPUT = RATE * 2 * 15
CUE_FILE = "/opt/pynab/nabd/sounds/asr/listen.mp3"
CUE_TAIL = 5 * FRAME_BYTES
ANIMATION_ID = "gpt-live-speaking"
NATIVE_ANIMATION = "urn:x-chor:streaming"
AUTH_ERROR = 10
CREDIT_ERROR = 11
RABBIT_BUSY = 12
SESSION_ERROR = 13
CLOSE_REASONS = {
    "close_requested",
    "expired",
    "content",
    "remote_hangup",
    "connection_lost",
}


class LiveError(Exception):
    """A service error with a message safe to log."""

    def __init__(self, message, status=SESSION_ERROR):
        super().__init__(message)
        self.status = status


DEFAULT_PROMPT = (
    "Tu incarnes un lapin Nabaztag. Réponds en français, "
    "naturellement et en quelques phrases. Attends que la personne "
    "parle en premier. Confie les questions complexes au modèle délégué."
)
TOOL_ROUTING = (
    "Pour une question sur l’état de ce lapin, ses services Pynab ou son heure "
    "locale, délègue la vérification, puis réponds à partir du résultat. "
    "Annonce clairement une information indisponible."
)
BACKEND_INSTRUCTIONS = (
    "Pour l’état de ce lapin, ses services Pynab ou son heure locale, appelle "
    "la fonction correspondante et résume son résultat en français. L’état "
    "interactif est normal pendant cette conversation. Pour une demande de "
    "modification ou de prévision météo, explique la limite des outils Pynab. "
    "Si la demande ne relève pas des fonctions locales, réponds normalement."
)
PROFILE_FILE = "gpt-live-profile.json"


def load_profile(credentials):
    try:
        profile = json.loads(
            (credentials / PROFILE_FILE).read_text(encoding="utf-8")
        )
    except FileNotFoundError:
        return {}
    except ValueError as error:
        raise LiveError("Le profil GPT‑Live est invalide.") from error
    if not isinstance(profile, dict) or any(
        not isinstance(value, str) for value in profile.values()
    ):
        raise LiveError("Le profil GPT‑Live est invalide.")
    return profile


def start_event(profile=None):
    profile = profile or {}
    model = profile.get("live_model") or "gpt-live-1.1"
    instructions = profile.get("system_prompt") or DEFAULT_PROMPT
    name = " ".join(
        filter(None, (profile.get("first_name"), profile.get("last_name")))
    )
    if name:
        instructions += f"\n\nTu t’appelles {name}."
    instructions += f"\n\n{TOOL_ROUTING}\n{easter_eggs.INSTRUCTIONS}"
    if model == "gpt-live-1":
        instructions += "\n\nLorsque tu sollicites le modèle délégué, génère <|SpawnThinking|>."
    return {
        "type": "session.start",
        "session": {
            "model": model,
            "instructions": instructions,
            "audio": {
                "format": {"type": "audio/pcm", "rate": RATE},
                "output": {"voice": "brise"},
            },
            "delegation": {
                "type": "responses",
                "responses": {
                    "model": profile.get("backend_model") or "gpt-6-luna",
                    "instructions": f"{BACKEND_INSTRUCTIONS}\n{easter_eggs.INSTRUCTIONS}",
                    "tools": [*pynab_tools.TOOLS, easter_eggs.TOOL],
                    "tool_choice": "auto",
                },
            },
            "store": False,
        },
    }


async def read_nabd(reader):
    line = await reader.readline()
    if not line:
        raise LiveError("Connexion au démon Pynab interrompue.")
    return json.loads(line)


@contextlib.asynccontextmanager
async def reserve_rabbit():
    writer = None
    try:
        async with asyncio.timeout(8):
            reader, writer = await asyncio.open_connection(*NABD)
            while (packet := await read_nabd(reader)).get("type") != "state":
                pass
            if packet.get("state") != "idle":
                raise LiveError(
                    "Le lapin doit être éveillé et au repos.", RABBIT_BUSY
                )
            expiry = datetime.datetime.now(datetime.timezone.utc)
            expiry += datetime.timedelta(seconds=8)
            reservation = {
                "type": "mode",
                "mode": "interactive",
                "events": ["button"],
                "request_id": "gpt-live-mode",
                "expiration": expiry.isoformat(),
            }
            writer.write(json.dumps(reservation).encode() + b"\r\n")
            await writer.drain()
            acknowledged = interactive = False
            while not (acknowledged and interactive):
                packet = await read_nabd(reader)
                if packet.get("request_id") == "gpt-live-mode":
                    if packet.get("status") != "ok":
                        raise LiveError(
                            "Pynab a refusé la réservation audio.", RABBIT_BUSY
                        )
                    acknowledged = True
                if packet.get("type") == "state":
                    interactive = packet.get("state") == "interactive"
        yield reader, writer
    finally:
        if writer is not None:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()


def nabd_packet(packet):
    return json.dumps(packet).encode() + b"\r\n"


def cancel_animation_packet():
    return nabd_packet({"type": "cancel", "request_id": ANIMATION_ID})


class ReplyAnimation:
    def __init__(self, writer):
        self.writer = writer
        self.finished = asyncio.Event()
        self.finished.set()

    async def watch(self, reader, clicked):
        while True:
            packet = await read_nabd(reader)
            if (
                packet.get("type") == "button_event"
                and packet.get("event") == "click"
            ):
                if not clicked.is_set():
                    print(
                        "Session GPT‑Live arrêtée par le bouton.", flush=True
                    )
                    clicked.set()
            if (
                packet.get("type") == "state"
                and packet.get("state") != "interactive"
            ):
                raise LiveError("Pynab a retiré la réservation audio.")
            if (
                packet.get("type") == "response"
                and packet.get("request_id") == ANIMATION_ID
                and packet.get("status") in {"ok", "canceled"}
            ):
                self.finished.set()

    def start(self):
        if self.finished.is_set():
            self.finished.clear()
            # Use the same `message` path as the weather and other native replies.
            # Pynab clears the LEDs when this choreography-only message is canceled.
            expires = datetime.datetime.now(
                datetime.timezone.utc
            ) + datetime.timedelta(seconds=1)
            self.writer.write(
                nabd_packet(
                    {
                        "type": "message",
                        "request_id": ANIMATION_ID,
                        "cancelable": True,
                        "expiration": expires.isoformat(),
                        "body": [{"choreography": NATIVE_ANIMATION}],
                    }
                )
            )

    async def stop(self):
        for _ in range(10):
            if self.finished.is_set():
                return
            self.writer.write(cancel_animation_packet())
            try:
                await asyncio.wait_for(self.finished.wait(), timeout=0.15)
            except TimeoutError:
                continue
        # If Pynab has not acknowledged the cancellation, never queue a second
        # message over it. systemd also retries cleanup when the process exits.


def stop_orphan_animation():
    # The service can be killed before its Python cleanup. Cancel by exact ID,
    # even when the interactive connection that started the message is gone.
    try:
        with socket.create_connection(NABD, timeout=1) as sock:
            sock.sendall(cancel_animation_packet())
            with sock.makefile("rb") as stream:
                for _ in range(4):
                    packet = json.loads(stream.readline(65537))
                    if packet.get("request_id") == ANIMATION_ID:
                        break
    except (OSError, ValueError):
        pass


async def send_event(connection, event):
    await connection.send(json.dumps(event))


def api_error(code):
    if code in {
        "credit_balance_exhausted",
        "insufficient_quota",
        "rate_limit_exceeded",
    }:
        return LiveError(
            "Crédits API ou limite de débit épuisés.", CREDIT_ERROR
        )
    if code in {
        "invalid_api_key",
        "model_not_found",
        "insufficient_permissions",
    }:
        return LiveError("Clé API refusée ou modèle inaccessible.", AUTH_ERROR)
    return LiveError("OpenAI a refusé la session ou la réponse GPT‑Live.")


async def read_event(connection):
    event = json.loads(await connection.recv())
    if event.get("type") == "error":
        raise api_error(event.get("error", {}).get("code"))
    if event.get("type") == "response.event":
        response_event = event.get("event", {})
        if response_event.get("type") == "response.failed":
            error = response_event.get("response", {}).get("error") or {}
            raise api_error(error.get("code"))
    return event


class DelegatedTools:
    def __init__(self):
        self.responses = {}
        self.ready = asyncio.Queue()

    def receive(self, event):
        delegation_id = event.get("delegation_id")
        response_event = event["event"]
        kind = response_event.get("type")
        response_id = response_event.get("response", {}).get("id")
        if kind == "response.created" and response_id:
            self.responses[delegation_id] = (response_id, {})
        response = self.responses.get(delegation_id)
        if response is None:
            return
        active_id, calls = response
        if kind == "response.output_item.done":
            item = response_event.get("item", {})
            call_id = item.get("call_id")
            if item.get("type") == "function_call" and call_id:
                calls.setdefault(call_id, item)
        elif (
            kind in {"response.completed", "response.incomplete"}
            and response_id == active_id
        ):
            del self.responses[delegation_id]
            if kind == "response.completed" and calls:
                self.ready.put_nowait(calls)

    async def run(self, connection):
        while True:
            calls = await self.ready.get()
            results = await asyncio.gather(
                *(tool_result(item) for item in calls.values())
            )
            for call_id, result in zip(calls, results):
                await send_event(
                    connection,
                    {
                        "type": "response.item.create",
                        "item": {
                            "type": "function_call_output",
                            "call_id": call_id,
                            "output": json.dumps(result, ensure_ascii=False),
                        },
                    },
                )
            await send_event(connection, {"type": "response.create"})


async def tool_result(item):
    try:
        raw_arguments = item.get("arguments")
        if not isinstance(raw_arguments, str) or len(raw_arguments) > 4096:
            raise ValueError
        arguments = json.loads(raw_arguments)
        if not isinstance(arguments, dict):
            raise ValueError
    except (ValueError, RecursionError):
        return {"error": "Arguments de fonction invalides."}
    if item.get("name") == easter_eggs.TOOL["name"]:
        return await easter_eggs.call_tool(arguments)
    return await pynab_tools.call_tool(item.get("name"), arguments)


async def await_session_start(connection):
    async with asyncio.timeout(10):
        while True:
            event = await read_event(connection)
            if event.get("type") == "session.started":
                return
            if event.get("type") == "session.closed":
                raise LiveError(
                    "La session GPT‑Live a été fermée au démarrage."
                )


@contextlib.asynccontextmanager
async def alsa_process(command):
    args = ["-q", "-D", DEVICE, "-t", "raw", "-f", "S16_LE"]
    args += ["-r", str(RATE), "-c", "1"]
    capture = command == "arecord"
    args += ["--buffer-time=160000", "--period-time=40000"]
    child = await asyncio.create_subprocess_exec(
        command,
        *args,
        stdin=(
            asyncio.subprocess.DEVNULL if capture else asyncio.subprocess.PIPE
        ),
        stdout=(
            asyncio.subprocess.PIPE if capture else asyncio.subprocess.DEVNULL
        ),
    )
    try:
        yield child.stdout if capture else child.stdin
    finally:
        # Stop the child without waiting for any queued sound to finish playing.
        if child.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                child.terminate()
            try:
                await asyncio.wait_for(child.communicate(), timeout=1)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    child.kill()
                await child.communicate()


async def listening_sound():
    decoder = await asyncio.create_subprocess_exec(
        "/usr/bin/mpg123",
        "-q",
        "-s",
        "-m",
        "-r",
        str(RATE),
        "-e",
        "s16",
        CUE_FILE,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(3):
            sound, _ = await decoder.communicate()
    finally:
        if decoder.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                decoder.kill()
            await decoder.communicate()
    if decoder.returncode or not 0 < len(sound) <= RATE * 2 or len(sound) % 2:
        raise LiveError("Signal d’écoute Pynab indisponible.")
    return sound


async def announce_listening(microphone, speaker, cue):
    async with asyncio.timeout(3):
        await microphone.readexactly(FRAME_BYTES)
        speaker.write(cue + bytes(CUE_TAIL + FRAME_BYTES * 3))
        await speaker.drain()
        # Discard the microphone samples that contain the speaker's listening cue.
        await microphone.readexactly(len(cue) + CUE_TAIL)


class Playback:
    def __init__(self):
        self.pending = bytearray()
        self.mute_until = 0.0
        self.spoken = asyncio.Event()
        self.session_closed = False

    async def receive(self, connection, tools):
        while True:
            event = await read_event(connection)
            if event.get("type") == "session.closed":
                self.session_closed = True
                reason = event.get("reason")
                if isinstance(reason, str) and reason in CLOSE_REASONS:
                    print(
                        f"Fermeture de la session GPT‑Live : {reason}.",
                        flush=True,
                    )
                if reason == "connection_lost":
                    raise LiveError("Connexion GPT‑Live interrompue.")
                return
            if event.get("type") == "session.output_audio.delta":
                data = base64.b64decode(event["delta"], validate=True)
                if len(data) % 2 or len(self.pending) + len(data) > MAX_OUTPUT:
                    raise LiveError(
                        "Flux audio GPT‑Live invalide ou trop rapide."
                    )
                self.pending.extend(data)
            elif event.get("type") == "response.event":
                tools.receive(event)

    async def play(self, speaker):
        loop = asyncio.get_running_loop()
        next_frame = loop.time()
        while True:
            frame = bytes(self.pending[:FRAME_BYTES]).ljust(FRAME_BYTES, b"\0")
            del self.pending[:FRAME_BYTES]
            # shortcut: gate audible playback until there is echo cancellation.
            # GPT-Live also sends silent frames while listening to the microphone.
            if frame != SILENCE:
                self.mute_until = loop.time() + 0.35
            speaker.write(frame)
            await speaker.drain()
            if frame != SILENCE:
                self.spoken.set()
            now = loop.time()
            next_frame = max(next_frame + FRAME_TIME, now)
            await asyncio.sleep(next_frame - now)

    async def animate(self, animation):
        loop = asyncio.get_running_loop()
        try:
            while True:
                await self.spoken.wait()
                if loop.time() < self.mute_until:
                    animation.start()
                    while (delay := self.mute_until - loop.time()) > 0:
                        await asyncio.sleep(delay)
                self.spoken.clear()
                await animation.stop()
        finally:
            await animation.stop()

    async def capture(self, microphone, connection):
        loop = asyncio.get_running_loop()
        while True:
            frame = await microphone.readexactly(FRAME_BYTES)
            if loop.time() < self.mute_until:
                frame = SILENCE
            await send_event(
                connection,
                {
                    "type": "session.input_audio.append",
                    "audio": base64.b64encode(frame).decode("ascii"),
                },
            )


def notify_ready():
    address = os.environ.get("NOTIFY_SOCKET")
    if address:
        if address.startswith("@"):
            address = "\0" + address[1:]
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notifier:
            notifier.sendto(b"READY=1", address)


async def until_first(*work):
    tasks = [asyncio.create_task(item) for item in work]
    try:
        done, _ = await asyncio.wait(
            tasks, return_when=asyncio.FIRST_COMPLETED
        )
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def close_session(connection):
    try:
        async with asyncio.timeout(3):
            await send_event(connection, {"type": "session.close"})
            while (await read_event(connection)).get(
                "type"
            ) != "session.closed":
                pass
    except (TimeoutError, WebSocketException, OSError, LiveError):
        pass


async def converse(key, animation=None, profile=None):
    async with connect(
        LIVE_URL,
        additional_headers={"Authorization": f"Bearer {key}"},
        proxy=None,
        compression=None,
        open_timeout=10,
        close_timeout=1,
        max_size=512 * 1024,
        max_queue=8,
    ) as connection:
        await send_event(connection, start_event(profile))
        playback = Playback()
        tools = DelegatedTools()
        try:
            await await_session_start(connection)
            cue = await listening_sound()
            async with alsa_process("arecord") as microphone:
                async with alsa_process("aplay") as speaker:
                    await announce_listening(microphone, speaker, cue)
                    notify_ready()
                    print("Session GPT‑Live prête.", flush=True)
                    tasks = [
                        playback.capture(microphone, connection),
                        playback.receive(connection, tools),
                        playback.play(speaker),
                        tools.run(connection),
                    ]
                    if animation is not None:
                        tasks.append(playback.animate(animation))
                    await until_first(*tasks)
        finally:
            if not playback.session_closed:
                await close_session(connection)


async def stop_on_service_request(stopping):
    await stopping.wait()
    print("Arrêt demandé à la session GPT‑Live.", flush=True)


async def run(key, profile=None):
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stopping.set)
    try:
        async with reserve_rabbit() as (reader, writer):
            clicked = asyncio.Event()
            animation = ReplyAnimation(writer)
            audio = asyncio.create_task(
                until_first(
                    converse(key, animation, profile),
                    clicked.wait(),
                    stop_on_service_request(stopping),
                )
            )
            control = asyncio.create_task(animation.watch(reader, clicked))
            try:
                done, _ = await asyncio.wait(
                    (audio, control), return_when=asyncio.FIRST_COMPLETED
                )
                for task in done:
                    task.result()
            finally:
                # Leave the control reader alive while `converse` cancels the animation.
                audio.cancel()
                await asyncio.gather(audio, return_exceptions=True)
                control.cancel()
                await asyncio.gather(control, return_exceptions=True)
    finally:
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.remove_signal_handler(sig)


def main():
    try:
        credentials = Path(os.environ["CREDENTIALS_DIRECTORY"])
        key = (
            (credentials / "gpt-live.key").read_text(encoding="ascii").strip()
        )
        if not key.startswith("sk-") or any(char.isspace() for char in key):
            raise LiveError(
                "La clé API GPT‑Live est absente ou invalide.", AUTH_ERROR
            )
        asyncio.run(run(key, load_profile(credentials)))
    except InvalidStatus as error:
        status = error.response.status_code
        if status in {401, 403}:
            print("Clé API refusée ou modèle inaccessible.", file=sys.stderr)
            return AUTH_ERROR
        if status == 429:
            print("Crédits API ou limite de débit épuisés.", file=sys.stderr)
            return CREDIT_ERROR
        print(f"Connexion GPT‑Live refusée (HTTP {status}).", file=sys.stderr)
        return SESSION_ERROR
    except LiveError as error:
        print(error, file=sys.stderr)
        return error.status
    except (
        KeyError,
        ValueError,
        OSError,
        EOFError,
        WebSocketException,
    ) as error:
        # Avoid displaying raw upstream events, transcripts, or headers in logs.
        print(
            f"Session GPT‑Live interrompue ({type(error).__name__}).",
            file=sys.stderr,
        )
        return SESSION_ERROR
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--stop-animation"]:
        stop_orphan_animation()
    else:
        sys.exit(main())
