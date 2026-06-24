#!/usr/bin/env python3
"""
⚡ Linux Deep Cleaner ⚡
A portable, safe, and powerful system cleanup tool for Linux distributions.
Written in pure Python with zero external dependencies.
"""

import os
import sys
import shutil
import subprocess
import glob
import re
import math
import time
import stat
import argparse
from datetime import datetime

# ANSI Escape Codes for Rich Terminal Output
USE_COLOR = sys.stdout.isatty()
GREEN = "\033[92m" if USE_COLOR else ""
RED = "\033[91m" if USE_COLOR else ""
YELLOW = "\033[93m" if USE_COLOR else ""
CYAN = "\033[96m" if USE_COLOR else ""
BLUE = "\033[94m" if USE_COLOR else ""
MAGENTA = "\033[95m" if USE_COLOR else ""
BOLD = "\033[1m" if USE_COLOR else ""
RESET = "\033[0m" if USE_COLOR else ""


def color(text, color_code):
    """Helper to apply ANSI color codes if enabled."""
    if USE_COLOR:
        return f"{color_code}{text}{RESET}"
    return text


def format_size(size_bytes):
    """Formats bytes into human-readable data size string (KB, MB, GB, etc.)."""
    if size_bytes == 0:
        return "0 B"
    size_name = ("B", "KB", "MB", "GB", "TB")
    i = int(math.floor(math.log(size_bytes, 1024)))
    p = math.pow(1024, i)
    s = round(size_bytes / p, 2)
    return f"{s} {size_name[i]}"


def parse_size_to_bytes(size_str):
    """Parses a human-readable size string (e.g. '120.5MB', '1.2 GB') to integer bytes."""
    size_str = size_str.strip().upper()
    # Remove 'I' from MiB, GiB, etc.
    size_str = size_str.replace("I", "")
    match = re.match(r"^(\d+(?:\.\d+)?)\s*([KMGTRB]?)", size_str)
    if not match:
        return 0
    val, unit = match.groups()
    val = float(val)
    multiplier = 1
    if unit == "K":
        multiplier = 1024
    elif unit == "M":
        multiplier = 1024 ** 2
    elif unit == "G":
        multiplier = 1024 ** 3
    elif unit == "T":
        multiplier = 1024 ** 4
    return int(val * multiplier)


def get_dir_size(path):
    """Safely calculates the size of a directory or file in bytes, ignoring errors."""
    total = 0
    if not os.path.exists(path):
        return 0
    try:
        if os.path.isfile(path) or os.path.islink(path):
            return os.path.getsize(path)
        for dirpath, _, filenames in os.walk(path):
            for f in filenames:
                fp = os.path.join(dirpath, f)
                if not os.path.islink(fp):
                    try:
                        total += os.path.getsize(fp)
                    except (OSError, FileNotFoundError):
                        pass
    except OSError:
        pass
    return total


def clean_dir_contents(path):
    """Recursively deletes contents of a directory without deleting the directory itself."""
    if not os.path.exists(path):
        return 0
    freed = 0
    try:
        if os.path.isfile(path) or os.path.islink(path):
            freed = os.path.getsize(path)
            os.unlink(path)
            return freed

        for item in os.listdir(path):
            item_path = os.path.join(path, item)
            try:
                if os.path.isfile(item_path) or os.path.islink(item_path):
                    freed += os.path.getsize(item_path)
                    os.unlink(item_path)
                elif os.path.isdir(item_path):
                    dir_sz = get_dir_size(item_path)
                    shutil.rmtree(item_path)
                    freed += dir_sz
            except OSError:
                pass
    except OSError:
        pass
    return freed


def has_cmd(cmd):
    """Checks if a command is available on the system path."""
    return shutil.which(cmd) is not None


def run_cmd(cmd, needs_sudo=False):
    """Runs a system command, prefixing with sudo if required and user is not root."""
    if needs_sudo and os.geteuid() != 0:
        cmd = ["sudo"] + cmd
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        return res.returncode == 0, res.stdout, res.stderr
    except Exception as e:
        return False, "", str(e)


