import datetime
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch

spec = importlib.util.spec_from_file_location(
    "local_forecast", Path(__file__).with_name("local_forecast.py")
)
weather = importlib.util.module_from_spec(spec)
spec.loader.exec_module(weather)

NOW = datetime.datetime(2026, 12, 1, 23, 55, tzinfo=datetime.timezone.utc)
PARIS = {
    "name": "Paris",
    "country": "FR",
    "admin2": "75",
    "lat": 48.8,
    "lon": 2.3,
}
TEXAS = {
    "name": "Paris",
    "country": "US",
    "admin": "Texas",
    "lat": 33.6,
    "lon": -95.5,
}


def day(date, conditions, low, high):
    return {
        "dt": datetime.datetime(
            2026, 12, date, tzinfo=datetime.timezone.utc
        ).timestamp(),
        "T": {"min": low, "max": high},
        "weather12H": {"desc": conditions},
    }


def place(data):
    return SimpleNamespace(
        name=data["name"],
        country=data["country"],
        admin=data.get("admin"),
        admin2=data.get("admin2"),
        raw_data=data,
    )


class ForecastTest(TestCase):
    def test_prefers_terrier_config_without_sent_place(self):
        client = Mock()
        args = weather.parse_arguments(weather.FORECAST, {"day": "tomorrow"})
        self.assertIs(
            weather.resolve_place(client, args, {"location": PARIS}), PARIS
        )
        client.search_places.assert_not_called()
        with self.assertRaisesRegex(weather.ForecastError, "Terrier"):
            weather.resolve_place(client, args, {})

    def test_ambiguity_and_explicit_country(self):
        client = Mock()
        client.search_places.return_value = [place(PARIS), place(TEXAS)]
        args = weather.parse_arguments(weather.AIR_QUALITY, {"city": "Paris"})
        with self.assertRaisesRegex(weather.ForecastError, "Texas"):
            weather.resolve_place(client, args, {})
        args = weather.parse_arguments(
            weather.AIR_QUALITY,
            {"city": "Paris", "country_code": "us", "region": "Texas"},
        )
        self.assertIs(weather.resolve_place(client, args, {}), TEXAS)

    def test_daily_results_use_local_dates_and_tomorrow_temperature(self):
        forecast = SimpleNamespace(
            position={"timezone": "Europe/Paris"},
            updated_on=NOW.timestamp(),
            daily_forecast=[
                day(1, "Pluie", 0, 10),
                day(3, "Couvert", 5, 15),
                day(2, "Soleil", 3, 12),
            ],
        )
        result = weather.forecast_result(forecast, PARIS, 2, "both", NOW)
        self.assertEqual(result["temperature_unit"], "°F")
        self.assertEqual(
            [item["date"] for item in result["days"]],
            ["2026-12-02", "2026-12-03"],
        )
        self.assertEqual([item["max"] for item in result["days"]], [54, 59])
        self.assertNotIn("48.8", json.dumps(result))

    def test_missing_and_stale_forecasts_are_explicit(self):
        forecast = SimpleNamespace(
            position={"timezone": "Europe/Paris"},
            updated_on=NOW.timestamp(),
            daily_forecast=[day(2, "Soleil", 0, 10), day(3, "Pluie", None, 9)],
        )
        result = weather.forecast_result(forecast, PARIS, 1, "both", NOW)
        self.assertEqual(result["unavailable_dates"], ["2026-12-03"])
        with self.assertRaisesRegex(ValueError, "Missing"):
            weather.forecast_result(forecast, PARIS, 1, "tomorrow", NOW)
        with self.assertRaisesRegex(ValueError, "Stale"):
            weather.forecast_result(
                forecast, PARIS, 1, "both", NOW + datetime.timedelta(hours=50)
            )

    def test_air_uses_selected_index_and_labels_modeled_data(self):
        report = {
            "timezone": "Europe/Paris",
            "current": {
                "time": NOW.timestamp(),
                "us_aqi": 82,
                "us_aqi_pm2_5": 42,
                "pm2_5": 20.1,
            },
            "current_units": {
                "us_aqi": "USAQI",
                "us_aqi_pm2_5": "USAQI",
                "pm2_5": "μg/m³",
            },
        }
        air = weather.air_result(report, PARIS, "pm25", NOW)
        self.assertEqual(air["aqi"], 42)
        self.assertEqual(air["category"], "bonne")
        self.assertEqual(air["kind"], "estimation modélisée")
        self.assertEqual(air["pm2_5_ug_m3"], 20.1)
        self.assertEqual(air["local_time"], "2026-12-02T00:55+01:00")
        self.assertEqual(
            weather.air_result(report, PARIS, "aqi", NOW)["aqi"], 82
        )
        with self.assertRaisesRegex(ValueError, "Stale"):
            weather.air_result(
                report, PARIS, "aqi", NOW + datetime.timedelta(hours=4)
            )
        report["current"]["us_aqi"] = None
        with self.assertRaises(ValueError):
            weather.air_result(report, PARIS, "aqi", NOW)

    def test_settings_query_is_fixed_local_and_read_only(self):
        output = SimpleNamespace(
            stdout=json.dumps({"location": PARIS}).encode()
        )
        with patch.object(
            weather.subprocess, "run", return_value=output
        ) as run:
            self.assertEqual(weather.load_config(), {"location": PARIS})
        command = run.call_args.args[0]
        self.assertEqual(command[0], "/usr/bin/psql")
        self.assertIn("/var/run/postgresql", command)
        self.assertIn(
            "default_transaction_read_only=on",
            run.call_args.kwargs["env"]["PGOPTIONS"],
        )


class ForecastToolTest(IsolatedAsyncioTestCase):
    async def test_invalid_args_do_not_spawn_the_worker(self):
        fake = AsyncMock()
        with patch.object(weather.asyncio, "create_subprocess_exec", fake):
            for name, args in [
                (weather.FORECAST, {"day": []}),
                (weather.FORECAST, {"day": "next_week"}),
                (
                    weather.AIR_QUALITY,
                    {"city": "Paris", "url": "https://elsewhere"},
                ),
                (
                    weather.AIR_QUALITY,
                    {"city": "Paris", "country_code": "France"},
                ),
                (weather.AIR_QUALITY, {"country_code": "FR"}),
            ]:
                self.assertFalse((await weather.call_tool(name, args))["ok"])
        fake.assert_not_awaited()

    async def test_worker_returns_filtered_result(self):
        process = SimpleNamespace(
            communicate=AsyncMock(return_value=(b'{"ok":true}', None)),
            returncode=0,
        )
        with patch.object(
            weather.asyncio, "create_subprocess_exec", return_value=process
        ):
            self.assertEqual(
                await weather.call_tool(weather.FORECAST, {}), {"ok": True}
            )
        payload = json.loads(process.communicate.call_args.args[0])
        self.assertEqual(payload["name"], weather.FORECAST)
        self.assertEqual(
            payload["arguments"],
            {
                "city": None,
                "country_code": None,
                "region": None,
                "day": "both",
            },
        )
