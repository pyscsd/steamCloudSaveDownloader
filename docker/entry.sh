#!/bin/sh

PUID=${PUID:=1000}
PGID=${PGID:=1000}
CRON_VAR="${CRON_VAR:=39 */2 * * *}"
AUTO_UPDATE_CRON="${AUTO_UPDATE_CRON:-27 */4 * * *}"

new_user () {
    if id user > /dev/null 2>&1; then
        echo "[entry.sh] User exist, skip creation"
        return
    fi

    addgroup -g "${PGID}" user
    adduser -h /user -g "" -s /bin/sh -G user -D -u "${PUID}" user
    echo "[entry.sh] Add user(${PUID}) and group(${PGID})"
}

set_permission () {
    echo "[entry.sh] Setting permission"
    chown user:user /data
    chown user:user /config
    chown user:user /opt/run.sh
}

set_cron () {
    echo "[entry.sh] Setting cron"

    if [ -f "/etc/crontabs/user" ]; then
        echo "[entry.sh] Crontab exist. Skipped"
        return
    fi

    echo "[entry.sh] Crontab schedule:  ${CRON_VAR}"
    echo "${CRON_VAR} /bin/sh /opt/run.sh" > /tmp/cron

    crontab -u user /tmp/cron
    rm /tmp/cron
}

set_auto_update_cron () {
    {
        if [ -f /etc/crontabs/root ]; then
            awk '
                NF >= 3 && $1 !~ /^#/ && $(NF - 1) == "/bin/sh" && $NF == "/opt/auto_update.sh" { next }
                { print }
            ' /etc/crontabs/root
        fi
        printf '%s /bin/sh /opt/auto_update.sh\n' "$AUTO_UPDATE_CRON"
    } | crontab -
}

gen_default_config () {
    if [ -f /config/scsd.conf ]; then
        echo "[entry.sh] Config exist. Skip default config creation"
        return
    fi

    if [ -f /config/scsd.conf.default ]; then
        echo "[entry.sh] Default config exist. Skip default config creation"
        return
    fi

    echo -e '[General]\nsave_dir = /data\n' > /config/scsd.conf.default
    chown user:user /config/scsd.conf.default
    echo "[entry.sh] Default config created"
}

create_scsd_dockerenv () {
    if [ -f "/.scsd_dockerenv" ]; then
        echo "[entry.sh] .scsd_dockerenv exist. Skipped"
        return
    fi
    echo "[entry.sh] Creating .scsd_dockerenv"
    touch "/.scsd_dockerenv"
}

is_web_service () {
    [ "${1:-}" = "--web-service" ]
}

start_web () {
    config=/config/scsd.conf
    if [ ! -f "$config" ]; then
        config=/config/scsd.conf.default
    fi

    # Cron starts downloader jobs in this user's home directory.
    cd /user || exit 1
    export CRON_VAR
    exec s6-setuidgid user scsd-web -f "$config" "$@"
}

if is_web_service "$@"; then
    shift
    start_web "$@"
fi

new_user
set_permission
set_cron
set_auto_update_cron
gen_default_config
create_scsd_dockerenv

if [ "${1:-}" != "--setup-only" ]; then
    exec crond -f -d 8
fi
