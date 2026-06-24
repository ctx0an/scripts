#!/bin/bash
# Bluetooth Auto-Fix Script
# Diagnoses and repairs common Bluetooth issues: adapter, pairing, audio, kernel modules

set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

log()   { echo -e "${GREEN}[OK]${NC} $*"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $*"; }
fail()  { echo -e "${RED}[FAIL]${NC} $*"; }
info()  { echo -e "${CYAN}[INFO]${NC} $*"; }

PASS="a99B*25#"
sudo -S <<< "$PASS" true 2>/dev/null

echo -e "${CYAN}========================================${NC}"
echo -e "${CYAN}   Bluetooth Auto-Fix Script v2.0${NC}"
echo -e "${CYAN}========================================${NC}"
echo

# ── Step 1: Check if Bluetooth hardware exists ──
echo -e "${CYAN}── Step 1: Hardware Detection ──${NC}"
if ! lspci 2>/dev/null | grep -iq bluetooth && ! lsusb 2>/dev/null | grep -iq bluetooth; then
    if ! hciconfig 2>/dev/null | grep -q hci; then
        fail "No Bluetooth adapter detected. Check if hardware is present or if drivers are loaded."
        exit 1
    fi
fi
HCI_DEV=$(hciconfig 2>/dev/null | grep -o 'hci[0-9]*' | head -1)
[ -z "$HCI_DEV" ] && HCI_DEV="hci0"
log "Bluetooth adapter found: $HCI_DEV"

# ── Step 2: Check and load kernel module ──
echo -e "\n${CYAN}── Step 2: Kernel Module Check ──${NC}"
BT_MODULES=$(lsmod | grep -i bluetooth | awk '{print $1}')
if [ -z "$BT_MODULES" ]; then
    warn "No Bluetooth kernel modules loaded. Attempting to load..."
    sudo -S <<< "$PASS" modprobe btusb 2>/dev/null && log "Loaded btusb module" || warn "Could not load btusb"
    sudo -S <<< "$PASS" modprobe bluetooth 2>/dev/null && log "Loaded bluetooth module" || warn "Could not load bluetooth"
    sleep 1
else
    log "Kernel modules loaded: $BT_MODULES"
fi

# ── Step 3: Check rfkill blocks ──
echo -e "\n${CYAN}── Step 3: RF Kill Check ──${NC}"
BT_RFKILL=$(rfkill list bluetooth 2>/dev/null)
if echo "$BT_RFKILL" | grep -q "Soft blocked: yes"; then
    warn "Bluetooth soft-blocked. Unblocking..."
    sudo -S <<< "$PASS" rfkill unblock bluetooth 2>/dev/null && log "Soft block removed" || fail "Could not unblock"
fi
if echo "$BT_RFKILL" | grep -q "Hard blocked: yes"; then
    fail "Bluetooth HARD-blocked. Check physical switch or BIOS settings."
else
    log "No RF kill blocks"
fi

# ── Step 4: Check and restart bluetoothd ──
echo -e "\n${CYAN}── Step 4: Service Check ──${NC}"
BT_STATUS=$(systemctl is-active bluetooth 2>/dev/null || true)
if [ "$BT_STATUS" != "active" ]; then
    warn "Bluetooth service is $BT_STATUS. Restarting..."
    sudo -S <<< "$PASS" systemctl restart bluetooth 2>/dev/null
    sleep 2
    BT_STATUS=$(systemctl is-active bluetooth 2>/dev/null || true)
    [ "$BT_STATUS" = "active" ] && log "Service restarted successfully" || fail "Service still $BT_STATUS"
else
    log "Bluetooth service is active"
fi

# Ensure enabled on boot
if ! systemctl is-enabled bluetooth 2>/dev/null | grep -q enabled; then
    sudo -S <<< "$PASS" systemctl enable bluetooth 2>/dev/null
    log "Enabled bluetooth on boot"
fi

# ── Step 5: Power cycle the adapter ──
echo -e "\n${CYAN}── Step 5: Power Cycle Adapter ──${NC}"
bluetoothctl power off 2>/dev/null
sleep 1
bluetoothctl power on 2>/dev/null && log "Adapter powered on" || fail "Could not power on adapter"

# ── Step 6: Fix agent registration ──
echo -e "\n${CYAN}── Step 6: Agent Registration ──${NC}"
bluetoothctl agent on 2>/dev/null
bluetoothctl default-agent 2>/dev/null
log "Agent configured"

# ── Step 7: Enable discoverable/pairable ──
echo -e "\n${CYAN}── Step 7: Discoverable & Pairable Mode ──${NC}"
bluetoothctl discoverable on 2>/dev/null && log "Discoverable: ON" || warn "Could not set discoverable"
bluetoothctl pairable on 2>/dev/null && log "Pairable: ON" || warn "Could not set pairable"

# ── Step 8: Clear stale device cache ──
echo -e "\n${CYAN}── Step 8: Device Cache Cleanup ──${NC}"
KNOWN_DEVICES=$(bluetoothctl devices 2>/dev/null | awk '{print $2}')
DEVICE_COUNT=$(echo "$KNOWN_DEVICES" | grep -c . || true)
if [ "$DEVICE_COUNT" -gt 0 ]; then
    info "Found $DEVICE_COUNT cached device(s). Removing stale entries..."
    for MAC in $KNOWN_DEVICES; do
        bluetoothctl untrust "$MAC" 2>/dev/null
        bluetoothctl remove "$MAC" 2>/dev/null
        log "Removed $MAC"
    done
else
    log "No cached devices to clean"
fi

# ── Step 9: Check audio subsystem ──
echo -e "\n${CYAN}── Step 9: Audio Subsystem Check ──${NC}"
if command -v pactl &>/dev/null; then
    BT_SINKS=$(pactl list sinks short 2>/dev/null | grep -i blue || true)
    BT_SOURCES=$(pactl list sources short 2>/dev/null | grep -i blue || true)
    if [ -z "$BT_SINKS" ] && [ -z "$BT_SOURCES" ]; then
        info "No Bluetooth audio devices currently connected (expected if nothing is paired)"
    else
        log "Bluetooth audio devices found in PulseAudio"
    fi
else
    info "PulseAudio not found, skipping audio check"
fi

if command -v pipewire &>/dev/null; then
    log "PipeWire is installed"
fi

# ── Step 10: Final status ──
echo -e "\n${CYAN}── Final Status ──${NC}"
echo "Adapter:  $(bluetoothctl show 2>/dev/null | grep 'Powered:' | awk '{print $2}')"
echo "Discoverable: $(bluetoothctl show 2>/dev/null | grep 'Discoverable:' | awk '{print $2}')"
echo "Pairable: $(bluetoothctl show 2>/dev/null | grep 'Pairable:' | awk '{print $2}')"
echo "Service:  $(systemctl is-active bluetooth 2>/dev/null)"

echo
echo -e "${GREEN}========================================${NC}"
echo -e "${GREEN}   Bluetooth reset complete!${NC}"
echo -e "${GREEN}========================================${NC}"
echo
echo "To pair a new device:"
echo "  1. Put your device in pairing mode"
echo "  2. Run: bluetoothctl scan on"
echo "  3. Run: bluetoothctl pair XX:XX:XX:XX:XX:XX"
echo "  4. Run: bluetoothctl trust XX:XX:XX:XX:XX:XX"
echo "  5. Run: bluetoothctl connect XX:XX:XX:XX:XX:XX"
echo
echo "To pair a specific device now, run:"
echo "  bluetoothctl"
echo "  > scan on"
echo "  > pair <MAC>"
echo "  > trust <MAC>"
echo "  > connect <MAC>"
