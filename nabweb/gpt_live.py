import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

from django.http import (
    FileResponse,
    Http404,
    HttpResponseBadRequest,
    JsonResponse,
)
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import (
    sensitive_post_parameters,
    sensitive_variables,
)
from django.views.decorators.http import require_safe

from nabcommon import update

from .views import BaseView

KEY_PATH = Path("/etc/pynab/gpt-live.key")
SERVICE = "nabgptlived.service"
SYSTEMCTL = "/usr/bin/systemctl"
SESSION_LABELS = {
    "active": gettext_lazy("Session connected. You can speak."),
    "activating": gettext_lazy("Connecting. Wait for the beep."),
    "deactivating": gettext_lazy("Stopping"),
    "inactive": gettext_lazy("Stopped"),
    "failed": gettext_lazy("Failed"),
    "unavailable": gettext_lazy("Unavailable"),
}
SESSION_ERRORS = {
    "10": gettext_lazy("OpenAI refused the API key or access to the model."),
    "11": gettext_lazy("OpenAI reported a credit, quota or rate limit."),
    "12": gettext_lazy(
        "The rabbit is asleep or busy. Wake it or let it finish."
    ),
    "13": gettext_lazy("The GPT-Live connection or rabbit audio failed."),
}


def _owner_access(request):
    # Gunicorn only listens on loopback. Nginx appends its real peer to XFF.
    meta = request.META
    forwarded_peer = meta.get("HTTP_X_FORWARDED_FOR", "").rsplit(",", 1)[-1]
    return (
        meta.get("REMOTE_ADDR") == "127.0.0.1"
        and forwarded_peer.strip() == "127.0.0.1"
        and re.fullmatch(
            r"127\.0\.0\.1(?::[0-9]{1,5})?", meta.get("HTTP_HOST", "")
        )
        is not None
    )


def _key_configured():
    try:
        info = KEY_PATH.lstat()
    except OSError:
        return False
    return (
        stat.S_ISREG(info.st_mode)
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_uid == info.st_gid == 0
        and info.st_size > 0
    )


@sensitive_variables("key")
def _store_key(key):
    directory = KEY_PATH.parent.lstat()
    if not (
        stat.S_ISDIR(directory.st_mode)
        and stat.S_IMODE(directory.st_mode) == 0o700
        and directory.st_uid == directory.st_gid == 0
    ):
        raise PermissionError("Invalid API credential directory")

    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="ascii", dir=KEY_PATH.parent, delete=False
        ) as output:
            temporary = Path(output.name)
            os.fchown(output.fileno(), 0, 0)
            os.fchmod(output.fileno(), 0o600)
            output.write(key + "\n")
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(KEY_PATH)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _session_status(owner_access, key_configured):
    try:
        result = subprocess.run(
            [
                SYSTEMCTL,
                "show",
                "--property=LoadState,ActiveState,Result,ExecMainStatus",
                SERVICE,
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        unit = {}
    else:
        unit = dict(
            line.split("=", 1)
            for line in result.stdout.splitlines()
            if "=" in line
        )
    state = unit.get("ActiveState")
    if unit.get("LoadState") != "loaded" or state not in SESSION_LABELS:
        state = "unavailable"
    error = ""
    if state == "failed" and owner_access:
        if unit.get("Result") == "timeout":
            error = _("The GPT-Live session timed out.")
        elif unit.get("Result") == "exit-code":
            error = SESSION_ERRORS.get(unit.get("ExecMainStatus"), "")
        if not error:
            error = _("The GPT-Live session ended unexpectedly.")
    return {
        "state": state,
        "label": SESSION_LABELS[state],
        "error": error,
        "can_start": owner_access
        and key_configured
        and state in {"inactive", "failed"},
        "can_stop": owner_access and state in {"activating", "active"},
    }


@require_safe
@never_cache
def status_script(request):
    script = Path(__file__).parent / "static/nabweb/js/gpt-live.js"
    try:
        return FileResponse(
            script.open("rb"), content_type="application/javascript"
        )
    except FileNotFoundError as error:
        raise Http404 from error


class GPTLiveView(BaseView):
    def template_name(self):
        return "nabweb/services/gpt-live.html"

    @method_decorator((never_cache, sensitive_post_parameters("api_key")))
    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        response["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; object-src 'none'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        )
        return response

    def _render(self, request, error=None, status=200):
        owner_access = _owner_access(request)
        key_configured = _key_configured()
        context = self.get_context()
        context.update(
            owner_access=owner_access,
            key_configured=key_configured,
            session=_session_status(owner_access, key_configured),
            session_error=error,
            requested_action=request.GET.get("requested"),
        )
        return render(request, self.template_name(), context, status=status)

    def get(self, request, *args, **kwargs):
        if request.GET.get("status") == "1":
            return JsonResponse(
                _session_status(_owner_access(request), _key_configured())
            )
        return self._render(request)

    @sensitive_variables("key")
    def post(self, request, *args, **kwargs):
        if not _owner_access(request):
            return self._render(request, _("Use the SSH tunnel."), status=403)

        action = request.POST.get("action")
        if action == "save-key":
            key = request.POST.get("api_key", "").strip()
            if not re.fullmatch(r"sk-[A-Za-z0-9_-]{16,509}", key):
                return self._render(request, _("Invalid OpenAI API key."), 400)
            try:
                _store_key(key)
            except OSError:
                return self._render(request, _("Could not save the key."), 503)
        elif action in {"start", "stop"}:
            if action == "start" and not _key_configured():
                return self._render(
                    request, _("Save an OpenAI API key first."), 409
                )
            try:
                with update.update_lock():
                    subprocess.run(
                        [SYSTEMCTL, "--no-block", action, SERVICE],
                        check=True,
                        capture_output=True,
                        timeout=5,
                    )
            except update.UpdateError:
                return self._render(
                    request,
                    _(
                        "Service changes are unavailable. Check the update status."
                    ),
                    409,
                )
            except (OSError, subprocess.SubprocessError):
                return self._render(
                    request,
                    _(
                        "Could not change the service. Check its current status."
                    ),
                    503,
                )
        else:
            return HttpResponseBadRequest(_("Invalid service or action."))

        return redirect(f"{reverse('nabweb.gpt-live')}?requested={action}")
