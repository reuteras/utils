"""Tests for the safety checks, leds and commands of usbclean, with a fake /sys."""

import json
import sys

import pytest

import usbclean as uc

GB = 10**9
PORT = "0000:01:00.0-usb3-1"
CONFIG = uc.Config(allowed_ports=(PORT,), dry_run=False)


@pytest.fixture(autouse=True)
def system(tmp_path, monkeypatch):
    """A fake system, so that no test can reach a real disk or led."""
    for name in ("SYSFS", "DEV", "RUN_DIR"):
        path = tmp_path / name
        path.mkdir()
        monkeypatch.setattr(uc, name, path)
    monkeypatch.setattr(uc, "MOUNTINFO", tmp_path / "mountinfo")
    (tmp_path / "mountinfo").write_text("")
    (uc.SYSFS / "block").mkdir()
    for led in ("ACT", "PWR"):
        write(uc.SYSFS / "class/leds" / led, trigger="x", brightness="x")
        write(uc.SYSFS / "class/leds" / led, max_brightness="255")

    def no_commands(*command, **_):
        raise AssertionError(f"unexpected command: {command}")

    monkeypatch.setattr(uc, "run", no_commands)


def write(directory, **files):
    directory.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (directory / name).write_text(f"{content}\n")


def plug_in(
    name="sda",
    controller="pci0000:00/0000:01:00.0",
    speed=5000,
    devpath="1",
    size=64 * GB,
    ro=0,
    minor=0,
):
    """Add a USB disk with one partition to the fake system."""
    hub = uc.SYSFS / "devices" / controller / "usb2"
    write(hub, busnum=2, devpath=0, speed=speed)
    usb = hub / f"2-{devpath}"
    write(usb, busnum=2, devpath=devpath, speed=480)
    scsi = usb / f"2-{devpath}:1.0/host0/target0:0:0/0:0:0:{minor}"
    write(scsi, vendor="Test", model="Stick")
    block = scsi / "block" / name
    write(block, size=size // 512, ro=ro, dev=f"8:{minor}", diskseq=7)
    write(block / f"{name}1", partition=1, dev=f"8:{minor + 1}")
    (block / "device").symlink_to(scsi)
    (uc.SYSFS / "block" / name).symlink_to(block)


def mount(devno, where):
    with uc.MOUNTINFO.open("a") as f:
        f.write(f"36 35 {devno} / {where} rw,noatime - vfat /dev/x rw\n")


def leds():
    """Return (green, red) as they are now."""

    def mode(name):
        led = uc.SYSFS / "class/leds" / name
        if (led / "trigger").read_text() == "timer":
            return "blink"
        return "off" if (led / "brightness").read_text() == "0" else "on"

    return mode("ACT"), mode("PWR")


# ── Ports ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("disk", "port"),
    [
        ({}, "0000:01:00.0-usb3-1"),
        ({"speed": 480, "devpath": "1.2"}, "0000:01:00.0-usb2-1.2"),
        # Raspberry Pi 5; the number after xhci-hcd is not stable
        ({"controller": "axi/1f00200000.usb/xhci-hcd.0"}, "1f00200000.usb-usb3-1"),
        ({"controller": "axi/1f00200000.usb/xhci-hcd.7"}, "1f00200000.usb-usb3-1"),
    ],
)
def test_port_name(disk, port):
    plug_in(**disk)
    assert uc.identify("sda").port == port


def test_disk_that_is_not_usb_is_refused():
    block = uc.SYSFS / "devices/pci0000:00/ata1/host0/block/sda"
    write(block, size=1000, dev="8:0")
    (uc.SYSFS / "block/sda").symlink_to(block)
    with pytest.raises(uc.Refused, match="not a USB disk"):
        uc.identify("sda")


@pytest.mark.parametrize("name", ["", "sda1", "mmcblk0", "nvme0n1", "../sda", "sda\n"])
def test_other_device_names_are_refused(name):
    with pytest.raises(uc.Refused, match="not the name of a disk"):
        uc.identify(name)


# ── Safety checks ─────────────────────────────────────────────────────────────


def check(**disk):
    plug_in(**disk)
    uc.check_disk(uc.identify("sda"), CONFIG)


@pytest.mark.parametrize("size", [512, 512 * GB, 512 * 2**30])
def test_allowed_sizes(size):
    check(size=size)


@pytest.mark.parametrize(
    ("disk", "reason"),
    [
        ({"devpath": "2"}, "not in allowed_ports"),
        ({"speed": 480}, "not in allowed_ports"),
        ({"size": 512 * 2**30 + 512}, "larger than 512 GiB"),
        ({"size": 1000 * GB}, "larger than 512 GiB"),
        ({"size": 0}, "empty"),
        ({"ro": 1}, "write-protected"),
    ],
)
def test_refused_disks(disk, reason):
    with pytest.raises(uc.Refused, match=reason):
        check(**disk)


