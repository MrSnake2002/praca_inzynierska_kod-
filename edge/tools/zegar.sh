#!/bin/bash
# test T6, na RPi: bash tools/zegar.sh > t6_zegar_rpi.txt
# laptop: w32tm /query /status /verbose > t6_zegar_laptop.txt
#         w32tm /stripchart /computer:<IP RPi> /samples:10 /dataonly >> t6_zegar_laptop.txt
# bez NTP na RPi: /computer:pool.ntp.org i porównać z chronyc
echo "=== $(date --iso-8601=seconds) ($(hostname))"
echo "--- timedatectl"
timedatectl
echo "--- timedatectl timesync-status (systemd-timesyncd)"
timedatectl timesync-status 2>/dev/null || echo "(brak systemd-timesyncd)"
if command -v chronyc >/dev/null; then
  echo "--- chronyc tracking"
  chronyc tracking
  echo "--- chronyc sources"
  chronyc sources -v
fi
