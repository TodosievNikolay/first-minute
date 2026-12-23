#!/bin/sh
# Hosts mount volumes that belong to root. Hand /data to the user who runs the program, then become that user.
set -e
if [ "$(id -u)" = "0" ]; then
    [ -d /data ] && chown bot:bot /data
    exec setpriv --reuid=bot --regid=bot --init-groups "$@"
fi
exec "$@"
