#!/usr/bin/env python3
"""
usbclean — overwrite a USB disk with random data, verify it and format it.

Started by udev and systemd when a USB disk is plugged in (see README.md).
EVERYTHING on the disk is destroyed. A disk is only touched if it is in a port
listed in the configuration, is not larger than the limit and is not in use.

Needs only Python 3.11 or later, sfdisk and mkfs.exfat.
"""

import argparse
import contextlib
import fcntl
import hashlib
import json
import logging
import mmap
import os
import re
import signal
import stat
import subprocess
import sys
import time
import tomllib
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

CONFIG = Path("/etc/usbclean.toml")
RUN_DIR = Path("/run/usbclean")
SYSFS = Path("/sys")
DEV = Path("/dev")
MOUNTINFO = Path("/proc/self/mountinfo")

DISK_NAME = re.compile(r"sd[a-z]+")
# Where desktops mount USB disks by themselves: /media/<user>/<label>. Anything
# mounted elsewhere is in use, possibly by the system, and is left alone.
AUTOMOUNT = re.compile(r"(/run)?/media/[^/]+/[^/]+")

CHUNK = 4 * 1024 * 1024
SECTOR = 512  # unit of the size file in sysfs, whatever the disk uses
BLKFLSBUF = 0x1261  # ioctl: write out and drop the kernel's cache of a disk

log = logging.getLogger("usbclean")


class Refused(Exception):
    """The disk must not be wiped. Nothing has been written to it."""


class WipeFailed(Exception):
    """The disk may still hold old data."""


# ── Configuration ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Config:
    allowed_ports: tuple[str, ...] = ()
    max_size_gib: int = 512
    dry_run: bool = True
    label: str = "USB"