def get_journal_size():
    """Retrieves systemd journal log disk usage without prompting for sudo password."""
    # Check physical folder if accessible
    path = "/var/log/journal"
    if os.path.exists(path):
        try:
            return get_dir_size(path)
        except OSError:
            pass
    # Otherwise run journalctl --disk-usage (fails fast if no permission, rather than hanging)
    try:
        res = subprocess.run(["journalctl", "--disk-usage"], capture_output=True, text=True, timeout=2)
        if res.returncode == 0:
            match = re.search(r"take up (\d+(?:\.\d+)?\s*[BKMGT]i?B?)", res.stdout, re.IGNORECASE)
            if match:
                return parse_size_to_bytes(match.group(1))
    except Exception:
        pass
    return 0


def get_docker_reclaimable_size():
    """Parses docker system df output to sum reclaimable data sizes."""
    try:
        res = subprocess.run(["docker", "system", "df"], capture_output=True, text=True, timeout=3)
        if res.returncode != 0:
            return 0
        lines = res.stdout.strip().split("\n")
        total_reclaimable = 0
        for line in lines[1:]:  # Skip headers
            parts = line.split()
            if len(parts) >= 5:
                # Column 5 (index 4) contains reclaimable size
                reclaim_str = parts[4]
                reclaim_str = re.sub(r"\(.*\)", "", reclaim_str)  # Remove percentages e.g. (50%)
                total_reclaimable += parse_size_to_bytes(reclaim_str)
        return total_reclaimable
    except Exception:
        return 0


# =====================================================================
# Cleaner Module Definitions
# =====================================================================

class CleanerModule:
    def __init__(self, key, name, description, is_system=False):
        self.key = key
        self.name = name
        self.description = description
        self.is_system = is_system
        self.size_bytes = 0
        self.is_available = True

    def scan(self):
        """Scans the system to find the size of files that can be cleaned. Sets self.size_bytes."""
        raise NotImplementedError

    def clean(self, dry_run=False):
        """Performs cleaning. Returns (success_bool, freed_bytes, message)."""
        raise NotImplementedError


class TrashModule(CleanerModule):
    def __init__(self):
        super().__init__("trash", "User Trash Bin", "Files and folders in your system trash bin", is_system=False)
        self.paths = [os.path.expanduser("~/.local/share/Trash")]

    def scan(self):
        self.size_bytes = 0
        for p in self.paths:
            self.size_bytes += get_dir_size(os.path.join(p, "files"))
            self.size_bytes += get_dir_size(os.path.join(p, "info"))
        return self.size_bytes

    def clean(self, dry_run=False):
        if dry_run:
            return True, self.size_bytes, "Would empty trash directories"
        freed = 0
        for p in self.paths:
            freed += clean_dir_contents(os.path.join(p, "files"))
            freed += clean_dir_contents(os.path.join(p, "info"))
        return True, freed, "Trash bin emptied successfully"


class ThumbnailsModule(CleanerModule):
    def __init__(self):
        super().__init__("thumbnails", "Thumbnail Cache", "System-generated image previews and thumbnails", is_system=False)
        self.path = os.path.expanduser("~/.cache/thumbnails")

    def scan(self):
        self.size_bytes = get_dir_size(self.path)
        return self.size_bytes

    def clean(self, dry_run=False):
        if dry_run:
            return True, self.size_bytes, "Would empty thumbnail cache"
        freed = clean_dir_contents(self.path)
        return True, freed, "Thumbnail cache cleaned successfully"


