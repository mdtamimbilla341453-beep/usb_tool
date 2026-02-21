#!/usr/bin/env python3
"""
USB Formatter & ISO Writer for Linux
Requires: root privileges (run with sudo)
Dependencies: Standard library only (uses: dd, mkfs, lsblk, wipefs, sfdisk, fdisk)
"""

import os
import sys
import subprocess
import json
import shutil
import time
import threading


# ─────────────────────────── ANSI Colors ───────────────────────────
RED    = "\033[91m"
GREEN  = "\033[92m"
YELLOW = "\033[93m"
BLUE   = "\033[94m"
CYAN   = "\033[96m"
BOLD   = "\033[1m"
RESET  = "\033[0m"

def c(color, text): return f"{color}{text}{RESET}"
def header(text):   print(f"\n{BOLD}{CYAN}{'─'*52}\n  {text}\n{'─'*52}{RESET}")
def success(text):  print(f"{GREEN}✔  {text}{RESET}")
def error(text):    print(f"{RED}✘  {text}{RESET}")
def warn(text):     print(f"{YELLOW}⚠  {text}{RESET}")
def info(text):     print(f"{BLUE}ℹ  {text}{RESET}")


# ─────────────────────────── Privilege Check ───────────────────────
def check_root():
    if os.geteuid() != 0:
        error("This tool requires root privileges.")
        print(f"  Run: {c(BOLD, 'sudo python3 usb_tool.py')}")
        sys.exit(1)


# ─────────────────────────── List USB Drives ───────────────────────
def list_usb_drives():
    try:
        result = subprocess.run(
            ["lsblk", "-J", "-o", "NAME,SIZE,TYPE,TRAN,VENDOR,MODEL,MOUNTPOINT,RM"],
            capture_output=True, text=True, check=True
        )
        data = json.loads(result.stdout)
        drives = []
        for dev in data.get("blockdevices", []):
            if dev.get("type") == "disk" and dev.get("rm") in [True, "1", 1]:
                drives.append({
                    "name":   dev["name"],
                    "path":   f"/dev/{dev['name']}",
                    "size":   dev.get("size", "?"),
                    "vendor": (dev.get("vendor") or "").strip(),
                    "model":  (dev.get("model")  or "").strip(),
                })
        return drives
    except Exception as e:
        error(f"Could not list drives: {e}")
        return []


def print_drives(drives):
    if not drives:
        warn("No removable drives detected. Insert a USB drive and try again.")
        return
    print(f"\n  {'#':<4} {'Device':<12} {'Size':<8} {'Vendor/Model'}")
    print(f"  {'─'*50}")
    for i, d in enumerate(drives):
        label = f"{d['vendor']} {d['model']}".strip() or "Unknown"
        print(f"  {c(CYAN, str(i+1)):<12} {d['path']:<12} {d['size']:<8} {label}")


def select_drive():
    drives = list_usb_drives()
    print_drives(drives)
    if not drives:
        return None
    while True:
        try:
            choice = input(f"\n{BOLD}Select drive number (or 'q' to quit): {RESET}").strip()
            if choice.lower() == 'q':
                return None
            idx = int(choice) - 1
            if 0 <= idx < len(drives):
                return drives[idx]
            warn("Invalid selection.")
        except ValueError:
            warn("Enter a number.")


# ─────────────────────────── Safety Confirmation ───────────────────
def confirm_destructive(drive, action):
    warn(f"ALL DATA on {drive['path']} ({drive['size']}) will be PERMANENTLY DESTROYED!")
    confirm = input(f"  Type {c(RED, drive['path'])} to confirm {action}: ").strip()
    return confirm == drive["path"]


# ─────────────────────────── Progress Spinner ──────────────────────
class Spinner:
    def __init__(self, message):
        self.message = message
        self._stop   = threading.Event()
        self._thread = threading.Thread(target=self._spin, daemon=True)

    def _spin(self):
        chars = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
        i = 0
        while not self._stop.is_set():
            print(f"\r{CYAN}{chars[i % len(chars)]}{RESET}  {self.message}", end="", flush=True)
            time.sleep(0.1)
            i += 1
        print("\r" + " " * (len(self.message) + 6), end="\r")

    def start(self): self._thread.start()
    def stop(self):  self._stop.set(); self._thread.join()


# ─────────────────────────── Unmount Drive ─────────────────────────
def unmount_drive(drive_path):
    result = subprocess.run(
        ["lsblk", "-ln", "-o", "NAME,MOUNTPOINT", drive_path],
        capture_output=True, text=True
    )
    for line in result.stdout.strip().split("\n"):
        parts = line.split()
        if len(parts) >= 2 and parts[1]:
            info(f"Unmounting {parts[1]} ...")
            subprocess.run(["umount", "-l", parts[1]], capture_output=True)
    time.sleep(1)


