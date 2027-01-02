#!/usr/bin/env bash
# Installs or updates the OtherPOV server.
#
# On a Proxmox host it makes a small container and installs inside that.
# On Ubuntu 24.04 or Debian 12 it installs on the machine itself.
# Running it again updates, and keeps your matches, keys and password.
#
# Optional, before the command: CTID=120 BRIDGE=vmbr1 STORAGE=local-lvm IP=192.168.1.60/24 GATEWAY=192.168.1.1
set -euo pipefail

BASE="${OTHERPOV_BASE:-https://github.com/2kweef/OtherPOV/releases/latest/download}"
PORT=8765
DATA=/var/lib/otherpov
APP=/opt/otherpov
ENV_FILE=/etc/otherpov.env

tmp=
stopped=
tidy() {
  [ -z "$tmp" ] || rm -rf "$tmp"
  [ -n "$stopped" ] || return 0
  # It died between stopping the app and starting it again.
  if [ ! -f "$APP/app/otherpov/server.py" ] && [ -d "$APP/previous" ]; then rm -rf "$APP/app"; mv "$APP/previous" "$APP/app"; fi
  systemctl start otherpov || true
}
trap tidy EXIT

say()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
fail() { printf '\n\033[31m%s\033[0m\n' "$*" >&2; exit 1; }

on_proxmox() {
  local id tmpl store root bridge net
  command -v curl >/dev/null || fail "This needs curl. Install it with: apt install curl"
  tmp=$(mktemp)
  curl -fsSL "$BASE/install-server.sh" -o "$tmp" || fail "Couldn't download the installer. Is install-server.sh attached to the latest release?"

  id=$(pct list | awk '$NF == "otherpov" { print $1; exit }')
  if [ -n "$id" ]; then
    say "Updating container $id"
    [ "$(pct status "$id")" = "status: running" ] || pct start "$id"
  else
    id="${CTID:-$(pvesh get /cluster/nextid)}"
    ! pct status "$id" >/dev/null 2>&1 || fail "Container $id already exists. Pick another number with CTID=."
    say "Making container $id"
    pveam update >/dev/null || true
    tmpl=$(pveam available --section system | awk '$2 ~ /^ubuntu-24\.04-standard.*_amd64/ { print $2 }' | tail -n1)
    [ -n "$tmpl" ] || fail "Proxmox doesn't list an Ubuntu 24.04 template. Check the host is online."
    store=$(pvesm status --content vztmpl | awk 'NR > 1 && $3 == "active" { print $1; exit }')
    [ -n "$store" ] || fail "No storage here is set to hold container templates."
    pveam list "$store" | grep -qF "$tmpl" || pveam download "$store" "$tmpl" || true
    pveam list "$store" | grep -qF "$tmpl" || fail "Proxmox couldn't download its Ubuntu template. Check the host's internet and DNS, then run this again."
    # The one with the most room, unless told otherwise.
    root="${STORAGE:-$(pvesm status --content rootdir | awk 'NR > 1 && $3 == "active" { print $6, $1 }' | sort -rn | awk 'NR == 1 { print $2 }')}"
    [ -n "$root" ] || fail "No storage here is set to hold containers."
    bridge="${BRIDGE:-vmbr0}"
    [ -d "/sys/class/net/$bridge" ] || fail "There's no network bridge called $bridge. Name yours with BRIDGE=."
    net="name=eth0,bridge=$bridge,ip=${IP:-dhcp}"
    [ -z "${GATEWAY:-}" ] || net="$net,gw=$GATEWAY"
    # cpuunits 50 is half the usual share: when the processor is busy, a game
    # server on the same machine goes first.
    pct create "$id" "$store:vztmpl/$tmpl" --hostname otherpov --unprivileged 1 --features nesting=1 \
      --cores 2 --cpuunits 50 --memory 3072 --swap 512 --rootfs "$root:16" --net0 "$net" --onboot 1 \
      --description "OtherPOV server. Update: run the install line again, or turn on automatic updates in its Settings."
    pct start "$id"
  fi
  say "Waiting for its network"
  for _ in $(seq 60); do
    pct exec "$id" -- getent hosts github.com >/dev/null 2>&1 && break
    sleep 1
  done
  pct exec "$id" -- getent hosts github.com >/dev/null 2>&1 || fail "Container $id has no internet. Check its network in Proxmox, then run this again."
  pct push "$id" "$tmp" /root/install-server.sh
  pct exec "$id" -- env OTHERPOV_BASE="$BASE" LANG=C.UTF-8 bash /root/install-server.sh
  cat <<MORE
  From this shell:
    Pick your own password:                 pct exec $id -- /usr/local/bin/otherpov-password
    Encrypted address for your devices:     pct exec $id -- /usr/local/bin/otherpov-https
    Encrypted address for anyone you trust: pct exec $id -- /usr/local/bin/otherpov-https public

MORE
}

