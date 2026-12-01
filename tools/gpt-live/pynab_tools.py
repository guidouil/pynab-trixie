"""Read-only queries for GPT-Live on the same Pi as Pynab."""

import asyncio
import contextlib
import datetime
import json

NABD = ("127.0.0.1", 10543)
STATUS_TIMEOUT = 3
COMMAND_TIMEOUT = 4
GESTALT_ID = "gpt-live-status"
SERVICES_UNAVAILABLE = "Les états des services Pynab sont indisponibles."
NABD_STATES = {"idle", "asleep", "interactive", "playing", "recording"}
MODELS = {"2018", "2019_TAG", "2019_TAGTAG", "2022_NFC"}
SERVICES = {
    "nabd.service": "Cœur Pynab",
    "nabweb.service": "Terrier",
    "nginx.service": "Serveur web du Terrier",
    "nabclockd.service": "Horloge",
    "nabweatherd.service": "Météo",
    "nabairqualityd.service": "Qualité de l’air",
    "nabsurprised.service": "Humeurs et surprises",
    "nab8balld.service": "Gourou",
    "nabtaichid.service": "Taï-chi",
    "nabbookd.service": "Livres",
    "nabradio.service": "Radio par badge RFID",
    "nabiftttd.service": "IFTTT",
    "nabmastodond.service": "Mastodon",
    "nabwebhook.service": "Webhook",
    "nabassistd.service": "Home Assistant Assist",
    "nabhomeassistantd.service": "Home Assistant",
    "nabgptlive-button.service": "Bouton GPT-Live",
    "nabgptlived.service": "Session GPT-Live",
}
UNIT_STATES = {
    "LoadState": {"loaded", "not-found", "masked", "error", "bad-setting"},
    "ActiveState": {
        "active",
        "inactive",
        "failed",
        "activating",
        "deactivating",
        "reloading",
        "maintenance",
        "refreshing",
    },
    "UnitFileState": {
        "enabled",
        "enabled-runtime",
        "disabled",
        "static",
        "indirect",
        "masked",
        "masked-runtime",
        "generated",
        "transient",
        "linked",
        "linked-runtime",
        "alias",
    },
}

DESCRIPTIONS = {
    "pynab_status": (
        "Interroge le démon Pynab pour connaître le véritable état du lapin, "
        "son modèle, la présence du lecteur de badges RFID, la prise en "
        "charge du microphone, l’état des oreilles et depuis quand le démon "
        "tourne. L’état interactive est normal lors d’une session GPT-Live."
    ),
    "pynab_services": (
        "Vérifie si les services natifs du Terrier sont installés, actifs "
        "ou en échec, et activés au démarrage. Inclut l’horloge, la météo, la "
        "qualité de l’air, les humeurs, la radio par badge et les intégrations. "
        "Renvoie l’état du service, sans bulletin météo ni modification."
    ),
    "pynab_clock": (
        "Lit la date et l’heure locales du Raspberry Pi, avec le décalage "
        "actuel du fuseau. Utilise cet outil pour donner l’heure du lapin."
    ),
}

TOOLS = [
    {
        "type": "function",
        "name": name,
        "description": description,
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
            "additionalProperties": False,
        },
    }
    for name, description in DESCRIPTIONS.items()
]


def status_result(packet):
    state = packet.get("state")
    if not isinstance(state, str) or state not in NABD_STATES:
        raise ValueError("Invalid Pynab state")
    result = {"ok": True, "state": state}
    uptime = packet.get("uptime")
    if type(uptime) is int and uptime >= 0:
        result["nabd_uptime_seconds"] = uptime
    if isinstance(hardware := packet.get("hardware"), dict):
        model = hardware.get("model")
        if isinstance(model, str) and model in MODELS:
            result["hardware_model"] = model
        for field in ("sound_input", "rfid"):
            if isinstance(value := hardware.get(field), bool):
                result[field] = value
        for field in ("left_ear_status", "right_ear_status"):
            if isinstance(value := hardware.get(field), str):
                if value == "broken":
                    result[field] = "broken"
                elif value.startswith("ok ("):
                    result[field] = "ok"
    return result


async def rabbit_status():
    writer = None
    try:
        async with asyncio.timeout(STATUS_TIMEOUT):
            reader, writer = await asyncio.open_connection(*NABD, limit=8192)
            writer.write(
                json.dumps(
                    {"type": "gestalt", "request_id": GESTALT_ID}
                ).encode()
                + b"\r\n"
            )
            await writer.drain()
            while line := await reader.readline():
                packet = json.loads(line)
                if (
                    isinstance(packet, dict)
                    and packet.get("type") == "response"
                    and packet.get("request_id") == GESTALT_ID
                ):
                    return status_result(packet)
    except (OSError, ValueError, RecursionError):
        pass
    finally:
        if writer is not None:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
    return {"ok": False, "error": "Le démon Pynab ne répond pas."}


def services_result(output):
    reported = {}
    for block in output.split("\n\n"):
        fields = dict(
            line.split("=", 1) for line in block.splitlines() if "=" in line
        )
        unit = fields.get("Id")
        if (
            unit in SERVICES
            and fields.get("LoadState") in UNIT_STATES["LoadState"]
        ):
            reported[unit] = fields
    if not reported:
        return {"ok": False, "error": SERVICES_UNAVAILABLE}

    def field(unit, name):
        value = reported.get(unit, {}).get(name)
        return value if value in UNIT_STATES[name] else "unknown"

    return {
        "ok": True,
        "services": [
            {
                "service": label,
                "load": field(unit, "LoadState"),
                "runtime": field(unit, "ActiveState"),
                "startup": field(unit, "UnitFileState"),
            }
            for unit, label in SERVICES.items()
        ],
    }


async def service_states():
    process = None
    try:
        async with asyncio.timeout(COMMAND_TIMEOUT):
            process = await asyncio.create_subprocess_exec(
                "/usr/bin/systemctl",
                "show",
                "--no-pager",
                "--property=Id,LoadState,ActiveState,UnitFileState",
                *SERVICES,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            output, _ = await process.communicate()
            # A missing optional unit can set a failure exit code alongside useful states.
            return services_result(output.decode(errors="replace"))
    except OSError:
        return {"ok": False, "error": SERVICES_UNAVAILABLE}
    finally:
        if process is not None and process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()


async def call_tool(name, arguments):
    if not isinstance(arguments, dict) or arguments:
        return {
            "ok": False,
            "error": "Cet outil Pynab n’accepte aucun argument.",
        }
    if name == "pynab_status":
        return await rabbit_status()
    if name == "pynab_services":
        return await service_states()
    if name == "pynab_clock":
        now = datetime.datetime.now().astimezone()
        return {"ok": True, "local_time": now.isoformat(timespec="seconds")}
    return {"ok": False, "error": "Outil Pynab inconnu."}
