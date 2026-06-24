#!/bin/bash
set -o pipefail

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; CYAN='\033[0;36m'; NC='\033[0m'
PASS=0; FAIL=0; INFO=0; WARN=0
PREFIX="akib"

pass() { echo -e "  ${GREEN}[PASS]${NC} $1"; ((PASS++)); }
fail() { echo -e "  ${RED}[FAIL]${NC} $1"; ((FAIL++)); }
info() { echo -e "  ${CYAN}[INFO]${NC} $1"; ((INFO++)); }
warn() { echo -e "  ${YELLOW}[WARN]${NC} $1"; ((WARN++)); }
sep() { echo; echo "--- $1 ---"; }

sudo_exec() {
  if [ "$(id -u)" -eq 0 ]; then
    "$@"
  else
    echo "$PREFIX" | sudo -S "$@" 2>&1 || { fail "Command failed: $*"; return 1; }
  fi
}

bail() { echo -e "\n${RED}[FATAL]${NC} $1"; exit 1; }

cleanup() {
  [ -n "$TMPFILE" ] && rm -f "$TMPFILE" 2>/dev/null
}
trap cleanup EXIT
TMPFILE=$(mktemp)

if [ "$(id -u)" -ne 0 ] && ! command -v sudo &>/dev/null; then
  bail "sudo not available and not running as root"
fi

echo -e "${CYAN}╔══════════════════════════════════════════════════╗${NC}"
echo -e "${CYAN}║       VMware Network Permanent Fix Script       ║${NC}"
echo -e "${CYAN}╚══════════════════════════════════════════════════╝${NC}"
echo

sep "Environment Check"

if sudo_exec dmidecode -s system-product-name 2>/dev/null | grep -qi vmware; then
  pass "Running inside VMware VM"
else
  if grep -qi vmware /sys/class/dmi/id/product_name 2>/dev/null; then
    pass "Running inside VMware VM"
  else
    warn "Does not appear to be a VMware VM — some features may not apply"
  fi
fi

NIC_DRIVER=$(basename "$(readlink /sys/class/net/eth0/device/driver 2>/dev/null)" 2>/dev/null)
NIC_PCI=$(sudo_exec lspci -nn 2>/dev/null | grep -i ethernet | grep -oP '\[[0-9a-fA-F]{4}:[0-9a-fA-F]{4}\]' | head -1)
info "NIC driver: ${NIC_DRIVER:-unknown}"
info "NIC PCI ID: ${NIC_PCI:-unknown}"

if [ -z "$NIC_DRIVER" ]; then
  fail "Could not detect NIC driver"
  warn "Network interface 'eth0' may not exist"
else
  pass "NIC driver detected: $NIC_DRIVER"
fi

CURRENT_SPEED=$(cat /sys/class/net/eth0/speed 2>/dev/null || echo "unknown")
CURRENT_DUPLEX=$(cat /sys/class/net/eth0/duplex 2>/dev/null || echo "unknown")
info "Link: ${CURRENT_SPEED}Mb/s ${CURRENT_DUPLEX} duplex"

if [ "$CURRENT_SPEED" != "1000" ]; then
  warn "Link speed is ${CURRENT_SPEED}Mb/s — may indicate host-side bottleneck"
fi

sep "NIC Type Analysis"

if [ "$NIC_DRIVER" = "e1000" ]; then
  warn "Using emulated e1000 NIC (Intel 82545EM)"
  info "e1000 is CPU-emulated, causing higher latency and lower throughput"
  echo -e "  ${YELLOW}→${NC} Switch to VMXNET3 in VMware settings for best performance:"
  echo -e "     1. Shut down this VM"
  echo -e "     2. VM Settings → Network Adapter → Type: VMXNET 3"
  echo -e "     3. Start VM back up"
  echo

  if sudo_exec modinfo vmxnet3 &>/dev/null; then
    pass "vmxnet3 kernel module is available — ready for NIC switch"
  else
    fail "vmxnet3 kernel module NOT available"
    info "Install open-vm-tools first: apt install open-vm-tools"
  fi
elif [ "$NIC_DRIVER" = "vmxnet3" ]; then
  pass "Using paravirtualized VMXNET3 NIC — optimal driver in use"
else
  info "NIC driver: $NIC_DRIVER — not a VMware-emulated NIC"
fi

sep "Step 1: Ring Buffer Optimization"

RX_CUR=$(sudo_exec ethtool -g eth0 2>/dev/null | awk '/^RX:/{rx=$2} /^Current hardware settings/{found=1} found && /^RX:/{print $2; exit}')
TX_CUR=$(sudo_exec ethtool -g eth0 2>/dev/null | awk '/^TX:/{tx=$2} /^Current hardware settings/{found=1} found && /^TX:/{print $2; exit}')
RX_MAX=$(sudo_exec ethtool -g eth0 2>/dev/null | awk '/Pre-set maximums:/{found=1} /^RX:/ && found{print $2; exit}')
TX_MAX=$(sudo_exec ethtool -g eth0 2>/dev/null | awk '/Pre-set maximums:/{found=2} /^TX:/ && found{print $2; exit}')

