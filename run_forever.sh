#!/usr/bin/env bash
# Watchdog: restart main.py whenever it exits, with a 15-second delay.
# Compatible with Git Bash on Windows.
# Usage: bash run_forever.sh

LOG_DIR="logs"
LOG_FILE="$LOG_DIR/watchdog.log"

mkdir -p "$LOG_DIR"

log() {
    local ts
    ts="$(date '+%Y-%m-%dT%H:%M:%S')"
    echo "$ts  $*" | tee -a "$LOG_FILE"
}

log "Watchdog started (PID $$)"

while true; do
    log "Starting main.py …"
    python main.py
    EXIT_CODE=$?
    log "main.py exited with code $EXIT_CODE — restarting in 15s"
    sleep 15
done
