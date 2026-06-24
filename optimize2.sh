#!/bin/bash
# Phase 2: Extreme VM responsiveness optimizations
# Safe changes only

set -e

apply_sysctl() { echo "$2" > "/proc/sys/$1" 2>/dev/null || true; }

echo "=== Phase 2: Peak VM Performance ==="
echo

# 1. Enable zswap at boot
echo "[1/6] Enabling zswap (compressed RAM cache)..."
GRUB_FILE=/etc/default/grub
CUR=$(grep -Po 'GRUB_CMDLINE_LINUX_DEFAULT="\K[^"]*' "$GRUB_FILE")
if ! echo "$CUR" | grep -q "zswap.enabled=1"; then
  NEW="$CUR zswap.enabled=1 zswap.compressor=lz4 zswap.zpool=zsmalloc zswap.max_pool_percent=20"
  sed -i "s/GRUB_CMDLINE_LINUX_DEFAULT=\"$CUR\"/GRUB_CMDLINE_LINUX_DEFAULT=\"$NEW\"/" "$GRUB_FILE"
  update-grub 2>/dev/null
fi
# Enable right now too
modprobe lz4 2>/dev/null || true
echo 1 > /sys/module/zswap/parameters/enabled 2>/dev/null || echo "  (will activate on reboot)"
echo "  Done."

# 2. THP to madvise only
echo "[2/6] Setting THP to madvise (reduces latency)..."
echo madvise > /sys/kernel/mm/transparent_hugepage/enabled
if [ -f /sys/kernel/mm/transparent_hugepage/defrag ]; then
  echo madvise > /sys/kernel/mm/transparent_hugepage/defrag
fi
cat > /etc/udev/rules.d/99-transparent-hugepage.rules <<'EOF'
ACTION=="add", SUBSYSTEM=="module", KERNEL=="kvm", ATTR{parameters/halt_poll_ns}="0"
EOF
echo "  Done."

# 3. Aggressive VM tweaks
echo "[3/6] Aggressive memory tuning..."
tee /etc/sysctl.d/99-vm-perf.conf > /dev/null <<'EOF'
# Minimize swapping at all costs
vm.swappiness=1
vm.page-cluster=0
# Memory management for responsiveness
vm.vfs_cache_pressure=50
vm.dirty_ratio=5
vm.dirty_background_ratio=2
vm.dirty_expire_centisecs=500
vm.dirty_writeback_centisecs=100
# Reduce compaction overhead
vm.compaction_proactiveness=0
vm.extfrag_threshold=500
vm.watermark_scale_factor=50
# Reduce THP overhead for non-madvised allocations
vm.max_map_count=1048576
# Kernel tuning
kernel.numa_balancing=0
kernel.timer_slack=10
# Network (BBR + buffer tuning)
net.core.rmem_max=16777216
net.core.wmem_max=16777216
net.ipv4.tcp_rmem=4096 87380 16777216
net.ipv4.tcp_wmem=4096 65536 16777216
net.core.default_qdisc=fq
net.ipv4.tcp_congestion_control=bbr
net.ipv4.tcp_fastopen=3
net.ipv4.tcp_slow_start_after_idle=0
EOF
sysctl --system > /dev/null
echo "  Done."

# 4. XFCE disable compositing & animations
echo "[4/6] Disabling XFCE compositing & animations..."
if command -v xfconf-query &>/dev/null; then
  # Disable compositor
  xfconf-query -c xfwm4 -p /general/use_compositing -s false 2>/dev/null || true
  # Disable window animations
  xfconf-query -c xfwm4 -p /general/mousewheel_rollup -s false 2>/dev/null || true
  xfconf-query -c xfwm4 -p /general/show_desktop_shadow -s false 2>/dev/null || true
  # Reduce workspace count to 2 (less GPU overhead)
  xfconf-query -c xfwm4 -p /general/workspace_count -s 2 2>/dev/null || true
  # Disable tabwin
  xfconf-query -n -c xfwm4 -p /general/tabwin_interval -s 0 2>/dev/null || true
fi
echo "  Done."

# 5. Reduce GUI lag further
echo "[5/6] Reducing GUI latency..."
# LightDM greeter - disable fancy graphics
if [ -f /etc/lightdm/lightdm-gtk-greeter.conf ]; then
  sed -i 's/^background=/#background=/' /etc/lightdm/lightdm-gtk-greeter.conf 2>/dev/null || true
  sed -i 's/^theme-name=.*/theme-name=Adwaita/' /etc/lightdm/lightdm-gtk-greeter.conf 2>/dev/null || true
fi
# Reduce journald sync
sed -i 's/^#SyncIntervalSec=.*/SyncIntervalSec=0/' /etc/systemd/journald.conf 2>/dev/null || true
systemctl restart systemd-journald 2>/dev/null || true
echo "  Done."

# 6. Disable swap (we have zswap now)
echo "[6/6] Removing slow disk swap in favor of zswap..."
swapoff -a 2>/dev/null || true
# Comment out swap in fstab but keep as reference
sed -i 's|^/swap none swap|#/swap none swap|' /etc/fstab 2>/dev/null || true
echo "  Done."

echo
echo "=== Phase 2 complete! ==="
echo "Reboot strongly recommended for zswap + all params to take full effect."