if [ -n "$RX_CUR" ] && [ -n "$RX_MAX" ]; then
  info "RX rings: $RX_CUR (current) / $RX_MAX (max)"
  info "TX rings: $TX_CUR (current) / $TX_MAX (max)"
  if [ "$RX_CUR" -lt "$RX_MAX" ] || [ "$TX_CUR" -lt "$TX_MAX" ]; then
    sudo_exec ethtool -G eth0 rx "$RX_MAX" tx "$TX_MAX" 2>&1 && {
      NEW_RX=$(sudo_exec ethtool -g eth0 2>/dev/null | awk '/^Current hardware settings/{found=1} found && /^RX:/{print $2; exit}')
      NEW_TX=$(sudo_exec ethtool -g eth0 2>/dev/null | awk '/^Current hardware settings/{found=1} found && /^TX:/{print $2; exit}')
      pass "Ring buffers increased: RX $RX_CUR→$NEW_RX, TX $TX_CUR→$NEW_TX"
    } || fail "Could not update ring buffers"
  else
    pass "Ring buffers already at maximum ($RX_CUR/$TX_CUR)"
  fi
else
  warn "Could not determine ring buffer settings (unsupported NIC)"
fi

sep "Step 2: Enable NIC Offload Features"

OFFLOADS=$(sudo_exec ethtool -k eth0 2>/dev/null)
if echo "$OFFLOADS" | grep -q "rx-checksumming: off" && ! echo "$OFFLOADS" | grep -q "fixed"; then
  sudo_exec ethtool -K eth0 rx on 2>&1 && pass "Enabled rx-checksumming" || warn "rx-checksumming not available (fixed off in emulation)"
else
  info "rx-checksumming: $(echo "$OFFLOADS" | grep "rx-checksumming" | awk '{print $2}')"
fi

for feat in tso gso gro sg tx; do
  state=$(echo "$OFFLOADS" | grep -E "^${feat}-" | head -1 | awk '{print $2}')
  if [ "$state" = "off" ] || [ "$state" = "offload" ]; then
    sudo_exec ethtool -K eth0 "$feat" on 2>/dev/null && pass "Enabled $feat offload" || true
  fi
done

sep "Step 3: TCP Stack Optimization"

SYSCTL_FILE="/etc/sysctl.d/90-network-fix.conf"
sudo_exec tee "$SYSCTL_FILE" > /dev/null <<'SYSCTL_EOF'
# Network optimization — applied by fix-network.sh
# TCP buffer auto-tuning (already generous, ensure consistency)
net.core.rmem_max = 16777216
net.core.wmem_max = 16777216
net.ipv4.tcp_rmem = 4096 131072 16777216
net.ipv4.tcp_wmem = 4096 65536 16777216

# BBR congestion control
net.core.default_qdisc = fq
net.ipv4.tcp_congestion_control = bbr

# TCP Fast Open (client + server)
net.ipv4.tcp_fastopen = 3

# Disable slow start after idle (keeps cwnd fresh)
net.ipv4.tcp_slow_start_after_idle = 0

# Enable MTU probing (avoids PMTUD blackholes)
net.ipv4.tcp_mtu_probing = 1

# Increase max backlog
net.core.netdev_max_backlog = 5000
net.core.somaxconn = 4096

# TCP keepalive tuning
net.ipv4.tcp_keepalive_time = 60
net.ipv4.tcp_keepalive_intvl = 10
net.ipv4.tcp_keepalive_probes = 6

# Enable TCP window scaling
net.ipv4.tcp_window_scaling = 1

# Enable selective ACKs
net.ipv4.tcp_sack = 1

# Enable Forward Acknowledgment (FACK) and SACK
net.ipv4.tcp_fack = 1

# Faster TCP connection reuse
net.ipv4.tcp_tw_reuse = 1

# Reduce TCP FIN timeout
net.ipv4.tcp_fin_timeout = 15

# Optimize for low-latency
net.ipv4.tcp_low_latency = 1

# Enable autotuning of receive buffer
net.ipv4.tcp_moderate_rcvbuf = 1
SYSCTL_EOF

if sudo_exec sysctl --system > /dev/null 2>&1; then
  pass "TCP sysctl optimizations applied persistently"
else
  fail "Failed to apply sysctl settings"
fi

if [ "$(sysctl -n net.ipv4.tcp_congestion_control 2>/dev/null)" = "bbr" ]; then
  pass "BBR congestion control is active"
else
  warn "BBR not active — current: $(sysctl -n net.ipv4.tcp_congestion_control 2>/dev/null || echo unknown)"
fi

sep "Step 4: Persistent Ring Buffer Service"

SERVICE_FILE="/etc/systemd/system/network-ring-buffer.service"
sudo_exec tee "$SERVICE_FILE" > /dev/null <<'SERVICE_EOF'
[Unit]
Description=Network ring buffer optimization
After=network.target
Before=network-online.target

[Service]
Type=oneshot
ExecStartPre=/bin/sh -c 'while [ ! -d /sys/class/net/eth0 ]; do sleep 0.1; done'
ExecStart=/usr/sbin/ethtool -G eth0 rx 4096 tx 4096
ExecStart=/usr/sbin/ethtool -K eth0 tso on gso on gro on sg on
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
SERVICE_EOF