class BrowserCacheModule(CleanerModule):
    def __init__(self):
        super().__init__("browsers", "Browser Caches", "Transient caches from Chrome, Chrome Beta, Brave, Edge, and Firefox", is_system=False)
        self.targets = []

    def scan(self):
        home = os.path.expanduser("~")
        self.targets = []

        # Chrome
        chrome = os.path.join(home, ".cache/google-chrome")
        if os.path.exists(chrome):
            self.targets.append(("Chrome", chrome))

        # Chrome Beta
        chrome_beta = os.path.join(home, ".cache/google-chrome-beta")
        if os.path.exists(chrome_beta):
            self.targets.append(("Chrome Beta", chrome_beta))

        # Brave
        brave = os.path.join(home, ".cache/BraveSoftware/Brave-Browser")
        if os.path.exists(brave):
            self.targets.append(("Brave", brave))

        # Edge
        edge = os.path.join(home, ".cache/microsoft-edge")
        if os.path.exists(edge):
            self.targets.append(("Edge", edge))
        edge_beta = os.path.join(home, ".cache/microsoft-edge-beta")
        if os.path.exists(edge_beta):
            self.targets.append(("Edge Beta", edge_beta))

        # Firefox (scan profiles dynamically)
        ff_dir = os.path.join(home, ".mozilla/firefox")
        if os.path.exists(ff_dir):
            for root, dirs, _ in os.walk(ff_dir):
                for d in dirs:
                    if d in ("cache2", "startupCache"):
                        self.targets.append(("Firefox", os.path.join(root, d)))

        self.size_bytes = 0
        for _, path in self.targets:
            self.size_bytes += get_dir_size(path)
        return self.size_bytes

    def clean(self, dry_run=False):
        if dry_run:
            return True, self.size_bytes, f"Would clean cache for {len(self.targets)} browser directories"
        freed = 0
        for _, path in self.targets:
            freed += clean_dir_contents(path)
        return True, freed, f"Cleaned caches for {len(self.targets)} browser directories"


class DevCacheModule(CleanerModule):
    def __init__(self):
        super().__init__("dev_caches", "Developer Caches", "Download and package caches (Pip, Npm, Cargo registry)", is_system=False)
        self.paths = []

    def scan(self):
        home = os.path.expanduser("~")
        self.paths = []

        # Pip Cache
        pip_path = os.path.join(home, ".cache/pip")
        if os.path.exists(pip_path):
            self.paths.append(("Pip", pip_path))

        # Npm Cache
        npm_path = os.path.join(home, ".npm/_cacache")
        if os.path.exists(npm_path):
            self.paths.append(("Npm", npm_path))

        # Cargo (Rust) Registry Cache
        cargo_cache = os.path.join(home, ".cargo/registry/cache")
        if os.path.exists(cargo_cache):
            self.paths.append(("Cargo Registry", cargo_cache))
        cargo_src = os.path.join(home, ".cargo/registry/src")
        if os.path.exists(cargo_src):
            self.paths.append(("Cargo Src", cargo_src))
        cargo_git = os.path.join(home, ".cargo/git/db")
        if os.path.exists(cargo_git):
            self.paths.append(("Cargo Git DB", cargo_git))

        self.size_bytes = 0
        for _, path in self.paths:
            self.size_bytes += get_dir_size(path)
        return self.size_bytes

    def clean(self, dry_run=False):
        if dry_run:
            return True, self.size_bytes, f"Would clean {len(self.paths)} developer caches"
        freed = 0
        for _, path in self.paths:
            freed += clean_dir_contents(path)
        return True, freed, f"Cleaned {len(self.paths)} developer caches"


