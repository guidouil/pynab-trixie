import datetime
from unittest.mock import patch

from django.http import JsonResponse
from django.test import Client, TestCase

from nabsurprised.models import Config


class TestView(TestCase):
    def setUp(self):
        Config.load()

    def test_get_settings(self):
        c = Client()
        response = c.get("/nabsurprised/settings")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.templates[0].name, "nabsurprised/settings.html"
        )
        self.assertTrue("config" in response.context)
        config = Config.load()
        self.assertEqual(response.context["config"], config)
        self.assertEqual(config.surprise_frequency, 30)
        self.assertEqual(config.next_surprise, None)
        self.assertFalse(config.bilingual)
        self.assertContains(response, 'name="bilingual"')

    def test_set_frequency(self):
        c = Client()
        response = c.post("/nabsurprised/settings", {"surprise_frequency": 10})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.templates[0].name, "nabsurprised/settings.html"
        )
        self.assertTrue("config" in response.context)
        config = Config.load()
        self.assertEqual(response.context["config"], config)
        self.assertEqual(config.surprise_frequency, 10)
        self.assertEqual(config.next_surprise, None)

    def test_change_bilingual_setting(self):
        url = "/nabsurprised/settings"
        for value in ("true", None, "false", "invalid"):
            with self.subTest(value=value):
                settings = {"surprise_frequency": 125}
                if value is not None:
                    settings["bilingual"] = value
                response = self.client.post(url, settings)
                self.assertEqual(
                    response.status_code, 400 if value == "invalid" else 200
                )
                self.assertEqual(
                    Config.load().bilingual, value in ("true", None)
                )

    @patch("nabsurprised.views.NabSurprised.signal_daemon")
    def test_changing_only_language_keeps_the_schedule(self, signal_daemon):
        response = self.client.post(
            "/nabsurprised/settings",
            {"surprise_frequency": 30, "bilingual": "true"},
        )
        self.assertEqual(response.status_code, 200)
        signal_daemon.assert_not_called()

    def test_surprise_now(self):
        c = Client()
        response = c.put("/nabsurprised/settings")
        self.assertEqual(response.status_code, 200)
        response_json = response.json()
        self.assertTrue("status" in response_json)
        self.assertEqual(response_json["status"], "ok")
        config = Config.load()
        now = datetime.datetime.now(datetime.timezone.utc)
        self.assertTrue(config.next_surprise < now)
        self.assertTrue(
            config.next_surprise > now - datetime.timedelta(seconds=15)
        )

    def test_get_rfid_data(self):
        c = Client()
        response = c.get("/nabsurprised/rfid-data")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.templates[0].name, "nabsurprised/rfid-data.html"
        )
        self.assertEqual(response.context["lang"], "default")
        self.assertEqual(response.context["type"], "surprise")

    def test_get_rfid_data_param(self):
        c = Client()
        response = c.get("/nabsurprised/rfid-data?data=%03%02")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.templates[0].name, "nabsurprised/rfid-data.html"
        )
        self.assertEqual(response.context["lang"], "en_US")
        self.assertEqual(response.context["type"], "birthday")

    def test_get_rfid_data_invalid(self):
        c = Client()
        response = c.get("/nabsurprised/rfid-data?data=%00")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.templates[0].name, "nabsurprised/rfid-data.html"
        )
        self.assertEqual(response.context["lang"], "default")
        self.assertEqual(response.context["type"], "surprise")

    def test_get_rfid_data_also_invalid(self):
        c = Client()
        response = c.get("/nabsurprised/rfid-data?data=%ff%ff")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.templates[0].name, "nabsurprised/rfid-data.html"
        )
        self.assertEqual(response.context["lang"], "default")
        self.assertEqual(response.context["type"], "surprise")

    def test_post_rfid_data(self):
        c = Client()
        response = c.post("/nabsurprised/rfid-data")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(isinstance(response, JsonResponse))
        self.assertEqual(response.content, b'{"data": "\\u0000\\u0000"}')

    def test_post_rfid_data_param(self):
        c = Client()
        response = c.post(
            "/nabsurprised/rfid-data", {"type": "02-14", "lang": "ja_JP"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(isinstance(response, JsonResponse))
        self.assertEqual(response.content, b'{"data": "\\u0007\\u0004"}')
