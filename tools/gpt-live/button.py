import json
import socket
import subprocess
import sys
import time
from pathlib import Path

NABD = ("127.0.0.1", 10543)
KEY = Path("/etc/pynab/gpt-live.key")
UNIT = "nabgptlived.service"
SUBSCRIPTION_ID = "gpt-live-button"
SUBSCRIPTION_TIMEOUT = 5
MAX_PACKET = 65536


def systemctl(*args):
    return subprocess.run(
        ["/usr/bin/systemctl", *args, UNIT],
        capture_output=True,
        check=True,
        text=True,
        timeout=5,
    ).stdout


def toggle_session():
    if not KEY.is_file():
        return
    state = systemctl("show", "--property=ActiveState", "--value").strip()
    if state in {"inactive", "failed"}:
        systemctl("--no-block", "start")
    elif state == "activating":
        # Until the interactive reservation takes over, this subscriber can stop it.
        systemctl("--no-block", "stop")


def watch(sock):
    subscription = {
        "type": "mode",
        "mode": "idle",
        "events": ["button"],
        "request_id": SUBSCRIPTION_ID,
    }
    sock.sendall(json.dumps(subscription).encode() + b"\r\n")
    subscribed = idle = False
    deadline = time.monotonic() + SUBSCRIPTION_TIMEOUT
    with sock.makefile("rb") as stream:
        while True:
            if not subscribed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Souscription au bouton Pynab expirée.")
                sock.settimeout(remaining)
            line = stream.readline(MAX_PACKET + 1)
            if not line:
                raise ConnectionError("Connexion au démon Pynab interrompue.")
            if len(line) > MAX_PACKET or not line.endswith(b"\n"):
                raise ValueError("Paquet Pynab incomplet ou trop long.")
            packet = json.loads(line)
            if not isinstance(packet, dict):
                raise ValueError("Paquet Pynab invalide.")
            if packet.get("type") == "state":
                idle = packet.get("state") == "idle"
            elif packet.get("request_id") == SUBSCRIPTION_ID:
                if packet.get("status") != "ok":
                    raise ValueError(
                        "Pynab a refusé la souscription au bouton."
                    )
                subscribed = True
                sock.settimeout(None)
            elif (
                subscribed
                and idle
                and packet.get("type") == "button_event"
                and packet.get("event") == "click"
            ):
                try:
                    toggle_session()
                except (OSError, subprocess.SubprocessError) as error:
                    print(
                        f"Commande du bouton GPT-Live : {error}",
                        file=sys.stderr,
                    )


def main():
    try:
        with socket.create_connection(
            NABD, timeout=SUBSCRIPTION_TIMEOUT
        ) as sock:
            watch(sock)
    except (OSError, ValueError) as error:
        print(f"Bouton GPT-Live : {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