class PackageCacheModule(CleanerModule):
    def __init__(self):
        super().__init__("packages", "Package Manager Cache", "System package archives and unused dependencies (Apt/Dnf/Pacman)", is_system=True)
        self.pm_type = None
        self.cache_dirs = []

    def _detect_pm(self):
        if has_cmd("apt-get"):
            self.pm_type = "apt"
            self.cache_dirs = ["/var/cache/apt/archives"]
        elif has_cmd("dnf"):
            self.pm_type = "dnf"
            self.cache_dirs = ["/var/cache/dnf"]
        elif has_cmd("pacman"):
            self.pm_type = "pacman"
            self.cache_dirs = ["/var/cache/pacman/pkg"]
        else:
            self.pm_type = None
            self.is_available = False

    def scan(self):
        self._detect_pm()
        if not self.is_available:
            self.size_bytes = 0
            return 0

        self.size_bytes = 0
        for d in self.cache_dirs:
            if os.path.exists(d):
                self.size_bytes += get_dir_size(d)
        return self.size_bytes

    def clean(self, dry_run=False):
        if not self.is_available:
            return False, 0, "No supported package manager detected"

        if dry_run:
            return True, self.size_bytes, f"Would clean {self.pm_type.upper()} package caches and autoremove"

        pre_size = self.size_bytes
        success = False
        msg = ""

        if self.pm_type == "apt":
            ok1, _, err1 = run_cmd(["apt-get", "clean"], needs_sudo=True)
            ok2, _, err2 = run_cmd(["apt-get", "autoremove", "-y"], needs_sudo=True)
            success = ok1 and ok2
            msg = "Ran 'apt-get clean' and 'apt-get autoremove'" if success else f"Error: {err1 or err2}"
        elif self.pm_type == "dnf":
            ok1, _, err1 = run_cmd(["dnf", "clean", "all"], needs_sudo=True)
            ok2, _, err2 = run_cmd(["dnf", "autoremove", "-y"], needs_sudo=True)
            success = ok1 and ok2
            msg = "Ran 'dnf clean all' and 'dnf autoremove'" if success else f"Error: {err1 or err2}"
        elif self.pm_type == "pacman":
            ok1, _, err1 = run_cmd(["pacman", "-Sc", "--noconfirm"], needs_sudo=True)
            success = ok1
            msg = "Ran 'pacman -Sc'" if success else f"Error: {err1}"

        # Recalculate package cache sizes
        post_size = 0
        for d in self.cache_dirs:
            if os.path.exists(d):
                post_size += get_dir_size(d)
        actual_freed = max(0, pre_size - post_size)

        return success, actual_freed, msg


class SystemJournalModule(CleanerModule):
    def __init__(self):
        super().__init__("journal", "Systemd Journal Logs", "System logs managed by systemd-journald (vacuums down to 3 days)", is_system=True)

    def scan(self):
        self.size_bytes = get_journal_size()
        return self.size_bytes

    def clean(self, dry_run=False):
        if dry_run:
            return True, self.size_bytes, "Would run 'journalctl --vacuum-time=3d'"

        pre_size = get_journal_size()
        success, out, err = run_cmd(["journalctl", "--vacuum-time=3d"], needs_sudo=True)
        if not success:
            return False, 0, f"Error: {err}"

        post_size = get_journal_size()
        freed = max(0, pre_size - post_size)

        # Parse output for extra precision
        match = re.search(r"freed (\d+(?:\.\d+)?\s*[BKMGT]i?B?)", out, re.IGNORECASE)
        if match:
            parsed_freed = parse_size_to_bytes(match.group(1))
            if parsed_freed > freed:
                freed = parsed_freed

        return True, freed, "Systemd journal logs vacuumed to 3 days"