@pytest.mark.parametrize(
    "where", ["/", "/boot/firmware", "/mnt/backup", "/media/root-ro", "/media/a/b/c"]
)
def test_disk_used_by_the_system_is_refused(where):
    plug_in()
    mount("8:1", where)
    with pytest.raises(uc.Refused, match="in use"):
        uc.check_mounts("sda")


def test_automatic_mounts_are_unmounted():
    plug_in()
    mount("8:1", "/media/pi/MY\\040STICK")
    mount("8:0", "/run/media/pi/X")
    mount("179:2", "/")
    assert uc.check_mounts("sda") == ["/media/pi/MY STICK", "/run/media/pi/X"]


# ── Configuration ─────────────────────────────────────────────────────────────


def config(tmp_path, text):
    path = tmp_path / "usbclean.toml"
    path.write_text(text)
    return path


def test_shipped_config_wipes_nothing(pytestconfig):
    shipped = uc.load_config(pytestconfig.rootpath / "usbclean/usbclean.toml")
    assert shipped == uc.Config(allowed_ports=(), max_size_gib=512, dry_run=True)


def test_empty_config_wipes_nothing(tmp_path):
    assert uc.load_config(config(tmp_path, "")) == uc.Config((), 512, True)


@pytest.mark.parametrize(
    "text",
    [
        "not toml",
        'allowed_ports = "x"',
        'allowed_ports = [""]',
        "max_size_gib = 0",
        "max_size_gib = true",
        'max_size_gib = "512"',
        'dry_run = "false"',
        "dry_run = 0",
        "dryrun = true",
        'label = "far too long a name"',
        'label = "--help me"',
    ],
)
def test_mistakes_in_the_config_are_refused(tmp_path, text):
    with pytest.raises(uc.Refused):
        uc.load_config(config(tmp_path, text))


def test_missing_config_is_refused(tmp_path):
    with pytest.raises(uc.Refused):
        uc.load_config(tmp_path / "none.toml")


# ── Commands and leds ─────────────────────────────────────────────────────────


def live(tmp_path, dry_run="false"):
    return config(tmp_path, f'allowed_ports = ["{PORT}"]\ndry_run = {dry_run}\n')


def test_dry_run_blinks_green_and_touches_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(uc, "claimed", None)
    plug_in()
    mount("8:1", "/media/pi/X")
    assert uc.clean("sda", live(tmp_path, dry_run="true")) == 0
    assert leds() == ("blink", "off")


def test_wrong_port_blinks_red(tmp_path):
    plug_in(devpath="2")
    assert uc.clean("sda", live(tmp_path)) == 1
    assert leds() == ("off", "blink")


def test_wrong_port_during_a_wipe_does_not_wait_or_change_the_leds(tmp_path):
    plug_in("sdb", devpath="2")
    with uc.lock(wait=True):
        uc.set_state("wiping", "sda")
        assert uc.clean("sdb", live(tmp_path)) == 1
        uc.removed("sda")
        assert leds() == ("off", "on")
        assert uc.get_state() == ("wiping", "sda")


@pytest.mark.parametrize("error", [uc.WipeFailed("x"), OSError("x"), SystemExit(1)])
def test_any_failure_blinks_red(tmp_path, monkeypatch, error):
    plug_in()
    (uc.DEV / "sda").touch()

    def fail(_):
        raise error

    monkeypatch.setattr(uc, "claimed", fail)
    if isinstance(error, uc.WipeFailed):
        assert uc.clean("sda", live(tmp_path)) == 1
    else:
        with pytest.raises(type(error)):
            uc.clean("sda", live(tmp_path))
    assert leds() == ("off", "blink")


def test_ordinary_file_is_not_a_disk():
    plug_in()
    (uc.DEV / "sda").write_text("keep me")
    with pytest.raises(uc.Refused), uc.claimed(uc.identify("sda")):
        pass
    assert (uc.DEV / "sda").read_text() == "keep me"


def test_leds_go_off_when_that_disk_is_removed():
    uc.set_state("done", "sda")
    assert leds() == ("on", "off")
    uc.removed("sdb")
    assert leds() == ("on", "off")
    uc.removed("sda")
    assert leds() == ("off", "off")


def test_idle_at_boot_does_not_hide_a_state():
    uc.idle()
    assert leds() == ("off", "off")
    uc.set_state("failed", "sda")
    uc.idle()
    assert leds() == ("off", "blink")


def test_missing_leds_do_not_stop_anything(monkeypatch, tmp_path):
    monkeypatch.setattr(uc, "SYSFS", tmp_path / "none")
    uc.set_state("wiping", "sda")
    assert json.loads((uc.RUN_DIR / "state").read_text())["state"] == "wiping"


def test_list_ports(monkeypatch, capsys):
    plug_in()
    (uc.SYSFS / "block/mmcblk0").mkdir()
    monkeypatch.setattr(sys, "argv", ["usbclean", "--list-ports"])
    assert uc.main() == 0
    assert capsys.readouterr().out == (f'"{PORT}"  {uc.DEV}/sda  64.0 GB  Test Stick\n')