answers() {
  for _ in $(seq 30); do
    [ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/app/status" || true)" = 401 ] && return 0
    sleep 1
  done
  return 1
}

# Stop the app. An automatic update asks it to finish what it's doing first,
# which it does within half an hour; what it can't finish it carries on with
# afterwards. Versions before 0.6.1 don't know how to be asked.
stop_app() {
  local pid
  command -v systemctl >/dev/null || return 0
  if [ -n "${OTHERPOV_TAG:-}" ] && grep -q SIGUSR1 "$APP/app/otherpov/server.py" 2>/dev/null; then
    pid=$(systemctl show -p MainPID --value otherpov 2>/dev/null || true)
    if [ "${pid:-0}" -gt 0 ] 2>/dev/null; then
      say "Waiting for it to finish what it's doing"
      kill -USR1 "$pid" 2>/dev/null || true
      for _ in $(seq 2100); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 1
      done
    fi
  fi
  stopped=1
  systemctl stop otherpov 2>/dev/null || true
}

on_linux() {
  local python version ip
  export DEBIAN_FRONTEND=noninteractive
  command -v apt-get >/dev/null || fail "This needs Ubuntu 24.04 or Debian 12."
  say "Installing what it needs"
  apt-get update -qq
  apt-get install -y -qq python3-venv ffmpeg libgl1 libglib2.0-0 curl ca-certificates >/dev/null
  python=/usr/bin/python3
  version=$($python -c 'import sys; print(sys.version_info[0] * 100 + sys.version_info[1])')
  { [ "$version" -ge 311 ] && [ "$version" -le 312 ]; } || fail "This needs Python 3.11 or 3.12. Ubuntu 24.04 and Debian 12 have the right one."

  say "Getting OtherPOV"
  tmp=$(mktemp -d)
  curl -fsSL "$BASE/OtherPOV-Server.tar.gz" -o "$tmp/server.tar.gz" || fail "Couldn't download OtherPOV-Server.tar.gz. Is it attached to the latest release?"
  mkdir "$tmp/app"
  tar -xzf "$tmp/server.tar.gz" -C "$tmp/app" --no-same-owner
  [ -f "$tmp/app/otherpov/server.py" ] || fail "That download isn't an OtherPOV server."

  id otherpov >/dev/null 2>&1 || useradd --system --home-dir "$DATA" --shell /usr/sbin/nologin otherpov
  install -d -m 0750 -o otherpov -g otherpov "$DATA"
  install -d -m 0755 "$APP"
  [ -x "$APP/venv/bin/python" ] || $python -m venv "$APP/venv"
  # Fetched while the app is still running, and put in place once it isn't.
  "$APP/venv/bin/pip" wheel -q --disable-pip-version-check -w "$tmp/wheels" -r "$tmp/app/server/requirements.txt"

  stop_app
  "$APP/venv/bin/pip" install -q --disable-pip-version-check --no-index --find-links "$tmp/wheels" -U -r "$tmp/app/server/requirements.txt"
  [ -z "${OTHERPOV_TAG:-}" ] || echo "$OTHERPOV_TAG" > "$APP/tried"
  rm -rf "$APP/new"
  cp -r "$tmp/app" "$APP/new"
  chmod -R u=rwX,go=rX "$APP/new"
  if [ -d "$APP/app" ]; then rm -rf "$APP/previous"; mv "$APP/app" "$APP/previous"; fi
  mv "$APP/new" "$APP/app"

  if [ ! -s "$ENV_FILE" ]; then
    ( umask 077; $python - > "$ENV_FILE" <<'PY'
import secrets
letters = "abcdefghjkmnpqrstuvwxyz23456789"
print("OTHERPOV_PASSWORD=" + "-".join("".join(secrets.choice(letters) for _ in range(4)) for _ in range(5)))
PY
    )
  fi

  cat > /etc/systemd/system/otherpov.service <<UNIT
[Unit]
Description=OtherPOV server
After=network-online.target
Wants=network-online.target

[Service]
User=otherpov
Environment=OTHERPOV_HOST=0.0.0.0
EnvironmentFile=$ENV_FILE
Environment=PATH=$APP/venv/bin:/usr/bin:/bin PYTHONUNBUFFERED=1 HOME=$DATA
WorkingDirectory=$APP/app
ExecStart=$APP/venv/bin/python -m otherpov.server --folder $DATA --host \${OTHERPOV_HOST} --port $PORT
Restart=on-failure
RestartSec=10
Nice=10
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=$DATA
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
UNIT
  # Twitch changes now and then, and yt-dlp is what keeps up with it.
  cat > /etc/systemd/system/otherpov-ytdlp.service <<UNIT
[Unit]
Description=Keep yt-dlp current for OtherPOV
[Service]
Type=oneshot
ExecStart=$APP/venv/bin/pip install -q --disable-pip-version-check -U yt-dlp[default]
UNIT
  cat > /etc/systemd/system/otherpov-ytdlp.timer <<UNIT
[Unit]
Description=Keep yt-dlp current for OtherPOV
[Timer]
OnCalendar=weekly
RandomizedDelaySec=6h
Persistent=true
[Install]
WantedBy=timers.target
UNIT
  # Does nothing unless automatic updates are turned on in Settings.
  cat > /etc/systemd/system/otherpov-update.service <<UNIT
[Unit]
Description=Update OtherPOV, if that is turned on
After=network-online.target
Wants=network-online.target
[Service]
Type=oneshot
ExecStart=/usr/local/bin/otherpov-update --auto
UNIT
  cat > /etc/systemd/system/otherpov-update.timer <<UNIT
[Unit]
Description=Update OtherPOV, if that is turned on
[Timer]
OnCalendar=hourly
RandomizedDelaySec=10min
[Install]
WantedBy=timers.target
UNIT
  install -m 0755 "$tmp/app/server/otherpov-https" "$tmp/app/server/otherpov-password" "$tmp/app/server/otherpov-update" /usr/local/bin/

  say "Starting it"
  systemctl daemon-reload
  systemctl enable -q otherpov otherpov-ytdlp.timer otherpov-update.timer
  systemctl start otherpov-ytdlp.timer
  systemctl restart otherpov-update.timer
  systemctl restart otherpov
  stopped=
  if ! answers; then
    journalctl -u otherpov -n 30 --no-pager || true
    [ -d "$APP/previous" ] || fail "It didn't start. The lines above say why."
    say "It didn't start, so the version before is going back"
    rm -rf "$APP/app"; mv "$APP/previous" "$APP/app"
    systemctl restart otherpov
    answers || fail "Neither version starts. The lines above say why."
    fail "The new version didn't start, so the one before is running again. The lines above say why."
  fi
  rm -rf "$APP/previous"
  if [ -n "${OTHERPOV_TAG:-}" ]; then say "Updated to $OTHERPOV_TAG"; return; fi     # keeps the password out of the log
  ip=$(hostname -I | awk '{ print $1 }')
  say "OtherPOV server is running. In the Windows app: Settings, Use a server instead."
  printf '  Address:   %s:%s\n  Password:  %s\n\n' "$ip" "$PORT" "$(sed -n 's/^OTHERPOV_PASSWORD=//p' "$ENV_FILE")"
}

main() {
  [ "$(id -u)" = 0 ] || fail "Run this as root."
  if command -v pct >/dev/null && command -v pvesh >/dev/null; then on_proxmox; else on_linux; fi
}
main "$@"
