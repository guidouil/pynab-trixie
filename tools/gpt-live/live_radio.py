"""Play approved live radio streams on the Nabaztag audio card."""

import asyncio
import contextlib
from typing import NamedTuple


class Station(NamedTuple):
    title: str
    url: str


STATIONS = {
    "phenix": Station(
        "Radio Phénix (Caen)", "https://live.radio-campus.org:8002/caen.mp3"
    ),
    "nova": Station(
        "Radio Nova", "https://novazz.ice.infomaniak.ch/novazz-128.mp3"
    ),
    "franceinfo": Station(
        "franceinfo", "https://icecast.radiofrance.fr/franceinfo-midfi.mp3"
    ),
    "france_inter": Station(
        "France Inter", "https://icecast.radiofrance.fr/franceinter-midfi.mp3"
    ),
    "fip": Station("FIP", "https://icecast.radiofrance.fr/fip-midfi.mp3"),
    "france_culture": Station(
        "France Culture",
        "https://icecast.radiofrance.fr/franceculture-lofi.mp3",
    ),
}

TOOL = {
    "type": "function",
    "name": "pynab_radio",
    "description": (
        "Programme l’écoute en direct sur le lapin sur demande explicite. "
        "Stations disponibles : "
        + ", ".join(
            f"{key} = {station.title}" for key, station in STATIONS.items()
        )
    ),
    "parameters": {
        "type": "object",
        "properties": {"station": {"type": "string", "enum": list(STATIONS)}},
        "required": ["station"],
        "additionalProperties": False,
    },
    "strict": True,
}

START_TIMEOUT = 12
STALL_TIMEOUT = 20
MAX_PLAY_TIME = 60 * 60


class RadioError(Exception):
    """A playback failure safe to display."""


def station_request(arguments):
    if isinstance(arguments, dict) and arguments.keys() == {"station"}:
        station = arguments["station"]
        if isinstance(station, str) and station in STATIONS:
            return station
    return None


@contextlib.asynccontextmanager
async def _child_process(command, *, stdin, stdout):
    process = await asyncio.create_subprocess_exec(
        *command,
        stdin=stdin,
        stdout=stdout,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        yield process
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.terminate()
        try:
            async with asyncio.timeout(1):
                await process.communicate()
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.communicate()


async def _forward_audio(network, player, timeout, timeout_message):
    try:
        async with asyncio.timeout(timeout):
            audio = await network.stdout.read(8192)
            if not audio or player.returncode is not None:
                raise RadioError("La diffusion radio s’est interrompue.")
            player.stdin.write(audio)
            await player.stdin.drain()
    except TimeoutError as error:
        raise RadioError(timeout_message) from error


async def play(station_id, device):
    if not isinstance(station_id, str) or station_id not in STATIONS:
        raise RadioError("Station de radio inconnue.")
    network_command = (
        "/usr/bin/curl",
        "--disable",
        "--noproxy",
        "*",
        "--fail",
        "--silent",
        "--location",
        "--no-buffer",
        "--proto",
        "=https",
        "--proto-redir",
        "=https",
        "--max-redirs",
        "3",
        "--connect-timeout",
        "8",
        "--speed-limit",
        "1",
        "--speed-time",
        "15",
        "--header",
        "Icy-MetaData: 0",
        STATIONS[station_id].url,
    )
    player_command = (
        "/usr/bin/mpg123",
        "--quiet",
        "--no-control",
        "-o",
        "alsa",
        "-a",
        device,
        "-",
    )
    try:
        async with asyncio.timeout(MAX_PLAY_TIME):
            async with (
                _child_process(
                    network_command,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                ) as network,
                _child_process(
                    player_command,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.DEVNULL,
                ) as player,
            ):
                await _forward_audio(
                    network,
                    player,
                    START_TIMEOUT,
                    "La radio n’a pas démarré dans le délai prévu.",
                )
                while True:
                    await _forward_audio(
                        network,
                        player,
                        STALL_TIMEOUT,
                        "Le flux ou le lecteur radio ne répond plus.",
                    )
    except TimeoutError:
        return
    except OSError as error:
        raise RadioError(
            "Le lecteur radio ou le flux est indisponible."
        ) from error