class RotatedLogsModule(CleanerModule):
    def __init__(self):
        super().__init__("rotated_logs", "Rotated Log Files", "Archived/rotated system log files in /var/log (*.gz, *.1, *.old)", is_system=True)
        self.log_files = []

    def scan(self):
        self.log_files = []
        self.size_bytes = 0
        if not os.path.exists("/var/log"):
            return 0

        try:
            for root, _, files in os.walk("/var/log"):
                for f in files:
                    fp = os.path.join(root, f)
                    # Detect rotated logs ending with .gz, .1, .old, .log.1, etc.
                    if f.endswith(".gz") or f.endswith(".old") or re.search(r"\.\d+$", f) or re.search(r"\.\d+\.gz$", f):
                        try:
                            if not os.path.islink(fp):
                                self.size_bytes += os.path.getsize(fp)
                                self.log_files.append(fp)
                        except OSError:
                            pass
        except OSError:
            pass
        return self.size_bytes

    def clean(self, dry_run=False):
        if dry_run:
            return True, self.size_bytes, f"Would delete {len(self.log_files)} rotated log files"

        if not self.log_files:
            return True, 0, "No rotated log files to clean"

        user_deleted_bytes = 0
        failed_files = []

        # Try to delete files directly with python permissions
        for fp in self.log_files:
            try:
                sz = os.path.getsize(fp)
                os.unlink(fp)
                user_deleted_bytes += sz
            except PermissionError:
                failed_files.append(fp)
            except OSError:
                pass

        # Escalated deletion for permission-denied logs
        sudo_deleted_bytes = 0
        if failed_files:
            batch_size = 100
            for i in range(0, len(failed_files), batch_size):
                batch = failed_files[i:i + batch_size]
                batch_sz = 0
                for f in batch:
                    try:
                        batch_sz += os.path.getsize(f)
                    except OSError:
                        pass
                ok, _, _ = run_cmd(["rm", "-f"] + batch, needs_sudo=True)
                if ok:
                    sudo_deleted_bytes += batch_sz

        total_freed = user_deleted_bytes + sudo_deleted_bytes
        return True, total_freed, f"Deleted {len(self.log_files) - len(failed_files) + (len(failed_files) if sudo_deleted_bytes > 0 else 0)} rotated log files"


class CrashReportsModule(CleanerModule):
    def __init__(self):
        super().__init__("crash_reports", "System Crash Reports", "Core dumps and crash logs in /var/crash", is_system=True)
        self.path = "/var/crash"

    def scan(self):
        self.size_bytes = get_dir_size(self.path)
        return self.size_bytes

    def clean(self, dry_run=False):
        if dry_run:
            return True, self.size_bytes, "Would empty crash report directory"

        if self.size_bytes == 0 or not os.path.exists(self.path) or not os.listdir(self.path):
            return True, 0, "No crash reports found"

        freed = 0
        try:
            freed = clean_dir_contents(self.path)
        except PermissionError:
            # Re-try using sudo
            ok, _, _ = run_cmd(["sh", "-c", f"rm -rf {self.path}/*"], needs_sudo=True)
            if ok:
                freed = self.size_bytes

        return True, freed, "Crash reports cleared"


class FlatpakModule(CleanerModule):
    def __init__(self):
        super().__init__("flatpak", "Flatpak Unused Runtimes", "Unused flatpak package runtimes and configurations", is_system=False)

    def scan(self):
        if not has_cmd("flatpak"):
            self.is_available = False
            self.size_bytes = 0
            return 0

        try:
            # Query flatpak for unused runtimes
            res = subprocess.run(["flatpak", "uninstall", "--unused"], input="n\n", capture_output=True, text=True, timeout=5)
            lines = res.stdout.strip().split("\n")
            packages = []
            collecting = False
            for line in lines:
                if "ID" in line and "Branch" in line:
                    collecting = True
                    continue
                if collecting and line.strip() and not line.startswith("Proceed"):
                    packages.append(line)

            if packages:
                # Estimate package sizes (roughly 150MB each for runtimes)
                self.size_bytes = len(packages) * 150 * 1024 * 1024
            else:
                self.size_bytes = 0
        except Exception:
            self.size_bytes = 0

        return self.size_bytes

    def clean(self, dry_run=False):
        if not has_cmd("flatpak"):
            return False, 0, "Flatpak not found"

        if dry_run:
            return True, self.size_bytes, "Would run 'flatpak uninstall --unused -y'"

        # Attempt to run flatpak as user first, fallback to sudo
        ok, _, err = run_cmd(["flatpak", "uninstall", "--unused", "-y"], needs_sudo=False)
        if not ok:
            ok, _, err = run_cmd(["flatpak", "uninstall", "--unused", "-y"], needs_sudo=True)

        if ok:
            return True, self.size_bytes, "Flatpak unused runtimes uninstalled successfully"
        return False, 0, f"Error: {err}"


