#!/usr/bin/env python3
"""
⚡ Linux System Tracker & Auto-Healer ⚡
A zero-dependency, real-time Linux health monitoring dashboard
equipped with an intelligent background self-healing engine.
"""

import os
import sys
import time
import shutil
import subprocess
import glob
import re
import math
import pwd
import select
import termios
import tty
import signal
from datetime import datetime

# =====================================================================
# Configuration & ANSI Colors
# =====================================================================

USE_COLOR = sys.stdout.isatty()
GREEN = "\033[92m" if USE_COLOR else ""
RED = "\033[91m" if USE_COLOR else ""
YELLOW = "\033[93m" if USE_COLOR else ""
CYAN = "\033[96m" if USE_COLOR else ""
BLUE = "\033[94m" if USE_COLOR else ""
MAGENTA = "\033[95m" if USE_COLOR else ""
BOLD = "\033[1m" if USE_COLOR else ""
RESET = "\033[0m" if USE_COLOR else ""

LOG_FILE_PATH = "/var/log/system_tracker.log" if os.geteuid() == 0 else os.path.expanduser("~/.local/share/system_tracker.log")

# Global list to hold recent logged events for dashboard rendering
recent_events = []


def color(text, color_code):
    """Helper to apply ANSI colors if enabled."""
    if USE_COLOR:
        return f"{color_code}{text}{RESET}"
    return text


def format_size(size_bytes):
    """Converts bytes to human readable string."""
    if size_bytes == 0:
        return "0 B"
    size_name = ("B", "KB", "MB", "GB", "TB")
    i = int(math.floor(math.log(size_bytes, 1024)))
    p = math.pow(1024, i)
    s = round(size_bytes / p, 2)
    return f"{s} {size_name[i]}"


# =====================================================================
# Safe System Metric Gatherers
# =====================================================================

def get_cpu_times():
    """Reads /proc/stat to gather CPU ticks for utilization calculation."""
    try:
        with open("/proc/stat", "r") as f:
            line = f.readline()
        parts = line.split()
        # total = user + nice + system + idle + iowait + irq + softirq + steal
        values = [float(x) for x in parts[1:9]]
        total_time = sum(values)
        idle_time = values[3] + values[4]  # idle + iowait
        return total_time, idle_time
    except Exception:
        return 0, 0


def get_ram_usage():
    """Reads /proc/meminfo to calculate exact total and used RAM."""
    try:
        mem = {}
        with open("/proc/meminfo", "r") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2:
                    mem[parts[0].replace(":", "")] = int(parts[1])
        total = mem.get("MemTotal", 0) * 1024
        free = mem.get("MemFree", 0) * 1024
        buffers = mem.get("Buffers", 0) * 1024
        cached = mem.get("Cached", 0) * 1024
        # modern kernels have MemAvailable
        available = mem.get("MemAvailable", free + buffers + cached) * 1024
        used = total - available
        percent = (used / total) * 100 if total > 0 else 0
        return total, used, percent
    except Exception:
        return 0, 0, 0


def get_cpu_temp():
    """Reads core thermal zones or hardware monitors to get CPU temperature."""
    # Check thermal zones
    for path in glob.glob("/sys/class/thermal/thermal_zone*/temp"):
        try:
            with open(path, "r") as f:
                temp = int(f.read().strip())
                if temp > 0:
                    return temp / 1000.0
        except Exception:
            pass
    # Fallback to hardware sensors (hwmon)
    for path in glob.glob("/sys/class/hwmon/hwmon*/temp*_input"):
        try:
            with open(path, "r") as f:
                temp = int(f.read().strip())
                if temp > 0:
                    return temp / 1000.0
        except Exception:
            pass
    return 0.0


