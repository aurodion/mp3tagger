#!/bin/sh
set -e

PUID="${PUID:-0}"
PGID="${PGID:-0}"
UMASK_VAL="${UMASK:-022}"

umask "$UMASK_VAL" 2>/dev/null || umask 022

mkdir -p "${CONFIG_DIR:-/config}"

if [ "$PUID" != "0" ]; then
    if [ "$PGID" = "0" ]; then
        PGID="$PUID"
    fi

    # Resolve/create group
    EXISTING_GROUP="$(getent group "$PGID" | cut -d: -f1 || true)"
    if [ -z "$EXISTING_GROUP" ]; then
        groupadd -o -g "$PGID" appgroup >/dev/null 2>&1 || true
        EXISTING_GROUP="appgroup"
    fi

    # Resolve/create user
    EXISTING_USER="$(getent passwd "$PUID" | cut -d: -f1 || true)"
    if [ -z "$EXISTING_USER" ]; then
        useradd -o -m -u "$PUID" -g "$PGID" -d /home/appuser -s /usr/sbin/nologin appuser >/dev/null 2>&1 || true
        EXISTING_USER="appuser"
    fi

    # Own only config dir (music library permissions are managed on host/NAS)
    chown -R "$PUID:$PGID" "${CONFIG_DIR:-/config}" >/dev/null 2>&1 || true

    export HOME="$(getent passwd "$PUID" | cut -d: -f6 || echo /home/appuser)"
    exec gosu "$PUID:$PGID" "$@"
fi

exec "$@"