class DockerModule(CleanerModule):
    def __init__(self):
        super().__init__("docker", "Docker Unused Cache", "Docker dangling images, stopped containers, build caches", is_system=True)

    def scan(self):
        if not has_cmd("docker"):
            self.is_available = False
            self.size_bytes = 0
            return 0

        self.size_bytes = get_docker_reclaimable_size()
        return self.size_bytes

    def clean(self, dry_run=False):
        if not has_cmd("docker"):
            return False, 0, "Docker not found"

        if dry_run:
            return True, self.size_bytes, "Would prune docker system and builder cache"

        # Check if running docker commands requires sudo privileges
        needs_sudo = False
        res = subprocess.run(["docker", "info"], capture_output=True, timeout=2)
        if res.returncode != 0:
            needs_sudo = True

        ok1, _, err1 = run_cmd(["docker", "system", "prune", "-f"], needs_sudo=needs_sudo)
        ok2, _, err2 = run_cmd(["docker", "builder", "prune", "-f"], needs_sudo=needs_sudo)

        if ok1 or ok2:
            return True, self.size_bytes, "Pruned unused Docker containers, networks, dangling images, and builder caches"
        return False, 0, f"Error: {err1 or err2}"


class TempFilesModule(CleanerModule):
    def __init__(self):
        super().__init__("temp_files", "Old Temporary Files", "Unaccessed files in /tmp and /var/tmp older than 3 days", is_system=True)
        self.old_files = []

    def scan(self):
        self.size_bytes = 0
        self.old_files = []
        now = time.time()
        max_age_seconds = 3 * 86400  # 3 days

        for base_path in ["/tmp", "/var/tmp"]:
            if not os.path.exists(base_path):
                continue
            try:
                for root, _, files in os.walk(base_path):
                    for f in files:
                        fp = os.path.join(root, f)
                        # Skip system socket connections, windows/lock files to prevent disruption
                        if f.endswith(".lock") or f.startswith(".X11-unix") or f.startswith(".ICE-unix"):
                            continue
                        try:
                            file_stat = os.stat(fp)
                            if stat.S_ISSOCK(file_stat.st_mode) or stat.S_ISDIR(file_stat.st_mode):
                                continue

                            age = now - file_stat.st_atime
                            if age > max_age_seconds:
                                self.size_bytes += file_stat.st_size
                                self.old_files.append(fp)
                        except OSError:
                            pass
            except OSError:
                pass
        return self.size_bytes

    def clean(self, dry_run=False):
        if dry_run:
            return True, self.size_bytes, f"Would delete {len(self.old_files)} temporary files"

        if not self.old_files:
            return True, 0, "No old temporary files found"

        user_deleted_bytes = 0
        failed_files = []

        for fp in self.old_files:
            try:
                sz = os.path.getsize(fp)
                os.unlink(fp)
                user_deleted_bytes += sz
            except PermissionError:
                failed_files.append(fp)
            except OSError:
                pass

        sudo_deleted_bytes = 0
        if failed_files:
            batch_size = 100
            for i in range(0, len(failed_files), batch_size):
                batch = failed_files[i:i + batch_size]
                batch_sz = 0
                for f in batch:
                    try:
                        batch_sz += os.path.getsize(f)
                    except OSError:
                        pass
                ok, _, _ = run_cmd(["rm", "-f"] + batch, needs_sudo=True)
                if ok:
                    sudo_deleted_bytes += batch_sz

        total_freed = user_deleted_bytes + sudo_deleted_bytes
        return True, total_freed, f"Deleted {len(self.old_files) - len(failed_files) + (len(failed_files) if sudo_deleted_bytes > 0 else 0)} old temporary files"


