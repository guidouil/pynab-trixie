"""Read weather and modeled air quality for the location set in the Terrier."""

import asyncio
import contextlib
import datetime
import json
import math
import subprocess
import sys
import unicodedata
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, build_opener
from zoneinfo import ZoneInfo

FORECAST = "pynab_forecast"
AIR_QUALITY = "pynab_air_quality"
PYNAB_PYTHON = "/opt/pynab/venv/bin/python"
WORKER_TIMEOUT = 18
DB_QUERY = """
SELECT json_build_object(
    'location', (SELECT location FROM nabweatherd_config WHERE id = 1),
    'unit', (SELECT unit FROM nabweatherd_config WHERE id = 1),
    'index', (SELECT index_airquality FROM nabairqualityd_config WHERE id = 1)
)
"""
AIR_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
UNAVAILABLE = {
    FORECAST: "Les prévisions Météo-France sont momentanément indisponibles.",
    AIR_QUALITY: "Les estimations de qualité de l’air sont momentanément indisponibles.",
}
LOCATIONS = {
    "city": {
        "type": ["string", "null"],
        "description": "Ville explicitement demandée. Utiliser null pour ici ou sans lieu.",
    },
    "country_code": {
        "type": ["string", "null"],
        "description": "Code ISO à deux lettres du pays explicitement précisé, comme FR, sinon null.",
    },
    "region": {
        "type": ["string", "null"],
        "description": "Région ou code de département explicitement précisé, sinon null.",
    },
}
DAYS = {"today": (0,), "tomorrow": (1,), "both": (0, 1)}


def tool_definition(name, description, properties):
    return {
        "type": "function",
        "name": name,
        "description": description,
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        },
    }


TOOLS = [
    tool_definition(
        FORECAST,
        "Consulte le bulletin Météo-France quotidien, aujourd’hui et/ou demain, "
        "pour la ville configurée dans le Terrier ou une autre ville demandée. "
        "Annonce la date et la source. Pour une ville ambiguë, demande de préciser.",
        {**LOCATIONS, "day": {"type": "string", "enum": list(DAYS)}},
    ),
    tool_definition(
        AIR_QUALITY,
        "Consulte la qualité de l’air actuellement modélisée par Copernicus CAMS "
        "via Open-Meteo, pour la ville du Terrier ou une autre ville demandée. "
        "Annonce la source et précise qu’il s’agit d’une estimation du modèle. "
        "Pour une ville ambiguë, demande de préciser.",
        LOCATIONS,
    ),
]


class ForecastError(ValueError):
    """An explanation suitable for the voice response."""


def unavailable(message):
    return {"ok": False, "error": message}


def clean_label(value):
    if isinstance(value, str):
        value = value.strip()
        if 0 < len(value) <= 90 and value.isprintable():
            return value
    return None


def parse_arguments(name, args):
    if not isinstance(args, dict):
        raise ForecastError("La demande de bulletin est invalide.")
    allowed = LOCATIONS.keys() | ({"day"} if name == FORECAST else set())
    if args.keys() - allowed:
        raise ForecastError("La demande de bulletin est invalide.")
    result = {}
    for field in LOCATIONS:
        value = args.get(field)
        if value is not None:
            value = clean_label(value)
            if value is None or len(value) < 2:
                raise ForecastError("Le lieu demandé est invalide.")
        result[field] = value
    country = result["country_code"]
    if country is not None:
        if len(country) != 2 or not (country.isalpha() and country.isascii()):
            raise ForecastError("Précise un code de pays à deux lettres.")
        result["country_code"] = country.upper()
    if not result["city"] and (country or result["region"]):
        raise ForecastError("Précise aussi le nom de la ville.")
    if name == FORECAST:
        day = args.get("day", "both")
        if not isinstance(day, str) or day not in DAYS:
            raise ForecastError("Le bulletin couvre aujourd’hui et demain.")
        result["day"] = day
    return result