def get_uptime():
    """Calculates active system uptime from /proc/uptime."""
    try:
        with open("/proc/uptime", "r") as f:
            uptime_sec = float(f.readline().split()[0])
        days = int(uptime_sec // 86400)
        hours = int((uptime_sec % 86400) // 3600)
        minutes = int((uptime_sec % 3600) // 60)
        if days > 0:
            return f"{days}d {hours}h {minutes}m"
        elif hours > 0:
            return f"{hours}h {minutes}m"
        else:
            return f"{minutes}m"
    except Exception:
        return "Unknown"


def get_ping_latency():
    """Tests connection to Google DNS (8.8.8.8) to check network health."""
    try:
        res = subprocess.run(["ping", "-c", "1", "-W", "1", "8.8.8.8"], capture_output=True, text=True, timeout=1.2)
        if res.returncode == 0:
            match = re.search(r"time=(\d+(?:\.\d+)?) ms", res.stdout)
            if match:
                return float(match.group(1))
            return 0.0
    except Exception:
        pass
    return -1.0  # Offline indicator


def detect_services():
    """Auto-detects active critical services installed on this machine."""
    candidates = ["docker", "cron", "NetworkManager", "systemd-journald", "ssh", "dbus"]
    installed = []
    for s in candidates:
        try:
            res = subprocess.run(["systemctl", "list-unit-files", f"{s}.service"], capture_output=True, text=True, timeout=2)
            if s in res.stdout:
                installed.append(s)
        except Exception:
            pass
    if not installed:
        installed = ["cron", "systemd-journald"]
    return installed[:6]  # Monitor top 6 services


def get_service_status(service):
    """Retrieves service status via systemctl."""
    try:
        res = subprocess.run(["systemctl", "is-active", service], capture_output=True, text=True, timeout=1.5)
        status = res.stdout.strip()
        return status == "active", status
    except Exception:
        return False, "unknown"


def get_zombie_pids():
    """Finds all defunct (zombie) process PIDs on the system."""
    zombies = []
    for path in glob.glob("/proc/[0-9]*/status"):
        try:
            with open(path, "r") as f:
                content = f.read()
            pid_match = re.search(r"^Pid:\s+(\d+)", content, re.MULTILINE)
            state_match = re.search(r"^State:\s+Z", content, re.MULTILINE)
            if pid_match and state_match:
                zombies.append(int(pid_match.group(1)))
        except Exception:
            pass
    return zombies


def reap_zombie(pid):
    """Sends SIGCHLD to parent process of zombie to trigger reaping."""
    try:
        with open(f"/proc/{pid}/status", "r") as f:
            for line in f:
                if line.startswith("PPid:"):
                    parent_pid = int(line.split()[1])
                    os.kill(parent_pid, signal.SIGCHLD)
                    return True
    except Exception:
        pass
    return False


# =====================================================================
# Logging & Console Helpers
# =====================================================================

def log_event(message, level="INFO"):
    """Logs system health details to local file and updates memory queue."""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    formatted_msg = f"[{timestamp}] {level}: {message}"
    
    # Store clean format for terminal rendering (limited queue)
    recent_events.append(f"[{timestamp}] {message}")
    if len(recent_events) > 5:
        recent_events.pop(0)

    try:
        # Create user logs path if it does not exist
        if os.geteuid() != 0:
            os.makedirs(os.path.dirname(LOG_FILE_PATH), exist_ok=True)
        with open(LOG_FILE_PATH, "a") as f:
            f.write(formatted_msg + "\n")
    except Exception:
        pass


def run_cmd(cmd, needs_sudo=False):
    """Wrapper to safely execute a subprocess command."""
    if needs_sudo and os.geteuid() != 0:
        cmd = ["sudo"] + cmd
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        return res.returncode == 0, res.stdout, res.stderr
    except Exception as e:
        return False, "", str(e)


# =====================================================================
# Terminal Screen Mechanics
# =====================================================================

class NonBlockingKeyboard:
    """Unix-based Terminal Context for non-blocking raw keystroke checking."""
    def __enter__(self):
        self.fd = sys.stdin.fileno()
        self.old_settings = termios.tcgetattr(self.fd)
        tty.setcbreak(self.fd)
        return self

    def __exit__(self, etype, value, traceback):
        termios.tcsetattr(self.fd, termios.TCSADRAIN, self.old_settings)

    def kbhit(self):
        dr, _, _ = select.select([sys.stdin], [], [], 0)
        return len(dr) > 0

    def getch(self):
        if self.kbhit():
            return sys.stdin.read(1)
        return None


def make_progress_bar(percent, width=20, active_color=GREEN):
    """Constructs a colored progress bar in console."""
    percent = max(0, min(100, percent))
    filled = int(round(percent / 100.0 * width))
    bar = "█" * filled + "░" * (width - filled)
    return color(bar, active_color)


def check_terminal_size():
    """Checks screen width and height bounds."""
    cols, rows = shutil.get_terminal_size()
    if cols < 80 or rows < 18:
        sys.stdout.write("\033[H\033[J")
        print(color("⚡ Linux System Tracker & Auto-Healer ⚡", BOLD + CYAN))
        print(color("\nWarning: Terminal size too small.", YELLOW))
        print(f"Current dimensions: {cols}x{rows} | Required size: at least 80x18")
        print("Please enlarge your terminal window...")
        sys.stdout.flush()
        return False
    return True


def draw_dashboard(metrics, services, recent_logs, has_sudo):
    """Draws a beautiful real-time system metrics console screen."""
    sys.stdout.write("\033[H")  # Move cursor to home (top-left) without flashing
    
    # 1. Header Line
    print(color("⚡ Linux System Tracker & Auto-Healer ⚡", BOLD + CYAN))
    
    priv_str = "Sudo Auto-Healer (ACTIVE)" if has_sudo else "User Space (READ-ONLY)"
    priv_color = GREEN if has_sudo else YELLOW
    
    print(f"Time: {metrics['time']} | Uptime: {metrics['uptime']} | Refresh: 2s | Mode: {color(priv_str, priv_color)}")
    print("-" * 80)

    # 2. Resource Utilizations
    print(color("[1] SYSTEM RESOURCE UTILIZATION", BOLD + BLUE))
    
    cpu_pct = metrics['cpu_pct']
    cpu_bar_color = RED if cpu_pct > 90 else (YELLOW if cpu_pct > 75 else GREEN)
    cpu_bar = make_progress_bar(cpu_pct, width=20, active_color=cpu_bar_color)
    temp_val = metrics['cpu_temp']
    temp_str = f"{temp_val}°C" if temp_val > 0 else "N/A"
    temp_color = RED if temp_val >= 80 else (YELLOW if temp_val >= 65 else GREEN)
    temp_status = color(metrics['cpu_temp_status'], temp_color)
    print(f"  CPU Usage: [{cpu_bar}] {cpu_pct:5.1f}% | Temp:  {temp_str:<6} ({temp_status})")

    ram_pct = metrics['ram_pct']
    ram_bar_color = RED if ram_pct > 90 else (YELLOW if ram_pct > 75 else GREEN)
    ram_bar = make_progress_bar(ram_pct, width=20, active_color=ram_bar_color)
    print(f"  RAM Usage: [{ram_bar}] {ram_pct:5.1f}% | Used:  {metrics['ram_used']} / {metrics['ram_total']}")

    disk_pct = metrics['disk_pct']
    disk_bar_color = RED if disk_pct > 90 else (YELLOW if disk_pct > 75 else GREEN)
    disk_bar = make_progress_bar(disk_pct, width=20, active_color=disk_bar_color)
    print(f"  Disk (/):  [{disk_bar}] {disk_pct:5.1f}% | Used:  {metrics['disk_used']} / {metrics['disk_total']}")

    ping_val = metrics['ping_ms']
    ping_status = color(f"{ping_val:.1f} ms", GREEN) if ping_val >= 0 else color("Offline", RED)
    print(f"  Network:   Ping Latency: {ping_status:<15} | Log Path: {LOG_FILE_PATH}")
    print("-" * 80)

    # 3. Monitored Services
    print(color("[2] CRITICAL SYSTEM SERVICES", BOLD + BLUE))
    
    formatted_services = []
    for name, active, status in services:
        status_color = GREEN if active else RED
        status_text = f"[{status.upper()}]"
        formatted_services.append(f"● {name:<20} {color(status_text, status_color)}")

    # Display services in parallel columns
    for i in range(0, len(formatted_services), 2):
        pair = formatted_services[i:i+2]
        if len(pair) == 2:
            print(f"  {pair[0]:<45} | {pair[1]}")
        else:
            print(f"  {pair[0]}")
    print("-" * 80)

    # 4. Auto-Fix History Log
    print(color("[3] RECENT AUTO-HEALING & HEALTH LOGS", BOLD + BLUE))
    if not recent_logs:
        print("  No issues detected or fixes recorded yet. System is healthy.")
    else:
        for log in recent_logs:
            display_log = log
            if "FIXED" in log:
                display_log = color(log, GREEN)
            elif "WARNING" in log:
                display_log = color(log, YELLOW)
            elif "ERROR" in log or "CRITICAL" in log:
                display_log = color(log, RED)
            print(f"  {display_log}")
    print("-" * 80)

    # 5. Keystroke Helpers
    help_text = color("Press 'q' to Exit | 'c' Clear Disk Space | 'r' Free RAM Cache | 'h' Restart Services", BOLD)
    print(f" {help_text}")
    sys.stdout.write("\033[J")  # Clear remaining old characters below
    sys.stdout.flush()


# =====================================================================
# Main Control Loops
# =====================================================================

def main():
    has_sudo = os.geteuid() == 0

    log_event("Tracker started. Monitoring active.", "INFO")
    
    # Initialize CPU stat timings
    prev_total, prev_idle = get_cpu_times()
    time.sleep(0.5)

    # Dynamic services scan
    monitored_services = detect_services()
    service_failures = {}

    # Initialize timers for periodic background healing checks
    last_disk_check = 0
    last_ping_check = 0
    last_service_check = 0
    last_zombie_check = 0
    
    iteration_count = 0
    metrics = {}

    with NonBlockingKeyboard() as kb:
        sys.stdout.write("\033[2J")  # Complete screen clear at startup
        sys.stdout.flush()

        while True:
            iteration_count += 1
            now_time = time.time()

            # Check keyboard actions
            if kb.kbhit():
                ch = kb.getch()
                if ch == 'q':
                    print("\nExiting System Health Tracker...")
                    break
                elif ch == 'c':
                    # Manual Disk Deep Cleaner
                    log_event("MANUAL: Triggered deep cleaner...", "INFO")
                    cleaner_path = "/home/ctx0an/Desktop/deep_cleaner.py"
                    if os.path.exists(cleaner_path):
                        res = subprocess.run([sys.executable, cleaner_path, "--auto-select", "--yes"], capture_output=True, text=True)
                        match = re.search(r"Successfully freed a total of ([^.]+)", res.stdout)
                        freed_str = match.group(1) if match else "some space"
                        log_event(f"MANUAL: Deep cleaner finished. Freed {freed_str}.", "FIX")
                        last_disk_check = 0  # Trigger immediate disk recalculation
                    else:
                        log_event("MANUAL ERROR: deep_cleaner.py not found in workspace.", "ERROR")
                elif ch == 'r':
                    # Manual RAM Cache clear
                    if has_sudo:
                        log_event("MANUAL: Dropping memory caches...", "INFO")
                        pre_ram = get_ram_usage()
                        try:
                            with open("/proc/sys/vm/drop_caches", "w") as f:
                                f.write("3\n")
                            time.sleep(0.5)
                            post_ram = get_ram_usage()
                            freed = max(0, pre_ram[1] - post_ram[1])
                            log_event(f"MANUAL: Dropped memory caches. Freed {format_size(freed)}.", "FIX")
                        except Exception as e:
                            log_event(f"MANUAL ERROR: Failed to drop caches: {str(e)}", "ERROR")
                    else:
                        log_event("MANUAL WARNING: Sudo privileges required to drop RAM caches.", "WARN")
                elif ch == 'h':
                    # Manual Service Heal Trigger
                    log_event("MANUAL: Triggered services restart check...", "INFO")
                    last_service_check = 0

            # 1. Layout size safety guard
            if not check_terminal_size():
                time.sleep(1)
                continue

            # 2. Extract utilization statistics
            # CPU
            curr_total, curr_idle = get_cpu_times()
            diff_total = curr_total - prev_total
            diff_idle = curr_idle - prev_idle
            cpu_pct = (diff_total - diff_idle) / diff_total * 100 if diff_total > 0 else 0.0
            prev_total, prev_idle = curr_total, curr_idle

            # RAM
            ram_total_b, ram_used_b, ram_pct = get_ram_usage()

            # Disk
            disk = shutil.disk_usage("/")
            disk_pct = (disk.used / disk.total) * 100

            # Temperature
            temp = get_cpu_temp()
            if temp < 65:
                temp_status = "Normal"
            elif temp < 80:
                temp_status = "Warning"
            else:
                temp_status = "Critical"

            # Latency (Every 10 seconds to reduce overhead)
            if now_time - last_ping_check > 10 or 'ping_ms' not in metrics:
                ping_ms = get_ping_latency()
                last_ping_check = now_time
            else:
                ping_ms = metrics.get('ping_ms', 0.0)

            # Package metrics dict
            metrics.update({
                'time': datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                'uptime': get_uptime(),
                'cpu_pct': cpu_pct,
                'cpu_temp': temp,
                'cpu_temp_status': temp_status,
                'ram_pct': ram_pct,
                'ram_total': format_size(ram_total_b),
                'ram_used': format_size(ram_used_b),
                'disk_pct': disk_pct,
                'disk_total': format_size(disk.total),
                'disk_used': format_size(disk.used),
                'ping_ms': ping_ms
            })

            # 3. Service details scan
            services_info = []
            for s in monitored_services:
                active, status = get_service_status(s)
                services_info.append((s, active, status))

            # 4. Redraw dashboard frame
            draw_dashboard(metrics, services_info, recent_events, has_sudo)

            # =================================================================
            # 5. Background Auto-Healing Checks
            # =================================================================

            # A. Service Auto-Restart Checks (Every 4 seconds)
            if now_time - last_service_check > 4:
                for service in monitored_services:
                    active, status = get_service_status(service)
                    if not active:
                        service_failures[service] = service_failures.get(service, 0) + 1
                        if service_failures[service] <= 3:
                            log_event(f"WARNING: Service '{service}' is {status}. Attempting auto-restart (try {service_failures[service]}/3)...", "WARN")
                            ok, _, err = run_cmd(["systemctl", "restart", service], needs_sudo=True)
                            if ok:
                                time.sleep(0.5)
                                now_active, _ = get_service_status(service)
                                if now_active:
                                    log_event(f"FIXED: Service '{service}' successfully restarted.", "FIX")
                                    service_failures[service] = 0
                                else:
                                    log_event(f"ERROR: Service '{service}' remains down after restart command.", "ERROR")
                            else:
                                log_event(f"ERROR: Failed to run restart command for '{service}': {err}", "ERROR")
                        else:
                            if iteration_count % 15 == 0:
                                log_event(f"CRITICAL: Service '{service}' failed restart attempts. Manual intervention required.", "CRITICAL")
                    else:
                        service_failures[service] = 0
                last_service_check = now_time

            # B. Memory Auto-Healing: Critically Low RAM Cache Pruning (Every loop)
            if ram_pct > 92:
                if has_sudo:
                    log_event("WARNING: RAM usage exceeds 92%. Automatically freeing cache memory...", "WARN")
                    pre_ram = get_ram_usage()
                    try:
                        with open("/proc/sys/vm/drop_caches", "w") as f:
                            f.write("3\n")
                        time.sleep(1.0)
                        post_ram = get_ram_usage()
                        freed = max(0, pre_ram[1] - post_ram[1])
                        log_event(f"FIXED: Cache memory dropped. Reclaimed {format_size(freed)} of RAM.", "FIX")
                    except Exception as e:
                        log_event(f"ERROR: Failed to release memory caches: {str(e)}", "ERROR")
                else:
                    if iteration_count % 15 == 0:
                        log_event("WARNING: Low free memory. Run with sudo to enable automatic cache dropping.", "WARN")

            # C. Storage Auto-Healing: Disk Space Reclamation (Every 60 seconds)
            if now_time - last_disk_check > 60:
                if disk_pct > 90:
                    if has_sudo:
                        log_event("WARNING: Root partition usage exceeds 90%. Invoking deep cleaner script...", "WARN")
                        cleaner_path = "/home/ctx0an/Desktop/deep_cleaner.py"
                        if os.path.exists(cleaner_path):
                            res = subprocess.run([sys.executable, cleaner_path, "--auto-select", "--yes"], capture_output=True, text=True)
                            match = re.search(r"Successfully freed a total of ([^.]+)", res.stdout)
                            freed_str = match.group(1) if match else "some space"
                            
                            # Check resulting disk size
                            disk_now = shutil.disk_usage("/")
                            pct_now = (disk_now.used / disk_now.total) * 100
                            log_event(f"FIXED: Deep cleaner completed. Freed {freed_str}. Disk usage at {pct_now:.1f}%.", "FIX")
                        else:
                            log_event("ERROR: deep_cleaner.py script not found. Skipping disk auto-heal.", "ERROR")
                    else:
                        log_event("WARNING: Disk usage exceeds 90%. Sudo privileges required to run automatic deep clean.", "WARN")
                last_disk_check = now_time

            # D. Zombie Process Harvest Check (Every 10 seconds)
            if now_time - last_zombie_check > 10:
                zombies = get_zombie_pids()
                if zombies:
                    log_event(f"WARNING: Found {len(zombies)} defunct/zombie process(es). Harvesting...", "WARN")
                    reaped = 0
                    for zpid in zombies:
                        if reap_zombie(zpid):
                            reaped += 1
                    if reaped > 0:
                        log_event(f"FIXED: Successfully harvested {reaped}/{len(zombies)} zombie processes.", "FIX")
                    else:
                        log_event("WARNING: Failed to harvest zombie processes. Parents might be blocked.", "WARN")
                last_zombie_check = now_time

            time.sleep(2.0)


if __name__ == "__main__":
    main()