# ─────────────────────────── Reliable Partition Creator ────────────
def create_single_partition(dev_path):
    """
    Wipe device and create one primary MBR partition using sfdisk.
    Returns partition path (e.g. /dev/sdb1) or None on failure.
    """
    # Step 1: Wipe all signatures
    subprocess.run(["wipefs", "-a", "--force", dev_path], capture_output=True)
    # Zero out the first 2MB to clear any leftover partition data
    subprocess.run(
        ["dd", "if=/dev/zero", f"of={dev_path}", "bs=512", "count=4096", "conv=notrunc"],
        capture_output=True
    )
    time.sleep(1)

    # Step 2: Create MBR partition table with one partition via sfdisk
    # ",,," = default start, default end (full disk), default type, no bootable flag
    sfdisk_input = "label: dos\n,,0b,*\n"  # type 0b = FAT32, bootable
    result = subprocess.run(
        ["sfdisk", "--no-reread", "-W", "always", dev_path],
        input=sfdisk_input, capture_output=True, text=True
    )
    if result.returncode != 0:
        # Fallback: try without type hint
        sfdisk_input2 = "label: dos\n,,,*\n"
        subprocess.run(
            ["sfdisk", "--no-reread", dev_path],
            input=sfdisk_input2, capture_output=True, text=True
        )

    # Step 3: Force kernel to re-read partition table
    subprocess.run(["partprobe",     dev_path],           capture_output=True)
    subprocess.run(["udevadm", "trigger"],                capture_output=True)
    subprocess.run(["udevadm", "settle", "--timeout=10"], capture_output=True)

    # Step 4: Determine partition node name
    part = dev_path + ("p1" if dev_path[-1].isdigit() else "1")

    # Step 5: Wait up to 20 seconds
    for i in range(20):
        if os.path.exists(part):
            info(f"Partition ready: {part}")
            return part
        if i == 8:
            subprocess.run(["blockdev", "--rereadpt", dev_path], capture_output=True)
            subprocess.run(["udevadm", "settle", "--timeout=5"], capture_output=True)
        time.sleep(1)

    return None   # Failed


# ─────────────────────────── FORMAT USB ────────────────────────────
FS_OPTIONS = {
    "1": ("FAT32",  "vfat",  ["-F", "32"]),
    "2": ("exFAT",  "exfat", []),
    "3": ("NTFS",   "ntfs",  ["-f"]),
    "4": ("ext4",   "ext4",  ["-F"]),
    "5": ("ext3",   "ext3",  ["-F"]),
}

def format_usb(drive):
    header("FORMAT USB DRIVE")
    print(f"\n  Filesystem options:")
    for k, (label, _, _) in FS_OPTIONS.items():
        print(f"    {c(CYAN, k)}) {label}")

    fs_choice = input(f"\n{BOLD}Select filesystem: {RESET}").strip()
    if fs_choice not in FS_OPTIONS:
        error("Invalid choice."); return

    fs_label, fs_type, fs_flags = FS_OPTIONS[fs_choice]
    label = input(f"{BOLD}Volume label (optional, Enter to skip): {RESET}").strip()

    mkfs_tool = f"mkfs.{fs_type}"
    if not shutil.which(mkfs_tool):
        error(f"{mkfs_tool} not found.")
        if fs_type == "exfat": info("Install: sudo apt install exfatprogs")
        if fs_type == "ntfs":  info("Install: sudo apt install ntfs-3g")
        return

    if not confirm_destructive(drive, "FORMAT"):
        info("Cancelled."); return

    unmount_drive(drive["path"])

    spinner = Spinner("Creating partition table...")
    spinner.start()
    part = create_single_partition(drive["path"])
    spinner.stop()

    if not part:
        error(f"Could not create partition on {drive['path']}.")
        error("Unplug the USB, replug it, and try again.")
        return

    cmd = [mkfs_tool] + fs_flags
    if label:
        if fs_type == "vfat":   cmd += ["-n", label.upper()[:11]]
        elif fs_type == "ntfs": cmd += ["-L", label]
        else:                   cmd += ["-L", label[:16]]
    cmd.append(part)

    spinner = Spinner(f"Formatting {part} as {fs_label}...")
    spinner.start()
    result = subprocess.run(cmd, capture_output=True, text=True)
    spinner.stop()

    if result.returncode == 0:
        success(f"Drive formatted as {fs_label}" + (f"  [{label}]" if label else ""))
    else:
        error("Formatting failed.")
        print(result.stderr)


