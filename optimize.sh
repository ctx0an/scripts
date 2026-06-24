#!/bin/bash
# VMware VM Optimization Script
# Run this once with sudo

set -e

echo "=== VMware VM Optimization ==="
echo

# 1. sysctl tweaks
echo "[1/8] sysctl optimizations..."
cat > /etc/sysctl.d/99-vm-optimizations.conf <<'EOF'
vm.swappiness=10
vm.vfs_cache_pressure=50
vm.dirty_ratio=5
vm.dirty_background_ratio=3
vm.page-cluster=0
vm.overcommit_memory=1
vm.dirty_expire_centisecs=500
vm.dirty_writeback_centisecs=100
net.core.rmem_max=16777216
net.core.wmem_max=16777216
net.ipv4.tcp_rmem=4096 87380 16777216
net.ipv4.tcp_wmem=4096 65536 16777216
net.core.default_qdisc=fq
net.ipv4.tcp_congestion_control=bbr
net.ipv4.tcp_fastopen=3
net.ipv4.tcp_slow_start_after_idle=0
kernel.numa_balancing=0
EOF
sysctl --system > /dev/null
echo "  Done."

# 2. noatime mount
echo "[2/8] noatime mount..."
sed -i 's/errors=remount-ro/errors=remount-ro,noatime,nodiratime/' /etc/fstab
echo "  Done."

# 3. I/O scheduler
echo "[3/8] I/O scheduler..."
cat > /etc/udev/rules.d/60-iosched.rules <<'EOF'
ACTION=="add|change", KERNEL=="sd*", ATTR{queue/rotational}=="0", ATTR{queue/scheduler}="none"
ACTION=="add|change", KERNEL=="nvme*", ATTR{queue/scheduler}="none"
EOF
echo 'none' > /sys/block/sda/queue/scheduler 2>/dev/null || true
echo "  Done."

# 4. Disable services
echo "[4/8] disabling services..."
for svc in accounts-daemon colord ModemManager bluetooth cups; do
  systemctl disable --now "$svc" 2>/dev/null || true
done
echo "  Done."

# 5. Blacklist modules
echo "[5/8] blacklisting modules..."
cat > /etc/modprobe.d/blacklist-vm.conf <<'EOF'
blacklist btusb
blacklist bluetooth
blacklist floppy
EOF
echo "  Done."

# 6. Install preload
echo "[6/8] installing preload..."
apt-get install -y preload 2>/dev/null || echo "  preload not available, skipping"
echo "  Done."

# 7. GRUB
echo "[7/8] updating GRUB..."
CUR=$(grep -Po 'GRUB_CMDLINE_LINUX_DEFAULT="\K[^"]*' /etc/default/grub)
if ! echo "$CUR" | grep -q "mitigations=off"; then
  sed -i "s/GRUB_CMDLINE_LINUX_DEFAULT=\"$CUR\"/GRUB_CMDLINE_LINUX_DEFAULT=\"$CUR mitigations=off nowatchdog nvme_core.default_ps_max_latency_us=0\"/" /etc/default/grub
fi
update-grub > /dev/null 2>&1
echo "  Done."

# 8. Cleanup
echo "[8/8] cleaning..."
apt-get autoremove --purge -y > /dev/null 2>&1
apt-get autoclean -y > /dev/null 2>&1
journalctl --vacuum-time=7d > /dev/null 2>&1
echo "  Done."

echo
echo "=== All done! Reboot to activate GRUB params and noatime. ==="
