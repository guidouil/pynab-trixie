import json
import os
import stat
from contextlib import nullcontext
from pathlib import Path
from subprocess import CalledProcessError, CompletedProcess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.test import Client, SimpleTestCase

from nabweb import gpt_live


class TestGPTLive(SimpleTestCase):
    url = "/services/gpt-live/"
    owner = {
        "HTTP_HOST": "127.0.0.1:8123",
        "HTTP_X_FORWARDED_FOR": "127.0.0.1",
    }
    key = "sk-proj-" + "a" * 32
    profile = {
        "first_name": "Émile",
        "last_name": "du Terrier",
        "system_prompt": "<script>private prompt</script>",
        "live_model": "gpt-live-1",
        "backend_model": "gpt-6-sol",
    }

    def setUp(self):
        patcher = patch(
            "nabd.i18n.Config.load",
            return_value=SimpleNamespace(locale="en_US"),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch("nabweb.gpt_live._key_configured", return_value=False)
        self.key_configured = patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch(
            "nabweb.gpt_live.subprocess.run",
            return_value=CompletedProcess(
                [], 0, stdout="LoadState=loaded\nActiveState=inactive\n"
            ),
        )
        self.systemctl = patcher.start()
        self.addCleanup(patcher.stop)

    def test_owner_page_excludes_external_scripts_and_existing_key(self):
        self.key_configured.return_value = True
        response = self.client.get(self.url, **self.owner)
        self.assertContains(response, 'type="password"')
        self.assertContains(response, 'value="start"')
        self.assertNotContains(response, "cdn.jsdelivr.net")
        self.assertNotContains(response, "upgradeBadge.text")
        self.assertNotContains(response, self.key)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn(
            "form-action 'self'", response["Content-Security-Policy"]
        )
        self.assertIn(
            "script-src 'self';", response["Content-Security-Policy"]
        )

    @patch("nabweb.gpt_live._read_profile")
    def test_only_tunnel_owner_can_view_profile(self, read_profile):
        read_profile.return_value = self.profile
        response = self.client.get(self.url, **self.owner)
        self.assertContains(response, 'id="gpt-live-profile"')
        self.assertContains(response, 'name="system_prompt"')
        self.assertContains(response, "Émile")
        self.assertContains(
            response, "&lt;script&gt;private prompt&lt;/script&gt;"
        )
        self.assertNotContains(response, self.profile["system_prompt"])
        self.assertContains(response, 'value="gpt-live-1" selected')
        self.assertContains(response, 'value="gpt-6-sol" selected')

        for path, headers in (
            (self.url, {}),
            (
                self.url,
                {
                    **self.owner,
                    "HTTP_X_FORWARDED_FOR": "127.0.0.1, 192.168.1.9",
                },
            ),
            (self.url + "?status=1", self.owner),
        ):
            response = self.client.get(path, **headers)
            self.assertNotContains(response, 'id="gpt-live-profile"')
            self.assertNotContains(response, "private prompt")
            self.assertNotContains(response, "Émile")
        read_profile.assert_called_once()

    @patch("nabweb.gpt_live._write_private_file")
    def test_save_profile_requires_csrf_and_applies_next_session(
        self, write_profile
    ):
        client = Client(enforce_csrf_checks=True)
        payload = {
            **self.profile,
            "action": "save-profile",
            "first_name": "  Émile  ",
            "last_name": " \t ",
            "system_prompt": "  Réponds brièvement.\n",
        }
        self.assertEqual(
            client.post(self.url, payload, **self.owner).status_code, 403
        )
        write_profile.assert_not_called()
        client.get(self.url, **self.owner)
        csrf = client.cookies["csrftoken"].value
        response = client.post(
            self.url,
            payload,
            HTTP_X_CSRFTOKEN=csrf,
            **{**self.owner, "HTTP_X_FORWARDED_FOR": "127.0.0.1, 192.168.1.9"},
        )
        self.assertEqual(response.status_code, 403)
        write_profile.assert_not_called()

        self.systemctl.reset_mock()
        response = client.post(
            self.url, payload, HTTP_X_CSRFTOKEN=csrf, **self.owner
        )
        self.assertRedirects(
            response,
            self.url + "?requested=save-profile",
            fetch_redirect_response=False,
        )
        self.systemctl.assert_not_called()
        write_profile.assert_called_once()
        path, serialized = write_profile.call_args.args
        self.assertEqual(path, gpt_live.PROFILE_PATH)
        self.assertEqual(
            json.loads(serialized),
            {
                **self.profile,
                "first_name": "Émile",
                "last_name": "",
                "system_prompt": "Réponds brièvement.",
            },
        )

    @patch("nabweb.gpt_live._write_private_file")
    def test_profile_limits_and_model_allowlists(self, write_profile):
        for field, value in (
            ("first_name", "é" * 81),
            ("last_name", "é" * 81),
            ("system_prompt", "é" * 4001),
            ("live_model", "gpt-6-sol"),
            ("backend_model", "gpt-live-1"),
        ):
            with self.subTest(field=field):
                response = self.client.post(
                    self.url,
                    {**self.profile, "action": "save-profile", field: value},
                    **self.owner,
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn(field, response.context["profile_form"].errors)
        write_profile.assert_not_called()

    def test_profile_defaults(self):
        response = self.client.get(self.url, **self.owner)
        self.assertContains(response, 'value="gpt-live-1.1" selected')
        self.assertContains(response, 'value="gpt-6-luna" selected')
        self.assertContains(
            response, "Leave blank to use the default personality."
        )

    def test_uninstalled_service_shows_install_command(self):
        self.systemctl.return_value = CompletedProcess(
            [], 0, stdout="LoadState=not-found\nActiveState=inactive\n"
        )
        response = self.client.get(self.url, **self.owner)
        self.assertContains(
            response, "sudo bash /opt/pynab/tools/gpt-live/install.sh"
        )
        self.assertNotContains(response, 'type="password"')
        self.assertNotContains(response, 'id="gpt-live-profile"')

    def test_session_page_bootstraps_status_and_has_manual_refresh(self):
        response = self.client.get(self.url + "?requested=start", **self.owner)
        self.assertContains(response, "Session start requested.")
        self.assertContains(response, 'data-initial-state="inactive"')
        self.assertContains(
            response, 'data-status-url="/services/gpt-live/?status=1"'
        )
        self.assertContains(response, 'src="/services/gpt-live/status.js"')
        self.assertContains(response, "Refresh status")

    def test_status_script_is_served_locally_from_overlay(self):
        url = "/services/gpt-live/status.js"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/javascript")
        self.assertIn(
            b"gpt-live-session", b"".join(response.streaming_content)
        )
        self.assertEqual(self.client.post(url).status_code, 405)

    def test_status_tracks_startup_listening_and_stop(self):
        self.key_configured.return_value = True
        for state, label, can_start, can_stop in (
            ("activating", "Connecting. Wait for the beep.", False, True),
            ("active", "Session connected. You can speak.", False, True),
            ("deactivating", "Stopping", False, False),
            ("inactive", "Stopped", True, False),
        ):
            with self.subTest(state=state):
                self.systemctl.return_value = CompletedProcess(
                    [], 0, stdout=f"LoadState=loaded\nActiveState={state}\n"
                )
                response = self.client.get(
                    self.url + "?status=1", **self.owner
                )
                self.assertEqual(response.status_code, 200)
                self.assertIn("no-store", response["Cache-Control"])
                self.assertEqual(
                    response.json(),
                    {
                        "state": state,
                        "label": label,
                        "error": "",
                        "can_start": can_start,
                        "can_stop": can_stop,
                    },
                )

    def test_latest_failure_is_allowlisted_and_hidden_without_tunnel(self):
        for result, code, message in (
            (
                "exit-code",
                "10",
                "OpenAI refused the API key or access to the model.",
            ),
            (
                "exit-code",
                "11",
                "OpenAI reported a credit, quota or rate limit.",
            ),
            (
                "exit-code",
                "12",
                "The rabbit is asleep or busy. Wake it or let it finish.",
            ),
            (
                "exit-code",
                "13",
                "The GPT-Live connection or rabbit audio failed.",
            ),
            ("timeout", "10", "The GPT-Live session timed out."),
            (
                "exit-code",
                self.key,
                "The GPT-Live session ended unexpectedly.",
            ),
        ):
            with self.subTest(result=result, code=code):
                self.systemctl.return_value = CompletedProcess(
                    [],
                    0,
                    stdout=f"LoadState=loaded\nActiveState=failed\nResult={result}\nExecMainStatus={code}\n",
                    stderr=self.key,
                )
                url = self.url + "?status=1"
                response = self.client.get(url, **self.owner)
                self.assertEqual(response.json()["error"], message)
                self.assertNotContains(response, self.key)
                remote = self.client.get(url)
                self.assertEqual(remote.json()["error"], "")

    @patch("nabweb.gpt_live._store_key")
    def test_remote_and_spoofed_requests_cannot_change_anything(
        self, store_key
    ):
        for headers in (
            {**self.owner, "HTTP_X_FORWARDED_FOR": "127.0.0.1, 192.168.1.9"},
            {**self.owner, "HTTP_X_FORWARDED_FOR": ""},
            {**self.owner, "REMOTE_ADDR": "192.168.1.9"},
            {**self.owner, "HTTP_HOST": "nabaztag.local"},
        ):
            with self.subTest(headers=headers):
                response = self.client.get(self.url, **headers)
                self.assertNotContains(response, 'name="api_key"')
                for action in ("save-key", "start", "stop"):
                    response = self.client.post(
                        self.url,
                        {"action": action, "api_key": self.key},
                        **headers,
                    )
                    self.assertContains(
                        response, "Use the SSH tunnel.", status_code=403
                    )
                    self.assertNotContains(response, self.key, status_code=403)

        store_key.assert_not_called()
        self.assertTrue(
            all(
                call.args[0][1] == "show"
                for call in self.systemctl.call_args_list
            )
        )

    @patch("nabweb.gpt_live._store_key")
    def test_save_uses_csrf_and_never_uses_the_key_to_start_a_session(
        self, store_key
    ):
        client = Client(enforce_csrf_checks=True)
        payload = {"action": "save-key", "api_key": self.key}
        self.assertEqual(
            client.post(self.url, payload, **self.owner).status_code, 403
        )
        store_key.assert_not_called()
        client.get(self.url, **self.owner)
        self.systemctl.reset_mock()
        response = client.post(
            self.url,
            payload,
            HTTP_X_CSRFTOKEN=client.cookies["csrftoken"].value,
            **self.owner,
        )
        store_key.assert_called_once_with(self.key)
        self.systemctl.assert_not_called()
        self.assertRedirects(
            response,
            self.url + "?requested=save-key",
            fetch_redirect_response=False,
        )

    @patch("nabweb.gpt_live._store_key")
    def test_invalid_key_is_discarded(self, store_key):
        value = self.key + "\ninvalid"
        response = self.client.post(
            self.url, {"action": "save-key", "api_key": value}, **self.owner
        )
        self.assertContains(
            response, "Invalid OpenAI API key.", status_code=400
        )
        self.assertNotContains(response, self.key, status_code=400)
        store_key.assert_not_called()

    @patch("nabweb.gpt_live.update.update_lock", return_value=nullcontext())
    def test_session_commands_only_schedule_fixed_actions(self, lock):
        response = self.client.post(
            self.url, {"action": "start"}, **self.owner
        )
        self.assertContains(
            response, "Save an OpenAI API key first.", status_code=409
        )
        lock.assert_not_called()
        self.key_configured.return_value = True
        for action in ("start", "stop"):
            with self.subTest(action=action):
                response = self.client.post(
                    self.url,
                    {"action": action, "unit": "ssh.service"},
                    **self.owner,
                )
                self.assertRedirects(
                    response,
                    self.url + f"?requested={action}",
                    fetch_redirect_response=False,
                )
                self.systemctl.assert_called_with(
                    [
                        "/usr/bin/systemctl",
                        "--no-block",
                        action,
                        "nabgptlived.service",
                    ],
                    check=True,
                    capture_output=True,
                    timeout=5,
                )

        response = self.client.post(
            self.url, {"action": "enable"}, **self.owner
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(lock.call_count, 2)

    @patch("nabweb.gpt_live.update.update_lock", return_value=nullcontext())
    def test_command_error_does_not_expose_subprocess_output(self, _lock):
        self.systemctl.side_effect = CalledProcessError(
            1, "systemctl", stderr=self.key
        )
        response = self.client.post(self.url, {"action": "stop"}, **self.owner)
        self.assertContains(response, 'role="alert"', status_code=503)
        self.assertNotContains(response, self.key, status_code=503)


class TestCredentialFile(SimpleTestCase):
    def test_utf8_profile_and_invalid_file_fallback(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "gpt-live-profile.json"
            payload = {**TestGPTLive.profile, "system_prompt": ""}
            with patch.object(gpt_live, "PROFILE_PATH", path):
                self.assertIsNone(gpt_live._read_profile())
                with (
                    patch.object(
                        Path,
                        "lstat",
                        return_value=SimpleNamespace(
                            st_mode=stat.S_IFDIR | 0o700, st_uid=0, st_gid=0
                        ),
                    ),
                    patch.object(os, "fchown"),
                ):
                    gpt_live._write_private_file(
                        path, json.dumps(payload, ensure_ascii=False)
                    )
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                with patch.object(
                    gpt_live, "_private_file_configured", return_value=True
                ):
                    self.assertEqual(gpt_live._read_profile(), payload)
                    path.write_text("{broken", encoding="utf-8")
                    self.assertIsNone(gpt_live._read_profile())

    def test_replaces_key_atomically_with_private_permissions(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "gpt-live.key"
            path.write_text("old\n")
            with (
                patch.object(gpt_live, "KEY_PATH", path),
                patch.object(
                    Path,
                    "lstat",
                    return_value=SimpleNamespace(
                        st_mode=stat.S_IFDIR | 0o700, st_uid=0, st_gid=0
                    ),
                ),
                patch.object(os, "fchown") as owner,
            ):
                gpt_live._store_key("replacement")
                self.assertEqual(owner.call_args.args[1:], (0, 0))
                with patch.object(Path, "replace", side_effect=OSError):
                    with self.assertRaises(OSError):
                        gpt_live._store_key("failed-update")
            self.assertEqual(path.read_text(), "replacement\n")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(list(path.parent.iterdir()), [path])