# ─────────────────────────── WRITE ISO ─────────────────────────────
ISO_FS_OPTIONS = {
    "1": ("FAT32  — Windows/Linux bootable (Recommended)", "vfat",  ["-F", "32"]),
    "2": ("NTFS   — Windows ISO / files >4 GB",           "ntfs",  ["-f"]),
    "3": ("exFAT  — Universal large file support",        "exfat", []),
    "4": ("ext4   — Linux only",                          "ext4",  ["-F"]),
}

def _dd_write(iso_path, target, iso_size):
    info("Writing ISO (DD mode)... This may take several minutes.")
    print(f"  {c(YELLOW, 'Do not remove the drive until complete.')}\n")
    start = time.time()
    result = subprocess.run(
        ["dd", f"if={iso_path}", f"of={target}", "bs=4M", "conv=fsync", "status=progress"]
    )
    elapsed = time.time() - start
    if result.returncode == 0:
        subprocess.run(["sync"])
        speed = iso_size / elapsed / 1024**2
        success(f"ISO written in {elapsed:.0f}s  (~{speed:.1f} MB/s)")
        info("Safe to remove the drive.")
    else:
        error("DD write failed.")


def _format_copy_write(iso_path, drive):
    print(f"\n  Select target filesystem for USB:")
    for k, (label, _, _) in ISO_FS_OPTIONS.items():
        print(f"    {c(CYAN, k)}) {label}")

    fs_choice = input(f"\n{BOLD}Select filesystem: {RESET}").strip()
    if fs_choice not in ISO_FS_OPTIONS:
        error("Invalid choice."); return

    fs_label, fs_type, fs_flags = ISO_FS_OPTIONS[fs_choice]
    vol_label = input(f"{BOLD}Volume label (optional, Enter to skip): {RESET}").strip()

    mkfs_tool = f"mkfs.{fs_type}"
    if not shutil.which(mkfs_tool):
        error(f"{mkfs_tool} not found.")
        if fs_type == "exfat": info("Install: sudo apt install exfatprogs")
        if fs_type == "ntfs":  info("Install: sudo apt install ntfs-3g")
        return

    # ── Partition + Format ──
    spinner = Spinner("Creating partition table...")
    spinner.start()
    part = create_single_partition(drive["path"])
    spinner.stop()

    if not part:
        error(f"Could not create partition on {drive['path']}.")
        error("Unplug the USB, replug it, and try again.")
        return

    cmd = [mkfs_tool] + fs_flags
    if vol_label:
        if fs_type == "vfat":   cmd += ["-n", vol_label.upper()[:11]]
        elif fs_type == "ntfs": cmd += ["-L", vol_label]
        else:                   cmd += ["-L", vol_label[:16]]
    cmd.append(part)

    spinner = Spinner(f"Formatting {part} as {fs_label}...")
    spinner.start()
    result = subprocess.run(cmd, capture_output=True, text=True)
    spinner.stop()

    if result.returncode != 0:
        error("Formatting failed."); print(result.stderr); return
    success(f"Formatted as {fs_type.upper()}")

    # ── Mount ISO → Copy files ──
    iso_mount = "/tmp/_usb_iso_src"
    usb_mount = "/tmp/_usb_iso_dst"
    os.makedirs(iso_mount, exist_ok=True)
    os.makedirs(usb_mount, exist_ok=True)

    spinner = Spinner("Mounting ISO and USB partition...")
    spinner.start()
    r1 = subprocess.run(["mount", "-o", "loop,ro", iso_path, iso_mount], capture_output=True)
    r2 = subprocess.run(["mount", part, usb_mount], capture_output=True)
    spinner.stop()

    if r1.returncode != 0:
        error("Failed to mount ISO."); print(r1.stderr.decode()); return
    if r2.returncode != 0:
        error("Failed to mount USB partition."); print(r2.stderr.decode())
        subprocess.run(["umount", iso_mount]); return

    info("Copying ISO contents to USB... Please wait.")
    print(f"  {c(YELLOW, 'Do not remove the drive until complete.')}\n")
    start = time.time()
    try:
        if shutil.which("rsync"):
            subprocess.run(["rsync", "-a", "--info=progress2", f"{iso_mount}/", usb_mount])
        else:
            subprocess.run(["cp", "-rv", f"{iso_mount}/.", usb_mount])
    except Exception as e:
        error(f"Copy error: {e}")
    finally:
        subprocess.run(["sync"])
        subprocess.run(["umount", usb_mount], capture_output=True)
        subprocess.run(["umount", iso_mount], capture_output=True)
        shutil.rmtree(iso_mount, ignore_errors=True)
        shutil.rmtree(usb_mount, ignore_errors=True)

    elapsed = time.time() - start
    success(f"Files copied in {elapsed:.0f}s")
    info("Safe to remove the drive.")