def load_config(path: Path) -> Config:
    """Read the configuration. Any mistake in it means that nothing is wiped."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Refused(f"cannot read {path}: {e}") from e

    ports = data.pop("allowed_ports", [])
    size = data.pop("max_size_gib", Config.max_size_gib)
    dry_run = data.pop("dry_run", True)
    label = data.pop("label", Config.label)
    if data:
        raise Refused(f"unknown settings in {path}: {', '.join(data)}")
    if not isinstance(ports, list) or not all(isinstance(p, str) and p for p in ports):
        raise Refused("allowed_ports must be a list of port names")
    if type(size) is not int or size <= 0:
        raise Refused("max_size_gib must be a whole number above 0")
    if type(dry_run) is not bool:
        raise Refused("dry_run must be true or false")
    if not isinstance(label, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,11}", label):
        raise Refused("label must be 1-11 letters, digits, _ or -")
    return Config(tuple(ports), size, dry_run, label)


# ── Finding out what a disk is ────────────────────────────────────────────────


@dataclass(frozen=True)
class Disk:
    name: str
    port: str
    size: int
    devno: str
    diskseq: str
    model: str

    @property
    def path(self) -> Path:
        return DEV / self.name

    def __str__(self) -> str:
        return f"{self.path} ({self.model}, {self.size / 1e9:.1f} GB, port {self.port})"


def read_sysfs(path: Path) -> str:
    """Return the content of a sysfs file, or "" if there is none."""
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def usb_port(name: str) -> str:
    """
    Return the name of the physical USB port a disk is connected to.

    Example: 0000:01:00.0-usb3-1 is port 1 of the USB 3 side of a controller.
    One socket has two names, as USB 2 and USB 3 are separate buses. Bus
    numbers are left out because they can change between boots.
    """
    parents = (SYSFS / "block" / name).resolve().parents
    device = next((p for p in parents if (p / "busnum").exists()), None)
    root_hub = next((p for p in parents if re.fullmatch(r"usb\d+", p.name)), None)
    if device is None or root_hub is None or device == root_hub:
        raise Refused(f"{name} is not a USB disk")
    controller = root_hub.parent
    if controller.name.startswith("xhci-hcd."):
        controller = controller.parent  # this number can change as well
    try:
        generation = 3 if float(read_sysfs(root_hub / "speed")) >= 5000 else 2
    except ValueError as e:
        raise Refused(f"cannot determine the USB port of {name}") from e
    devpath = read_sysfs(device / "devpath")
    if not devpath:
        raise Refused(f"cannot determine the USB port of {name}")
    return f"{controller.name}-usb{generation}-{devpath}"


def identify(name: str) -> Disk:
    """Describe a disk, refusing anything that is not a whole USB disk."""
    if not DISK_NAME.fullmatch(name):
        raise Refused(f"{name!r} is not the name of a disk")
    block = SYSFS / "block" / name
    if not block.exists():
        raise Refused(f"{name} does not exist")
    return Disk(
        name=name,
        port=usb_port(name),
        size=int(read_sysfs(block / "size") or 0) * SECTOR,
        devno=read_sysfs(block / "dev"),
        diskseq=read_sysfs(block / "diskseq"),
        model=" ".join(
            read_sysfs(block / "device" / f) or "?" for f in ("vendor", "model")
        ),
    )


def check_port(disk: Disk, config: Config) -> None:
    if disk.port not in config.allowed_ports:
        raise Refused(f"port {disk.port} is not in allowed_ports")


def check_disk(disk: Disk, config: Config) -> None:
    """Refuse a disk that the configuration does not allow."""
    check_port(disk, config)
    if disk.size <= 0:
        raise Refused("the disk is empty (card reader without a card?)")
    if disk.size > config.max_size_gib * 1024**3:
        raise Refused(f"the disk is larger than {config.max_size_gib} GiB")
    if read_sysfs(SYSFS / "block" / disk.name / "ro") != "0":
        raise Refused("the disk is write-protected")


def partitions(name: str) -> list[str]:
    block = SYSFS / "block" / name
    return sorted(p.parent.name for p in block.glob("*/partition"))


def mount_points(name: str) -> list[str]:
    """Return where the disk or its partitions are mounted."""
    block = SYSFS / "block" / name
    devnos = {read_sysfs(block / "dev")}
    devnos |= {read_sysfs(block / p / "dev") for p in partitions(name)}
    found = []
    for line in MOUNTINFO.read_text(encoding="utf-8").splitlines():
        fields = line.split()
        if fields[2] in devnos:
            # Spaces and other special characters are written as \040 etc.
            found.append(
                re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
            )
    return found


def check_mounts(name: str) -> list[str]:
    """Return the mount points to unmount; refuse if the system uses the disk."""
    mounts = mount_points(name)
    for mount in mounts:
        if not AUTOMOUNT.fullmatch(mount):
            raise Refused(f"the disk is in use, mounted on {mount}")
    return mounts


@contextlib.contextmanager
def claimed(disk: Disk) -> Iterator[int]:
    """
    Open a disk for exclusive use.

    With O_EXCL the kernel refuses to open a disk that is mounted, used as swap
    or part of a RAID or LVM volume, and refuses to mount it while it is open.
    An open disk also keeps its name, so it cannot be swapped for another one.
    """
    try:
        fd = os.open(disk.path, os.O_RDWR | os.O_EXCL | os.O_DIRECT | os.O_CLOEXEC)
    except OSError as e:
        raise Refused(f"cannot get exclusive access: {e.strerror}") from e
    try:
        info = os.fstat(fd)
        devno = f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"
        if not stat.S_ISBLK(info.st_mode) or devno != disk.devno:
            raise Refused(f"{disk.path} is not the expected disk")
        if os.lseek(fd, 0, os.SEEK_END) != disk.size:
            raise Refused("the size of the disk is inconsistent")
        yield fd
    finally:
        os.close(fd)


# ── Wiping ────────────────────────────────────────────────────────────────────


class Progress:
    """Log progress in steps of 5 %."""

    def __init__(self, what: str, total: int) -> None:
        self.what, self.total = what, total
        self.start, self.logged = time.monotonic(), 0

    def update(self, done: int) -> None:
        percent = done * 100 // self.total
        if percent >= self.logged + 5:
            self.logged = percent
            seconds = max(time.monotonic() - self.start, 0.001)
            log.info("%s: %d %%, %.0f MB/s", self.what, percent, done / seconds / 1e6)


def chunks(size: int) -> Iterator[tuple[int, int]]:
    """Yield (offset, length) covering size bytes."""
    for offset in range(0, size, CHUNK):
        yield offset, min(CHUNK, size - offset)


def overwrite(fd: int, size: int) -> bytes:
    """Write random data to the whole disk and return its digest."""
    digest = hashlib.blake2b()
    progress = Progress("Overwriting", size)
    # O_DIRECT needs page-aligned memory, which mmap provides
    with mmap.mmap(-1, CHUNK) as buffer, ThreadPoolExecutor(1) as pool:
        upcoming = pool.submit(os.urandom, CHUNK)
        for offset, length in chunks(size):
            data = upcoming.result()
            upcoming = pool.submit(os.urandom, CHUNK)
            buffer[:] = data
            with memoryview(buffer)[:length] as view:
                digest.update(view)
                if os.pwrite(fd, view, offset) != length:
                    raise WipeFailed(f"incomplete write at byte {offset}")
            progress.update(offset + length)
    os.fsync(fd)
    fcntl.ioctl(fd, BLKFLSBUF, 0)
    return digest.digest()


def read_digest(fd: int, size: int) -> bytes:
    """Read the whole disk, not the kernel's cache, and return its digest."""
    digest = hashlib.blake2b()
    progress = Progress("Verifying", size)
    with mmap.mmap(-1, CHUNK) as buffer:
        for offset, length in chunks(size):
            with memoryview(buffer)[:length] as view:
                if os.preadv(fd, [view], offset) != length:
                    raise WipeFailed(f"incomplete read at byte {offset}")
                digest.update(view)
            progress.update(offset + length)
    return digest.digest()


