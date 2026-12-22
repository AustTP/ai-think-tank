#!/bin/bash
# External chief-of-staff lite: probe the tank's HTTP surface, restart on
# wedge, escalate to Telegram. Runs OUTSIDE the tank process (systemd timer,
# 2-minute cadence) so a wedged or crashed tank cannot take its own
# supervisor down with it. Crash-loop guard: after 3 restarts within an hour
# it alerts instead of restarting, so a broken deploy cannot ping-pong.
# State lives under the unit user's writable home cache dir. Writes under root-owned /run 403'd, so the failure streak never accumulated and the crash-loop guard never engaged (found via the 2026-12-22 upgrade window).
set -u
URL="http://100.88.51.79:8936/"
FAIL_STATE=/home/ubuntu/.cache/think-tank-watchdog.failures
RESTART_LOG=/home/ubuntu/.cache/think-tank-watchdog.restarts
ENV_FILE=/home/ubuntu/think-tank/.env
MAX_STRIKES=3
CRASHLOOP_LIMIT=3
WINDOW_S=3600

_env_val() {
    grep -E "^$1=" "$ENV_FILE" | head -1 | cut -d= -f2- | sed 's/^"//;s/"$//'
}

tg_send() {
    local token chat
    token=$(_env_val TELEGRAM_BOT_TOKEN)
    chat=$(_env_val TELEGRAM_ALLOWED_CHAT_IDS | tr ',;' '  ' | awk '{print $1}')
    [ -n "$token" ] && [ -n "$chat" ] || { logger -t think-tank-watchdog "telegram not configured"; return 0; }
    curl -sf --max-time 15 "https://api.telegram.org/bot${token}/sendMessage" \
        -d chat_id="$chat" --data-urlencode "text=$1" > /dev/null \
        || logger -t think-tank-watchdog "telegram send failed"
}

now=$(date +%s)

if curl -sf --max-time 20 "$URL" > /dev/null; then
    rm -f "$FAIL_STATE"
    exit 0
fi

fails=$(($(cat "$FAIL_STATE" 2>/dev/null || echo 0) + 1))
echo "$fails" > "$FAIL_STATE"
logger -t think-tank-watchdog "probe failed ($fails consecutive)"
[ "$fails" -ge "$MAX_STRIKES" ] || exit 0

recent=0
if [ -f "$RESTART_LOG" ]; then
    while read -r ts; do
        [ "$((now - ts))" -lt "$WINDOW_S" ] && recent=$((recent + 1))
    done < "$RESTART_LOG"
fi

if [ "$recent" -ge "$CRASHLOOP_LIMIT" ]; then
    logger -t think-tank-watchdog "crash loop: $recent restarts in ${WINDOW_S}s -- alerting, not restarting"
    tg_send "think-tank watchdog: CRASH LOOP ($recent restarts in the last hour) and the tank is still unresponsive. Auto-restart paused; manual intervention needed."
    exit 0
fi

logger -t think-tank-watchdog "restarting think-tank"
echo "$now" >> "$RESTART_LOG"
awk -v n="$now" -v w="$WINDOW_S" '$1 >= n - w' "$RESTART_LOG" > "${RESTART_LOG}.tmp" 2>/dev/null && mv "${RESTART_LOG}.tmp" "$RESTART_LOG"
systemctl restart think-tank.service
tg_send "think-tank watchdog: restarted the tank after ${MAX_STRIKES} consecutive failed HTTP probes (~$((MAX_STRIKES * 2)) min unresponsive)."