def write_iso(drive):
    header("WRITE ISO TO USB")

    iso_path = input(f"\n{BOLD}Enter full path to ISO file: {RESET}").strip().strip("'\"")
    if not os.path.isfile(iso_path):
        error(f"File not found: {iso_path}"); return

    iso_size = os.path.getsize(iso_path)
    info(f"ISO: {iso_path}  ({iso_size / 1024**3:.2f} GB)")

    print(f"""
  {BOLD}Select write mode:{RESET}

  {c(CYAN,'1')} {BOLD}DD Mode{RESET}            — Direct bit-for-bit copy
               {c(YELLOW,'Best for bootable Linux ISOs (Ubuntu, Debian, TrixiePup...)')}
               No filesystem selection needed.

  {c(CYAN,'2')} {BOLD}Format + Copy Mode{RESET} — Format USB then copy ISO files
               {c(YELLOW,'Use for Windows ISOs, or to pick FAT32 / NTFS / exFAT')}
    """)

    mode = input(f"{BOLD}Select mode (1 or 2): {RESET}").strip()
    if mode not in ("1", "2"):
        error("Invalid mode."); return

    if not confirm_destructive(drive, "ISO WRITE"):
        info("Cancelled."); return

    unmount_drive(drive["path"])

    if mode == "1":
        _dd_write(iso_path, drive["path"], iso_size)
    else:
        _format_copy_write(iso_path, drive)


# ─────────────────────────── DISK INFO ─────────────────────────────
def show_disk_info(drive):
    header("DRIVE INFORMATION")
    for cmd, title in [
        (["lsblk", "-o", "NAME,SIZE,TYPE,FSTYPE,MOUNTPOINT,LABEL", drive["path"]], "Partitions"),
        (["fdisk", "-l", drive["path"]], "Partition Table"),
    ]:
        print(f"\n{BOLD}{title}:{RESET}")
        result = subprocess.run(cmd, capture_output=True, text=True)
        print(result.stdout or result.stderr)


# ─────────────────────────── WIPE DRIVE ────────────────────────────
def wipe_drive(drive):
    header("WIPE / ZERO DRIVE")
    print(f"\n  {c(CYAN,'1')} Quick wipe  (zeros, fast)")
    print(f"  {c(CYAN,'2')} Secure wipe (random data, slow)")
    choice = input(f"\n{BOLD}Select wipe type: {RESET}").strip()

    if not confirm_destructive(drive, "WIPE"):
        info("Cancelled."); return

    unmount_drive(drive["path"])

    if   choice == "1": source, label = "/dev/zero",    "Zeroing"
    elif choice == "2": source, label = "/dev/urandom",  "Writing random data"
    else: error("Invalid choice."); return

    info(f"{label}... This may take a long time.")
    subprocess.run(["dd", f"if={source}", f"of={drive['path']}", "bs=4M",
                    "conv=fsync", "status=progress"])
    success("Wipe complete.")


# ─────────────────────────── MAIN MENU ─────────────────────────────
def main_menu():
    check_root()
    while True:
        print(f"\n{BOLD}{CYAN}")
        print("╔══════════════════════════════════════╗")
        print("║     USB Formatter & ISO Writer       ║")
        print("║          Linux Edition               ║")
        print("╚══════════════════════════════════════╝")
        print(RESET)
        print(f"  {c(CYAN,'1')} List / select USB drive")
        print(f"  {c(CYAN,'2')} Format USB drive")
        print(f"  {c(CYAN,'3')} Write ISO to USB")
        print(f"  {c(CYAN,'4')} Show drive info")
        print(f"  {c(CYAN,'5')} Wipe drive")
        print(f"  {c(CYAN,'q')} Quit")

        choice = input(f"\n{BOLD}Choose an option: {RESET}").strip().lower()

        if choice == 'q':
            print("Goodbye!"); sys.exit(0)
        elif choice == '1':
            header("AVAILABLE USB DRIVES")
            print_drives(list_usb_drives())
        elif choice in ('2', '3', '4', '5'):
            header("SELECT USB DRIVE")
            drive = select_drive()
            if not drive: continue
            info(f"Selected: {drive['path']} ({drive['size']})")
            if   choice == '2': format_usb(drive)
            elif choice == '3': write_iso(drive)
            elif choice == '4': show_disk_info(drive)
            elif choice == '5': wipe_drive(drive)
        else:
            warn("Invalid option.")


if __name__ == "__main__":
    try:
        main_menu()
    except KeyboardInterrupt:
        print(f"\n{YELLOW}Interrupted.{RESET}")
        sys.exit(0)