def wipe(fd: int, size: int) -> None:
    """Overwrite the whole disk and check that it holds what was written."""
    try:
        written = overwrite(fd, size)
        if read_digest(fd, size) != written:
            raise WipeFailed(
                "the disk does not hold the data written to it; "
                "it is broken or smaller than it claims"
            )
    except OSError as e:
        raise WipeFailed(f"I/O error: {e.strerror}") from e


def run(*command: str, stdin: str | None = None) -> None:
    try:
        subprocess.run(command, input=stdin, check=True, capture_output=True, text=True)
    except FileNotFoundError as e:
        raise WipeFailed(f"{command[0]} is not installed") from e
    except subprocess.CalledProcessError as e:
        raise WipeFailed(f"{command[0]} failed: {e.stderr.strip()}") from e


def settle() -> None:
    """Let udev finish with the disk, as it opens disks that changed."""
    with contextlib.suppress(WipeFailed):
        run("udevadm", "settle", "--timeout=30")


def format_disk(disk: Disk, label: str) -> None:
    """Create one exFAT partition that fills the disk."""
    settle()
    # The disk was closed after the wipe, so another could have its name now
    if identify(disk.name) != disk:
        raise WipeFailed("the disk was replaced before it could be formatted")
    run("sfdisk", "--quiet", str(disk.path), stdin="label: dos\ntype=7\n")
    settle()
    for _ in range(50):
        names = partitions(disk.name)
        if names and (DEV / names[0]).exists():
            break
        time.sleep(0.1)
    else:
        raise WipeFailed("the new partition did not appear")
    run("mkfs.exfat", "-L", label, str(DEV / names[0]))
    os.sync()


# ── Status and leds ───────────────────────────────────────────────────────────

# What the leds show per state: (green, red)
LEDS = {
    "idle": ("off", "off"),
    "wiping": ("off", "on"),
    "done": ("on", "off"),
    "dry-run": ("blink", "off"),
    "failed": ("off", "blink"),
}
# Names on current and on older Raspberry Pi kernels
GREEN_LED = ("ACT", "led0")
RED_LED = ("PWR", "led1")


def set_led(names: tuple[str, ...], mode: str) -> None:
    """Switch a led. Problems are logged, as they must not stop a wipe."""
    leds = [SYSFS / "class" / "leds" / n for n in names]
    led = next((path for path in leds if path.exists()), None)
    if led is None:
        log.warning("No led named %s", " or ".join(names))
        return
    try:
        (led / "trigger").write_text("none")
        (led / "brightness").write_text(
            "0" if mode == "off" else read_sysfs(led / "max_brightness") or "1"
        )
        if mode == "blink":
            (led / "trigger").write_text("timer")
            (led / "delay_on").write_text("200")
            (led / "delay_off").write_text("200")
    except OSError as e:
        log.warning("Cannot switch led %s: %s", led.name, e)


