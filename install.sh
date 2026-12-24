#!/bin/bash
# Installs the cassette player on Raspberry Pi OS Lite (Bookworm or later). Run it on the Pi, from
# this folder:
#
#     sudo ./install.sh                     # or: sudo WIFI_COUNTRY=CA ./install.sh
#
# Running it again updates the player and keeps its settings, cassettes and MP3s.
set -euo pipefail
cd "$(dirname "$0")"
if [ "$(id -u)" != 0 ]; then
  exec sudo "$0" "$@"
fi

APP=/opt/cassette-player
DATA=/var/lib/cassette-player

echo "== Packages"
apt-get update
apt-get install -y python3-venv python3-gpiozero python3-lgpio mpg123 bluez bluez-alsa-utils iw network-manager

echo "== I2C and SPI for the reader"
raspi-config nonint do_i2c 0
raspi-config nonint do_spi 0

echo "== Wi-Fi country (the player's own Wi-Fi can't start without one)"
if [ -n "${WIFI_COUNTRY:-}" ]; then
  raspi-config nonint do_wifi_country "$WIFI_COUNTRY"
elif [ -z "$(raspi-config nonint get_wifi_country 2>/dev/null || true)" ]; then
  echo "No Wi-Fi country is set. Run again with your two-letter country code, e.g.:"
  echo "    sudo WIFI_COUNTRY=CA ./install.sh"
  exit 1
fi
rfkill unblock wifi || true
rfkill unblock bluetooth || true

echo "== The player"
install -d "$APP" "$DATA"
rm -rf "$APP/cassette_player"
cp -r cassette_player "$APP/"
if [ ! -x "$APP/venv/bin/python" ]; then
  # System packages stay visible, for gpiozero
  python3 -m venv --system-site-packages "$APP/venv"
fi
"$APP/venv/bin/pip" install --upgrade adafruit-blinka adafruit-circuitpython-pn532

echo "== Own Wi-Fi: every name points at the player, so phones open its page by themselves"
install -d /etc/NetworkManager/dnsmasq-shared.d
echo "address=/#/10.42.0.1" > /etc/NetworkManager/dnsmasq-shared.d/cassette-player.conf

echo "== Bluetooth: send sound only"
# Out of the box BlueALSA makes the Pi a speaker as well, and a speaker that can also send (an
# Echo) then takes the Pi for its speaker and plays into it instead of the other way round
install -d /etc/systemd/system/bluealsa.service.d
cat > /etc/systemd/system/bluealsa.service.d/cassette-player.conf <<'EOF'
[Service]
ExecStart=
ExecStart=/usr/bin/bluealsa -S -p a2dp-source
EOF
systemctl disable --now bluealsa-aplay 2>/dev/null || true

echo "== Service"
cat > /etc/systemd/system/cassette-player.service <<'EOF'
[Unit]
Description=RFID cassette player
After=network.target NetworkManager.service bluetooth.service bluealsa.service
Wants=bluetooth.service bluealsa.service

[Service]
WorkingDirectory=/opt/cassette-player
ExecStart=/opt/cassette-player/venv/bin/python -m cassette_player
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable bluetooth bluealsa cassette-player
systemctl restart bluealsa cassette-player

echo
echo "Done. Reboot once after the first install, so I2C and SPI come on:  sudo reboot"
echo "Then open http://$(hostname).local on a phone or computer on the same Wi-Fi."
