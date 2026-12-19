#!/system/bin/sh
# Magisk /data/adb/modules/a101-worker/service.sh (unified A101 + Getir + GetirBuyuk)

WORKER_DIR="/data/local/tmp/a101-worker"
TS_DIR="/data/adb/a101-tailscale"
TS_BIN="$TS_DIR/bin/tailscale"
TSD_BIN="$TS_DIR/bin/tailscaled"
TS_SOCK="$TS_DIR/tailscaled.sock"
ENV_FILE="$WORKER_DIR/worker.env"
LOG_FILE="$WORKER_DIR/server.log"
TS_LOG="$WORKER_DIR/tailscaled.log"
TERMUX_BIN="/data/data/com.termux/files/usr/bin/python"
TERMUX_LIB="/data/data/com.termux/files/usr/lib"

# Wait for Android boot completion
while [ "$(getprop sys.boot_completed)" != "1" ]; do
    sleep 2
done
sleep 15

mkdir -p "$WORKER_DIR" "$TS_DIR"
exec >>"$LOG_FILE" 2>&1

echo "[$(date)] unified-worker starting..."

if [ ! -f "$ENV_FILE" ]; then
    echo "[$(date)] ERROR: $ENV_FILE missing; exiting."
    exit 1
fi

set -a
. "$ENV_FILE"
set +a

# Exempt Termux, A101, and Getir from Doze
dumpsys deviceidle whitelist +com.termux >/dev/null 2>&1 || true
dumpsys deviceidle whitelist +com.a101kapida.android >/dev/null 2>&1 || true
dumpsys deviceidle whitelist +com.getir >/dev/null 2>&1 || true

# Hold partial wake lock so Wi-Fi & servers stay responsive while screen is off
if [ -w /sys/power/wake_lock ]; then
    echo "a101_worker" > /sys/power/wake_lock 2>/dev/null || true
fi

# Start userspace tailscaled (no Android VPN slot / no tun0)
if [ -x "$TSD_BIN" ]; then
    (
        export HOME="$TS_DIR"
        export SSL_CERT_FILE="/data/data/com.termux/files/usr/etc/tls/cert.pem"
        while true; do
            echo "[$(date)] Starting userspace tailscaled..." >>"$TS_LOG"
            "$TSD_BIN" \
                --tun=userspace-networking \
                --statedir="$TS_DIR" \
                --socket="$TS_SOCK" \
                --port=41642 >>"$TS_LOG" 2>&1
            echo "[$(date)] tailscaled exited ($?); restarting in 5s..." >>"$TS_LOG"
            sleep 5
        done
    ) &
    (
        i=0
        while [ ! -S "$TS_SOCK" ] && [ "$i" -lt 20 ]; do
            sleep 1
            i=$((i + 1))
        done
        if [ -S "$TS_SOCK" ] && [ -x "$TS_BIN" ]; then
            "$TS_BIN" --socket="$TS_SOCK" up --accept-dns=false --hostname=redmi-a101 --timeout=15s >>"$TS_LOG" 2>&1 || true
        fi
    ) &
fi

export PYTHONPATH="$WORKER_DIR"
export LD_LIBRARY_PATH="$TERMUX_LIB"
export TMPDIR="/data/local/tmp"
export A101_SELECTORS_PATH="$WORKER_DIR/a101_selectors.json"
export GETIR_SELECTORS_PATH="$WORKER_DIR/getir_selectors.json"

while true; do
    if [ ! -x "$TERMUX_BIN" ]; then
        echo "[$(date)] Waiting for Termux python at $TERMUX_BIN..."
        sleep 10
        continue
    fi
    echo "[$(date)] Starting unified_server..."
    "$TERMUX_BIN" -u -m unified_server
    echo "[$(date)] Server exited ($?); restarting in 5s..."
    sleep 5
done
