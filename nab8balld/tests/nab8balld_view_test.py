from django.test import Client, TestCase

from nab8balld.models import Config


class TestView(TestCase):
    def setUp(self):
        Config.load()

    def test_get_settings(self):
        c = Client()
        response = c.get("/nab8balld/settings")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.templates[0].name, "nab8balld/settings.html")
        self.assertTrue("config" in response.context)
        config = Config.load()
        self.assertEqual(response.context["config"], config)
        self.assertEqual(config.enabled, True)
        self.assertFalse(config.bilingual)

    def test_toggle(self):
        c = Client()
        response = c.post("/nab8balld/settings", {"enabled": "false"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.templates[0].name, "nab8balld/settings.html")
        self.assertTrue("config" in response.context)
        config = Config.load()
        self.assertEqual(response.context["config"], config)
        self.assertEqual(config.enabled, False)
        response = c.post("/nab8balld/settings", {"enabled": "true"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.templates[0].name, "nab8balld/settings.html")
        self.assertTrue("config" in response.context)
        config = Config.load()
        self.assertEqual(response.context["config"], config)
        self.assertEqual(config.enabled, True)

    def test_bilingual_settings(self):
        url = "/nab8balld/settings"
        response = self.client.post(
            url, {"enabled": "true", "bilingual": "true"}
        )
        self.assertContains(response, '<option value="true" selected>')
        self.assertTrue(Config.load().bilingual)

        response = self.client.post(url, {"enabled": "false"})
        self.assertContains(response, '<option value="true" selected>')
        self.assertTrue(Config.load().bilingual)

        response = self.client.post(
            url, {"enabled": "true", "bilingual": "invalid"}
        )
        self.assertEqual(response.status_code, 400)
        self.assertTrue(Config.load().bilingual)
        self.assertFalse(Config.load().enabled)

        response = self.client.post(
            url, {"enabled": "false", "bilingual": "false"}
        )
        self.assertContains(response, '<option value="false" selected>')
        self.assertFalse(Config.load().bilingual)