def load_config():
    try:
        reply = subprocess.run(
            [
                "/usr/bin/psql",
                "-XqwAt",
                "-h",
                "/var/run/postgresql",
                "-U",
                "pynab",
                "-d",
                "pynab",
                "-c",
                DB_QUERY,
            ],
            env={
                "PGCLIENTENCODING": "UTF8",
                "PGCONNECT_TIMEOUT": "2",
                "PGOPTIONS": "-c default_transaction_read_only=on",
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=3,
        )
        data = json.loads(reply.stdout)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return {}


def coordinates(location):
    latitude = float(location["lat"])
    longitude = float(location["lon"])
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise ValueError("Invalid coordinates")
    return latitude, longitude


def place_label(place):
    return ", ".join(
        label
        for field in ("name", "admin", "admin2", "country")
        if (label := clean_label(place.get(field)))
    )


def normalized(value):
    letters = unicodedata.normalize("NFKD", (value or "").casefold())
    return "".join(c for c in letters if c.isalnum())


def resolve_place(client, args, config):
    city = args["city"]
    if not city:
        place = config.get("location")
        if not isinstance(place, dict) or not clean_label(place.get("name")):
            raise ForecastError(
                "Indique une ville ou règle la localisation dans la météo du Terrier."
            )
        return place

    country = args["country_code"]
    region = normalized(args["region"])
    places = [
        item.raw_data
        for item in client.search_places(city)
        if clean_label(item.name)
        and (not country or item.country == country)
        and (
            not region
            or region in {normalized(item.admin), normalized(item.admin2)}
        )
    ]
    exact = [
        place
        for place in places
        if normalized(place["name"]) == normalized(city)
    ]
    choices = {place_label(place): place for place in (exact or places)}
    if len(choices) == 1:
        return next(iter(choices.values()))
    if choices:
        raise ForecastError(
            "Quel lieu précisément ? Par exemple "
            + " / ".join(list(choices)[:5])
            + "."
        )
    raise ForecastError(
        "Je n’ai pas trouvé ce lieu. Précise la ville et son pays ou sa région."
    )


def number(value):
    if type(value) not in (float, int) or not math.isfinite(value):
        raise ValueError("Invalid numeric value")
    return value


def forecast_result(forecast, place, unit, day, now):
    tz = ZoneInfo(forecast.position["timezone"])
    updated = datetime.datetime.fromtimestamp(number(forecast.updated_on), tz)
    if not -1800 <= (now - updated).total_seconds() <= 48 * 3600:
        raise ValueError("Stale forecast")
    today = now.astimezone(tz).date()
    requested = [today + datetime.timedelta(days=days) for days in DAYS[day]]
    days = {}
    for item in forecast.daily_forecast:
        try:
            date = datetime.datetime.fromtimestamp(
                number(item["dt"]), tz
            ).date()
            if date not in requested or date in days:
                continue
            low, high = (number(item["T"][key]) for key in ("min", "max"))
            condition = clean_label(item["weather12H"]["desc"])
            if not (-110 <= low <= high <= 80) or condition is None:
                continue
        except (KeyError, OSError, OverflowError, TypeError, ValueError):
            continue
        if unit == 2:
            low, high = low * 1.8 + 32, high * 1.8 + 32
        days[date] = {
            "date": date.isoformat(),
            "conditions": condition,
            "min": round(low),
            "max": round(high),
        }
    if not days:
        raise ValueError("Missing forecast")
    return {
        "ok": True,
        "location": place_label(place),
        "source": "Météo-France",
        "temperature_unit": "°F" if unit == 2 else "°C",
        "days": [days[date] for date in requested if date in days],
        "unavailable_dates": [
            date.isoformat() for date in requested if date not in days
        ],
    }


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_air(latitude, longitude):
    query = urlencode(
        {
            "latitude": latitude,
            "longitude": longitude,
            "timezone": "auto",
            "timeformat": "unixtime",
            "current": "us_aqi,us_aqi_pm2_5,pm2_5",
        }
    )
    with build_opener(NoRedirect()).open(
        f"{AIR_URL}?{query}", timeout=7
    ) as reply:
        body = reply.read(65_537)
    if len(body) > 65_536:
        raise ValueError("Air quality response too large")
    return json.loads(body)


def air_result(data, place, index, now):
    current, units = data["current"], data["current_units"]
    time = datetime.datetime.fromtimestamp(
        number(current["time"]), ZoneInfo(data["timezone"])
    )
    if not -900 <= (now - time).total_seconds() <= 3 * 3600:
        raise ValueError("Stale air quality reading")
    key = "us_aqi_pm2_5" if index == "pm25" else "us_aqi"
    value = number(current[key])
    if not 0 <= value <= 5000 or units[key] != "USAQI":
        raise ValueError("Invalid US AQI")
    value = round(value)
    levels = (
        (50, "bonne"),
        (100, "modérée"),
        (150, "mauvaise pour les personnes sensibles"),
        (200, "mauvaise"),
        (300, "très mauvaise"),
    )
    result = {
        "ok": True,
        "location": place_label(place),
        "source": "Copernicus CAMS via Open-Meteo",
        "kind": "estimation modélisée",
        "local_time": time.isoformat(timespec="minutes"),
        "scale": "US AQI PM2,5" if index == "pm25" else "US AQI global",
        "aqi": value,
        "category": next(
            (label for maximum, label in levels if value <= maximum),
            "dangereuse",
        ),
    }
    particulates = current.get("pm2_5")
    if (
        type(particulates) in (float, int)
        and 0 <= particulates <= 10_000
        and units.get("pm2_5") == "μg/m³"
    ):
        result["pm2_5_ug_m3"] = particulates
    return result


def run_worker(name, arguments):
    try:
        config = load_config()
        client = None
        if name == FORECAST or arguments["city"]:
            from meteofrance_api.client import MeteoFranceClient

            client = MeteoFranceClient()
        place = resolve_place(client, arguments, config)
        latitude, longitude = coordinates(place)
        if name == FORECAST:
            forecast = client.get_forecast(latitude, longitude)
            now = datetime.datetime.now(datetime.timezone.utc)
            return forecast_result(
                forecast, place, config.get("unit"), arguments["day"], now
            )
        air = read_air(latitude, longitude)
        now = datetime.datetime.now(datetime.timezone.utc)
        return air_result(air, place, config.get("index"), now)
    except ForecastError as error:
        return unavailable(str(error))
    except Exception:
        # Provider exceptions include URLs and location. Keep them out of the model and journal.
        return unavailable(UNAVAILABLE[name])


async def call_tool(name, arguments):
    if not isinstance(name, str) or name not in UNAVAILABLE:
        return unavailable("Outil de bulletin inconnu.")
    try:
        args = parse_arguments(name, arguments)
    except ForecastError as error:
        return unavailable(str(error))
    process = None
    try:
        async with asyncio.timeout(WORKER_TIMEOUT):
            process = await asyncio.create_subprocess_exec(
                PYNAB_PYTHON,
                "-Es",
                str(Path(__file__).resolve()),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            payload = json.dumps({"name": name, "arguments": args}).encode()
            output, _ = await process.communicate(payload)
            if process.returncode == 0:
                result = json.loads(output)
                if isinstance(result, dict) and isinstance(
                    result.get("ok"), bool
                ):
                    return result
    except (OSError, ValueError, RecursionError):
        pass
    finally:
        if process is not None and process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
    return unavailable(UNAVAILABLE[name])


if __name__ == "__main__":
    request = json.load(sys.stdin)
    print(
        json.dumps(
            run_worker(request["name"], request["arguments"]), allow_nan=False
        )
    )