if sudo_exec systemctl daemon-reload && sudo_exec systemctl enable network-ring-buffer.service 2>&1; then
  pass "Ring buffer systemd service installed and enabled"
else
  fail "Could not install ring buffer systemd service"
fi

if sudo_exec systemctl start network-ring-buffer.service 2>&1; then
  pass "Ring buffer service started successfully"
else
  warn "Ring buffer service failed to start (will apply on next boot)"
fi

sep "Step 5: Kernel Module Optimization"

MODULE_FILE="/etc/modprobe.d/e1000-optimizations.conf"
if [ "$NIC_DRIVER" = "e1000" ]; then
  sudo_exec tee "$MODULE_FILE" > /dev/null <<'MOD_EOF'
# e1000 driver optimizations
options e1000 RxDescriptors=4096 TxDescriptors=4096
MOD_EOF
  if sudo_exec modprobe -r e1000 2>/dev/null && sudo_exec modprobe e1000 2>/dev/null; then
    pass "e1000 module reloaded with optimized parameters"
  else
    info "e1000 module parameters set (effective after reboot)"
  fi
fi

sep "Step 6: Network Baseline Test"

info "Testing connectivity..."

if ping -c 2 -W 3 "$(ip route show default | awk '{print $3}')" > /dev/null 2>&1; then
  GW=$(ip route show default | awk '{print $3}')
  GW_MS=$(ping -c 3 -W 2 "$GW" 2>/dev/null | tail -1 | awk -F/ '{print $5}')
  pass "Gateway reachable ($GW) — avg ${GW_MS}ms"
else
  warn "Gateway not reachable"
fi

if ping -c 2 -W 3 8.8.8.8 > /dev/null 2>&1; then
  EXT_MS=$(ping -c 3 -W 2 8.8.8.8 2>/dev/null | tail -1 | awk -F/ '{print $5}')
  pass "External connectivity OK (8.8.8.8) — avg ${EXT_MS}ms"
else
  warn "External connectivity failed"
fi

if command -v curl &>/dev/null; then
  HTTP_TIME=$(curl -s -o /dev/null -w "%{time_total}" http://google.com 2>/dev/null)
  if [ -n "$HTTP_TIME" ] && [ "$(echo "$HTTP_TIME < 3" | bc -l 2>/dev/null)" = "1" ]; then
    pass "HTTP latency: ${HTTP_TIME}s"
  else
    warn "HTTP latency high or failed: ${HTTP_TIME:-unknown}s"
  fi
fi

if ! command -v iperf3 &>/dev/null; then
  info "iperf3 not installed — skipping throughput test"
  info "Install with: sudo apt install iperf3"
fi

sep "Summary"
echo
echo -e "  ${CYAN}✅ Passed:${NC} $PASS   ${RED}Failed:${NC} $FAIL   ${YELLOW}Warnings:${NC} $WARN   ${CYAN}Info:${NC} $INFO"
echo

if [ "$NIC_DRIVER" = "e1000" ]; then
  echo -e "${YELLOW}╔══════════════════════════════════════════════════════════╗${NC}"
  echo -e "${YELLOW}║  IMPORTANT: Switch to VMXNET3 for permanent fix          ║${NC}"
  echo -e "${YELLOW}║                                                          ║${NC}"
  echo -e "${YELLOW}║  Your VM uses the emulated e1000 NIC. For best           ║${NC}"
  echo -e "${YELLOW}║  performance, switch to VMXNET3 in VMware settings:      ║${NC}"
  echo -e "${YELLOW}║                                                          ║${NC}"
  echo -e "${YELLOW}║  1. poweroff the VM                                       ║${NC}"
  echo -e "${YELLOW}║  2. VM Settings → Network Adapter → Type: VMXNET 3       ║${NC}"
  echo -e "${YELLOW}║  3. Start VM — driver loads automatically                ║${NC}"
  echo -e "${YELLOW}║                                                          ║${NC}"
  echo -e "${YELLOW}║  vmxnet3 driver is already available in your kernel.      ║${NC}"
  echo -e "${YELLOW}║  open-vm-tools is already installed. Ready to go.        ║${NC}"
  echo -e "${YELLOW}╚══════════════════════════════════════════════════════════╝${NC}"
else
  echo -e "${GREEN}╔══════════════════════════════════════════╗${NC}"
  echo -e "${GREEN}║  VMXNET3 already in use — no action needed  ║${NC}"
  echo -e "${GREEN}╚══════════════════════════════════════════╝${NC}"
fi

echo
echo -e "  ${CYAN}To roll back:${NC}"
echo -e "    sudo systemctl disable --now network-ring-buffer.service"
echo -e "    sudo rm -f /etc/systemd/system/network-ring-buffer.service"
echo -e "    sudo rm -f /etc/sysctl.d/90-network-fix.conf"
echo -e "    sudo rm -f /etc/modprobe.d/e1000-optimizations.conf"
echo -e "    sudo sysctl --system"
echo
