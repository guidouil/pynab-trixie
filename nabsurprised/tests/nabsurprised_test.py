import datetime
import json
import unittest
from unittest.mock import patch

import pytest
from asgiref.sync import async_to_sync

from nabd.tests.mock import MockWriter, NabdMockTestCase
from nabd.tests.utils import close_old_async_connections
from nabsurprised.models import Config
from nabsurprised.nabsurprised import NabSurprised


class TestNativeSurpriseResponse(unittest.IsolatedAsyncioTestCase):
    async def test_voice_goes_straight_to_the_requested_audio(self):
        for kind in ("autopromo", "carrot", "birthday"):
            with self.subTest(kind=kind):
                service = NabSurprised()
                service.writer = MockWriter()
                await service.process_nabd_packet(
                    {
                        "type": "asr_event",
                        "nlu": {"intent": f"nabsurprised/{kind}"},
                    }
                )
                self.assertEqual(len(service.writer.written), 1)
                packet = json.loads(service.writer.written[0])
                self.assertNotIn("signature", packet)
                self.assertEqual(
                    packet["body"],
                    [{"audio": [f"nabsurprised/{kind}/*.mp3"]}],
                )

    async def test_voice_mood_uses_the_configured_language_mode(self):
        service = NabSurprised()
        service.writer = MockWriter()
        request = {
            "type": "asr_event",
            "nlu": {"intent": "nabsurprised/surprise"},
        }
        with patch.object(Config, "load_async", return_value=Config()):
            await service.process_nabd_packet(request)
        with (
            patch.object(
                Config, "load_async", return_value=Config(bilingual=True)
            ),
            patch(
                "nabsurprised.nabsurprised.random.choice",
                side_effect=["fr_FR", "en_GB"],
            ) as choice,
        ):
            await service.process_nabd_packet(request)
            await service.process_nabd_packet(request)
        self.assertEqual(choice.call_count, 2)
        choice.assert_called_with(("fr_FR", "en_GB"))
        for message, prefix in zip(
            service.writer.written, ("", "fr_FR/", "en_GB/")
        ):
            packet = json.loads(message)
            self.assertNotIn("signature", packet)
            self.assertEqual(
                packet["body"], [{"audio": [f"{prefix}nabsurprised/*.mp3"]}]
            )

    async def test_scheduled_mood_keeps_its_seasonal_audio_and_signature(self):
        service = NabSurprised()
        service.writer = MockWriter()
        with (
            patch("nabsurprised.nabsurprised.datetime.date") as date,
            patch(
                "nabsurprised.nabsurprised.random.choice", return_value="en_GB"
            ),
        ):
            date.today.return_value.strftime.return_value = "12-25"
            await service.perform(
                datetime.datetime(2018, 12, 25), None, (30, True)
            )
        packet = json.loads(service.writer.written[0])
        self.assertEqual(
            packet["signature"],
            {"audio": ["nabsurprised/respirations/*.mp3"]},
        )
        self.assertEqual(
            packet["body"],
            [
                {
                    "audio": [
                        "fr_FR/nabsurprised/12-25/*.mp3;en_GB/nabsurprised/*.mp3"
                    ]
                }
            ],
        )

    async def test_rfid_response_keeps_its_signature(self):
        service = NabSurprised()
        service.writer = MockWriter()
        await service.process_nabd_packet(
            {
                "type": "rfid_event",
                "event": "detected",
                "app": "nabsurprised",
                "data": "\x00\x01",
            }
        )
        packet = json.loads(service.writer.written[0])
        self.assertEqual(
            packet["signature"],
            {"audio": ["nabsurprised/respirations/*.mp3"]},
        )


@pytest.mark.django_db
class TestNabSurprised(unittest.TestCase):
    def tearDown(self):
        close_old_async_connections()

    def test_perform(self):
        service = NabSurprised()
        writer = MockWriter()
        service.writer = writer
        expiration = datetime.datetime(2018, 11, 1, 0, 0, 0)
        _, _, config = async_to_sync(service.get_config)()
        async_to_sync(service.perform)(expiration, None, config)
        self.assertEqual(len(writer.written), 1)
        packet = writer.written[0]
        packet_json = json.loads(packet.decode("utf8"))
        self.assertEqual(packet_json["type"], "message")
        self.assertTrue("signature" in packet_json)
        self.assertTrue("body" in packet_json)


@pytest.mark.django_db
class TestRfid(unittest.TestCase):
    def tearDown(self):
        close_old_async_connections()

    def test_detect_language(self):
        service = NabSurprised()
        writer = MockWriter()
        service.writer = writer
        nabd_packet = {
            "type": "rfid_event",
            "uid": "d0:02:1a:01:02:03:04:05",
            "event": "detected",
            "support": "formatted",
            "picture": 21,
            "app": "nabsurprised",
            "data": "\x07\x00",
        }
        async_to_sync(service.process_nabd_packet)(nabd_packet)
        self.assertEqual(len(writer.written), 1)
        packet = writer.written[0]
        packet_json = json.loads(packet.decode("utf8"))
        self.assertEqual(packet_json["type"], "message")
        self.assertTrue("signature" in packet_json)
        self.assertTrue("body" in packet_json)
        self.assertEqual(len(packet_json["body"]), 1)
        self.assertTrue("audio" in packet_json["body"][0])
        self.assertEqual(len(packet_json["body"][0]["audio"]), 1)
        self.assertEqual(
            packet_json["body"][0]["audio"][0], "ja_JP/nabsurprised/*.mp3"
        )

    def test_detect_surprise(self):
        service = NabSurprised()
        writer = MockWriter()
        service.writer = writer
        nabd_packet = {
            "type": "rfid_event",
            "uid": "d0:02:1a:01:02:03:04:05",
            "event": "detected",
            "support": "formatted",
            "picture": 21,
            "app": "nabsurprised",
            "data": "\x00\x01",
        }
        async_to_sync(service.process_nabd_packet)(nabd_packet)
        self.assertEqual(len(writer.written), 1)
        packet = writer.written[0]
        packet_json = json.loads(packet.decode("utf8"))
        self.assertEqual(packet_json["type"], "message")
        self.assertTrue("signature" in packet_json)
        self.assertTrue("body" in packet_json)
        self.assertEqual(len(packet_json["body"]), 1)
        self.assertTrue("audio" in packet_json["body"][0])
        self.assertEqual(len(packet_json["body"][0]["audio"]), 1)
        self.assertEqual(
            packet_json["body"][0]["audio"][0], "nabsurprised/carrot/*.mp3"
        )


@pytest.mark.django_db
class TestNabSurprisedRun(NabdMockTestCase):
    def tearDown(self):
        NabdMockTestCase.tearDown(self)
        close_old_async_connections()

    def test_connect(self):
        self.do_test_connect(NabSurprised)