def set_state(state: str, name: str = "") -> None:
    """Record the state and show it. Off first, so no led is on for too long."""
    log.debug("State: %s", state)
    modes = sorted(zip((GREEN_LED, RED_LED), LEDS[state]), key=lambda m: m[1] != "off")
    for names, mode in modes:
        set_led(names, mode)
    (RUN_DIR / "state").write_text(json.dumps({"state": state, "disk": name}))


def get_state() -> tuple[str, str]:
    """Return the current (state, disk name)."""
    try:
        data = json.loads((RUN_DIR / "state").read_text())
        return data["state"], data["disk"]
    except (OSError, ValueError, KeyError):
        return "", ""


@contextlib.contextmanager
def lock(wait: bool) -> Iterator[bool]:
    """Yield whether this process holds the lock; one disk is wiped at a time."""
    RUN_DIR.mkdir(mode=0o755, exist_ok=True)
    with open(RUN_DIR / "lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
        else:
            yield True


# ── Commands ──────────────────────────────────────────────────────────────────


def clean_locked(name: str, config: Config) -> None:
    """Wipe a disk; the lock is held."""
    disk = identify(name)
    check_disk(disk, config)
    mounts = check_mounts(name)

    if config.dry_run:
        log.info("Dry run: would unmount %s and wipe %s", mounts or "nothing", disk)
        set_state("dry-run", name)
        return

    set_state("wiping", name)
    for mount in mounts:
        run("umount", mount)
    with claimed(disk) as fd:
        # Again, now that the disk can no longer be replaced or mounted
        if identify(name) != disk:
            raise Refused("the disk was replaced")
        log.info("Wiping %s", disk)
        wipe(fd, disk.size)
    log.info("The whole disk was overwritten and verified")
    format_disk(disk, config.label)
    set_state("done", name)
    log.info("Done: %s can be removed", disk.path)


def clean(name: str, config_path: Path) -> int:
    """Wipe a disk that was plugged in. Return the exit status."""
    try:
        config = load_config(config_path)
        check_port(identify(name), config)
    except Refused as e:
        log.error("Not wiping %s: %s", name, e)
        # Do not wait for, or hide the leds of, a wipe of another disk
        with lock(wait=False) as locked:
            if locked:
                set_state("failed", name)
        return 1

    with lock(wait=True):
        try:
            clean_locked(name, config)
        except Refused as e:
            log.error("Not wiping %s: %s", name, e)
        except WipeFailed as e:
            log.error("FAILED, %s is not clean: %s", name, e)
        except BaseException:
            set_state("failed", name)
            raise
        else:
            return 0
        set_state("failed", name)
        return 1


def removed(name: str) -> int:
    """Switch the leds off when the disk they are about is unplugged."""
    with lock(wait=False) as locked:
        if locked and get_state()[1] == name:
            set_state("idle")
    return 0


def idle() -> int:
    """Switch the leds off after boot, unless a disk is already being handled."""
    with lock(wait=False) as locked:
        if locked and not get_state()[0]:
            set_state("idle")
    return 0


def list_ports() -> int:
    """Show the USB disks that are connected, for filling in allowed_ports."""
    found = False
    for block in sorted((SYSFS / "block").iterdir()):
        with contextlib.suppress(Refused):
            disk = identify(block.name)
            found = True
            print(f'"{disk.port}"  {disk.path}  {disk.size / 1e9:.1f} GB  {disk.model}')
    if not found:
        print("No USB disks found. Plug one into the port you want to use.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Overwrite, verify and format a USB disk. Destroys all data."
    )
    parser.add_argument("--config", type=Path, default=CONFIG)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("disk", nargs="?", help="disk to wipe, such as sda")
    action.add_argument(
        "--list-ports", action="store_true", help="show connected USB disks"
    )
    action.add_argument("--removed", metavar="DISK", help="called by udev")
    action.add_argument("--idle", action="store_true", help="called at boot")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    # Make "systemctl stop" and a shutdown end as a failed wipe
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("Interrupted"))

    if args.list_ports:
        return list_ports()
    if os.geteuid() != 0:
        parser.error("must run as root")
    if args.removed:
        return removed(args.removed)
    if args.idle:
        return idle()
    return clean(args.disk, args.config)


if __name__ == "__main__":
    sys.exit(main())
