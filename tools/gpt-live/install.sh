#!/bin/bash
set -euo pipefail

if (( EUID != 0 )); then
  echo "Sur le Pi, lance ce script avec sudo." >&2
  exit 1
fi

source_dir=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
runtime_dir=/usr/local/lib/pynab-gpt-live
session_unit=nabgptlived.service
button_unit=nabgptlive-button.service
credential_dir=/etc/pynab
python_files=(gpt_live.py button.py pynab_tools.py easter_eggs.py local_forecast.py headlines.py live_radio.py)
for file in "${python_files[@]}" "$session_unit" "$button_unit"; do
  if [[ ! -r $source_dir/$file ]]; then
    echo "Fichier GPT-Live introuvable : $source_dir/$file" >&2
    exit 1
  fi
done

checkout=/opt/pynab
if [[ ! -r $checkout/nabd/sounds/asr/listen.mp3 ]]; then
  echo "Installe d’abord Pynab Trixie sous $checkout." >&2
  exit 1
fi
owner_uid=$(stat -c '%u' "$checkout")
if [[ $owner_uid == 0 ]] || ! getent passwd "$owner_uid" >/dev/null; then
  echo "$checkout doit appartenir à un utilisateur non-root." >&2
  exit 1
fi
getent group audio >/dev/null
case $(systemctl show --property=ActiveState --value "$session_unit") in
  active|activating|deactivating)
    echo "Arrête la conversation GPT-Live avant la mise à jour." >&2
    exit 1
    ;;
esac
if [[ ! -e $credential_dir && ! -L $credential_dir ]]; then
  install -d -o root -g root -m 0700 "$credential_dir"
fi
if [[ -L $credential_dir || ! -d $credential_dir || $(stat -c '%u:%g:%a' "$credential_dir") != 0:0:700 ]]; then
  echo "$credential_dir doit être un répertoire root:root de mode 0700." >&2
  exit 1
fi

missing_packages=()
for package in python3-websockets alsa-utils ca-certificates mpg123 curl; do
  if [[ $(dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null) != installed ]]; then
    missing_packages+=("$package")
  fi
done
if (( ${#missing_packages[@]} )); then
  apt-get install --no-install-recommends -y "${missing_packages[@]}"
fi

sources=("${python_files[@]/#/$source_dir/}")
/usr/bin/python3 -I - "${sources[@]}" <<'PY'
import sys
from pathlib import Path
from websockets.asyncio.client import connect

for filename in sys.argv[1:]:
    path = Path(filename)
    compile(path.read_bytes(), str(path), "exec")
PY

unit_tmp=$(mktemp -d)
trap 'unlink "$unit_tmp/$session_unit"; rmdir "$unit_tmp"' EXIT
sed -e "s/^User=pi$/User=$owner_uid/" "$source_dir/$session_unit" > "$unit_tmp/$session_unit"
systemd-analyze verify --recursive-errors=no "$unit_tmp/$session_unit" "$source_dir/$button_unit"
install -d -o root -g root -m 0755 "$runtime_dir"
install -o root -g root -m 0644 "${sources[@]}" "$runtime_dir/"
install -o root -g root -m 0644 "$unit_tmp/$session_unit" "$source_dir/$button_unit" /etc/systemd/system/
systemctl daemon-reload
systemctl enable "$button_unit"
systemctl restart "$button_unit"
echo "GPT-Live installé. Configure la clé dans le Terrier pour activer le bouton."