# =====================================================================
# Main CLI Workflow
# =====================================================================

def main():
    parser = argparse.ArgumentParser(description="⚡ Deep Cleaner: Safely scan and clean up system storage on Linux. ⚡")
    parser.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompt (auto-approve).")
    parser.add_argument("--dry-run", action="store_true", help="Perform simulation scan and describe changes without deletion.")
    parser.add_argument("--user-only", action="store_true", help="Only target user caches and trash bin (never requires root).")
    parser.add_argument("--system-only", action="store_true", help="Only target system directories (apt cache, logs, journal).")
    parser.add_argument("--no-color", action="store_true", help="Disable colored terminal output.")
    parser.add_argument("--auto-select", action="store_true", help="Automatically select and clean all modules containing data.")
    args = parser.parse_args()

    # Configure Color Outputs
    global USE_COLOR, GREEN, RED, YELLOW, CYAN, BLUE, MAGENTA, BOLD, RESET
    if args.no_color or not sys.stdout.isatty():
        USE_COLOR = False
        GREEN = RED = YELLOW = CYAN = BLUE = MAGENTA = BOLD = RESET = ""

    # Banner printout
    print(color("\n⚡ Linux Deep Cleaner ⚡", BOLD + CYAN))
    print(f"Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    try:
        current_user = os.getlogin()
    except Exception:
        current_user = pwd.getpwuid(os.getuid()).pw_name if 'pwd' in globals() else "user"
    privilege_str = "Root / Sudo privileges available" if os.geteuid() == 0 else "User space (limited system cleaning)"
    print(f"User: {color(current_user, BOLD)} | Privilege: {color(privilege_str, YELLOW)}")
    print("-" * 80)

    # Initialize Modules
    modules = [
        TrashModule(),
        ThumbnailsModule(),
        BrowserCacheModule(),
        DevCacheModule(),
        PackageCacheModule(),
        SystemJournalModule(),
        RotatedLogsModule(),
        CrashReportsModule(),
        FlatpakModule(),
        DockerModule(),
        TempFilesModule(),
    ]

    # Filter target scopes
    if args.user_only:
        modules = [m for m in modules if not m.is_system]
        print(color("Info: User space scope active (system targets excluded).", BLUE))
    elif args.system_only:
        modules = [m for m in modules if m.is_system]
        print(color("Info: System space scope active (user targets excluded).", RED))

    # Scanning phase
    print(color("\nScanning system targets for cleanable storage...", YELLOW))
    active_modules = []
    for m in modules:
        print(f"  Scanning: {m.name:30} ... ", end="", flush=True)
        try:
            m.scan()
            if m.is_available:
                size_str = format_size(m.size_bytes)
                sz_color = GREEN if m.size_bytes > 0 else RESET
                print(color(size_str, sz_color))
                active_modules.append(m)
            else:
                print(color("Not detected (skipped)", RESET))
        except Exception as e:
            print(color(f"Error ({str(e)})", RED))

    if not active_modules:
        print(color("\nNo cleanable targets detected or available in this scope.", YELLOW))
        return

    # Print summary table
    print("\n" + "-" * 80)
    print(f"{'ID':<4} | {'Target Name':<30} | {'Est. Size':<12} | {'Level':<8} | {'Description':<20}")
    print("-" * 80)
    for idx, m in enumerate(active_modules, 1):
        level = "System" if m.is_system else "User"
        level_color = RED if m.is_system else BLUE
        size_str = format_size(m.size_bytes)
        size_color = GREEN if m.size_bytes > 0 else RESET
        print(f"{idx:<4} | {color(m.name, BOLD):<30} | {color(size_str, size_color):<12} | {color(level, level_color):<8} | {m.description}")
    print("-" * 80)

    # Clean Selection
    selected_modules = []
    if args.auto_select or (args.yes and not sys.stdin.isatty()):
        selected_modules = [m for m in active_modules if m.size_bytes > 0]
        if not selected_modules:
            print(color("All targets are already clean. Nothing to do.", GREEN))
            return
    else:
        while True:
            try:
                prompt_text = (
                    "Select targets to clean (comma-separated IDs e.g. '1,3,4'), " +
                    color("'all'", BOLD + CYAN) + ", " +
                    color("'user'", BOLD + BLUE) + " for user targets, " +
                    color("'system'", BOLD + RED) + " for system targets, or " +
                    color("'q'", BOLD + YELLOW) + " to quit: "
                )
                choice = input(prompt_text).strip().lower()
            except (KeyboardInterrupt, EOFError):
                print("\nOperation cancelled.")
                return

            if choice == 'q':
                print("Exited.")
                return
            elif choice == 'all':
                selected_modules = active_modules
                break
            elif choice == 'user':
                selected_modules = [m for m in active_modules if not m.is_system]
                break
            elif choice == 'system':
                selected_modules = [m for m in active_modules if m.is_system]
                break
            else:
                parts = [p.strip() for p in choice.split(",") if p.strip()]
                valid = True
                temp_selection = []
                for p in parts:
                    try:
                        sel_idx = int(p)
                        if 1 <= sel_idx <= len(active_modules):
                            temp_selection.append(active_modules[sel_idx - 1])
                        else:
                            print(color(f"Error: Target ID '{sel_idx}' is out of range.", RED))
                            valid = False
                            break
                    except ValueError:
                        print(color(f"Error: '{p}' is not a valid ID.", RED))
                        valid = False
                        break
                if valid and temp_selection:
                    selected_modules = temp_selection
                    break
                elif not temp_selection:
                    print(color("Invalid selection. Try again.", RED))

    # Confirmation
    total_est_freed = sum(m.size_bytes for m in selected_modules)
    print("\nSelected Targets for Cleaning:")
    for m in selected_modules:
        level_str = "System" if m.is_system else "User"
        print(f"  • {color(m.name, BOLD)} ({format_size(m.size_bytes)}) [{level_str}]")
    print(f"Total space to be cleared: {color(format_size(total_est_freed), BOLD + GREEN)}")

    if args.dry_run:
        print(color("\n[DRY RUN] Simulation mode active. No changes will be written.", YELLOW))

    if not args.yes and not args.dry_run:
        try:
            confirm = input(color("\nAre you sure you want to proceed with the cleaning? (y/N): ", BOLD + YELLOW)).strip().lower()
            if confirm not in ('y', 'yes'):
                print(color("Cleanup cancelled. No files were deleted.", YELLOW))
                return
        except (KeyboardInterrupt, EOFError):
            print("\nCleanup cancelled. No files were deleted.")
            return

    # Cleaning Phase
    print("\n" + color("Starting cleanup process...", BOLD + CYAN))
    total_freed = 0
    failures = 0

    for m in selected_modules:
        print(f"  Cleaning: {m.name:30} ... ", end="", flush=True)
        try:
            success, freed, msg = m.clean(dry_run=args.dry_run)
            if success:
                total_freed += freed
                freed_str = f"Done (Freed {format_size(freed)})"
                print(color(freed_str, GREEN) + f" - {msg}")
            else:
                failures += 1
                print(color("Failed", RED) + f" - {msg}")
        except Exception as e:
            failures += 1
            print(color("Failed with exception", RED) + f" - {str(e)}")

    print("-" * 80)
    action_verb = "Would free" if args.dry_run else "Successfully freed"
    print(color(f"Cleanup finished! {action_verb} a total of {format_size(total_freed)}.", BOLD + GREEN))

    if failures > 0:
        print(color(f"Warning: {failures} module(s) encountered issues during cleanup.", YELLOW))
        if os.geteuid() != 0:
            print(color("Hint: Running this script with 'sudo' allows system package manager, logs, and docker cache to be cleaned completely.", MAGENTA))


if __name__ == "__main__":
    main()
