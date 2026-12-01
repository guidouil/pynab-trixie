import importlib.util
import json
import socket
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "gpt_live_button", Path(__file__).with_name("button.py")
)
button = importlib.util.module_from_spec(spec)
spec.loader.exec_module(button)


class ButtonWatcherTest(TestCase):
    def test_only_subscribed_idle_short_click_controls_session(self):
        click = {"type": "button_event", "event": "click"}
        packets = (
            {"type": "state", "state": "idle"},
            click,
            {
                "type": "response",
                "request_id": button.SUBSCRIPTION_ID,
                "status": "ok",
            },
            {"type": "state", "state": "asleep"},
            click,
            {"type": "state", "state": "playing"},
            click,
            {"type": "state", "state": "interactive"},
            click,
            {"type": "state", "state": "idle"},
            {"type": "button_event", "event": "hold"},
            {"type": "button_event", "event": "double_click"},
            click,
        )
        watcher, nabd = socket.socketpair()
        with watcher, nabd, patch.object(button, "toggle_session") as toggle:
            nabd.sendall(
                b"".join(json.dumps(p).encode() + b"\n" for p in packets)
            )
            nabd.shutdown(socket.SHUT_WR)
            with self.assertRaises(ConnectionError):
                button.watch(watcher)
            toggle.assert_called_once()
            self.assertEqual(
                json.loads(nabd.recv(1024)),
                {
                    "type": "mode",
                    "mode": "idle",
                    "events": ["button"],
                    "request_id": button.SUBSCRIPTION_ID,
                },
            )

    def test_unconfigured_key_does_not_contact_systemd(self):
        with (
            patch.object(button, "KEY") as key,
            patch.object(button, "systemctl") as systemctl,
        ):
            key.is_file.return_value = False
            button.toggle_session()
            systemctl.assert_not_called()

    def test_systemd_state_controls_what_a_click_does(self):
        for state, command in (
            ("inactive", "start"),
            ("failed", "start"),
            ("activating", "stop"),
            ("active", None),
            ("deactivating", None),
        ):
            with (
                self.subTest(state=state),
                patch.object(button, "KEY") as key,
                patch.object(
                    button, "systemctl", return_value=state
                ) as systemctl,
            ):
                key.is_file.return_value = True
                button.toggle_session()
                systemctl.assert_any_call(
                    "show", "--property=ActiveState", "--value"
                )
                if command:
                    systemctl.assert_called_with("--no-block", command)
                else:
                    self.assertEqual(systemctl.call_count, 1)
