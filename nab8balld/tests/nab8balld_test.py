import json
import unittest
from unittest.mock import call, patch

import pytest
from asgiref.sync import async_to_sync

from nab8balld.models import Config
from nab8balld.nab8balld import Nab8Balld
from nabd.tests.mock import MockWriter, NabdMockTestCase
from nabd.tests.utils import close_old_async_connections


@pytest.mark.django_db
class TestNab8balld(unittest.TestCase):
    def tearDown(self):
        close_old_async_connections()

    def test_perform(self):
        service = Nab8Balld()
        writer = MockWriter()
        service.writer = writer
        async_to_sync(service.perform)(None)
        self.assertEqual(len(writer.written), 1)
        packet = writer.written[0]
        packet_json = json.loads(packet.decode("utf8"))
        self.assertEqual(packet_json["type"], "message")
        self.assertFalse("signature" in packet_json)
        self.assertEqual(
            packet_json["body"], [{"audio": ["nab8balld/answers/*.mp3"]}]
        )

    def test_bilingual_answers_keep_explicit_tag_language(self):
        config = Config.load()
        config.bilingual = True
        config.save()
        service = Nab8Balld()
        service.writer = MockWriter()
        voice = {"type": "asr_event", "nlu": {"intent": "nab8balld/8ball"}}
        tag = {"type": "rfid_event", "event": "detected", "app": "nab8balld"}

        with patch(
            "nab8balld.nab8balld.random.choice", side_effect=["fr_FR", "en_GB"]
        ) as choose:
            process = async_to_sync(service.process_nabd_packet)
            process(voice)
            process(tag)
            process({**tag, "data": "\x03"})

        self.assertEqual(choose.call_args_list, [call(("fr_FR", "en_GB"))] * 2)
        self.assertEqual(
            [
                json.loads(packet)["body"][0]["audio"][0]
                for packet in service.writer.written
            ],
            [
                "fr_FR/nab8balld/answers/*.mp3",
                "en_GB/nab8balld/answers/*.mp3",
                "en_US/nab8balld/answers/*.mp3",
            ],
        )


@pytest.mark.django_db
class TestNab8balldRun(NabdMockTestCase):
    def tearDown(self):
        NabdMockTestCase.tearDown(self)
        close_old_async_connections()

    def test_connect(self):
        self.do_test_connect(Nab8Balld)
