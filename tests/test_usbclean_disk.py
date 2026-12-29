"""
Tests that really wipe disks: loop devices backed by temporary files.

They need root, sfdisk and exfatprogs, and run only on request:
    sudo env USBCLEAN_DISK_TESTS=1 .venv/bin/python -m pytest tests/test_usbclean_disk.py
"""

import os
import re
import subprocess
from pathlib import Path

import pytest

import usbclean as uc

pytestmark = pytest.mark.skipif(
    "USBCLEAN_DISK_TESTS" not in os.environ, reason="USBCLEAN_DISK_TESTS is not set"
)

SECRET = b"TOP SECRET DATA "
# Not a multiple of the chunk size, to test the last piece
SIZE = 3 * uc.CHUNK + 512 * 1024


def sh(*command):
    return subprocess.run(
        command, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def backing(tmp_path):
    path = tmp_path / "disk.img"
    path.write_bytes(SECRET * (SIZE // len(SECRET)))
    return path


@pytest.fixture
def disk(backing, tmp_path, monkeypatch):
    """The name of a loop device that usbclean accepts as a USB disk."""
    path = Path(sh("losetup", "--show", "--find", "--partscan", str(backing)))
    monkeypatch.setattr(uc, "DISK_NAME", re.compile(re.escape(path.name)))
    monkeypatch.setattr(uc, "usb_port", lambda _: "test-port")
    monkeypatch.setattr(uc, "RUN_DIR", tmp_path / "run")
    monkeypatch.setattr(uc, "set_led", lambda *_: None)
    yield path.name
    sh("losetup", "--detach", str(path))


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "usbclean.toml"
    path.write_text('allowed_ports = ["test-port"]\ndry_run = false\nlabel = "NEW"\n')
    return path


def state():
    return uc.get_state()[0]


def test_disk_is_wiped_and_formatted(disk, backing, config, monkeypatch):
    # Look at the disk between the wipe and the formatting, as recent versions
    # of mkfs.exfat discard all blocks, after which they read as zeros
    format_disk = uc.format_disk
    wiped = []

    def spy(*args):
        os.sync()
        wiped.append(backing.read_bytes())
        format_disk(*args)

    monkeypatch.setattr(uc, "format_disk", spy)
    assert uc.clean(disk, config) == 0
    assert state() == "done"

    # Random data in every sector, up to and including the last
    [content] = wiped
    assert len(content) == SIZE
    assert all(len(set(content[i : i + 512])) > 100 for i in range(0, SIZE, 512))
    assert SECRET not in backing.read_bytes()

    [partition] = uc.partitions(disk)
    sh("fsck.exfat", "-n", f"/dev/{partition}")
    assert "NEW" in sh("exfatlabel", f"/dev/{partition}")
    assert "type=7" in sh("sfdisk", "--dump", f"/dev/{disk}")


def test_dry_run_changes_nothing(disk, backing, config):
    before = backing.read_bytes()
    config.write_text('allowed_ports = ["test-port"]\n')
    assert uc.clean(disk, config) == 0
    assert state() == "dry-run"
    assert backing.read_bytes() == before


def test_disk_that_loses_data_is_not_reported_clean(disk, backing, config, monkeypatch):
    """As a fake stick does that is smaller than it claims."""
    overwrite = uc.overwrite

    def lossy(fd, size):
        digest = overwrite(fd, size)
        block = os.open(f"/dev/{disk}", os.O_WRONLY)
        os.pwrite(block, bytes(512), size - 512)
        os.fsync(block)
        os.close(block)
        return digest

    monkeypatch.setattr(uc, "overwrite", lossy)
    assert uc.clean(disk, config) == 1
    assert state() == "failed"


def test_write_error_is_not_reported_clean(disk, config, monkeypatch):
    pwrite = os.pwrite

    def failing(fd, data, offset):
        if offset >= uc.CHUNK:
            raise OSError(5, "Input/output error")
        return pwrite(fd, data, offset)

    monkeypatch.setattr(os, "pwrite", failing)
    assert uc.clean(disk, config) == 1
    assert state() == "failed"


def test_failed_formatting_is_not_reported_done(disk, config, monkeypatch):
    monkeypatch.setattr(uc, "partitions", lambda _: [])
    monkeypatch.setattr(uc.time, "sleep", lambda _: None)
    assert uc.clean(disk, config) == 1
    assert state() == "failed"


def test_mounted_disk_is_left_alone(disk, backing, config, tmp_path, monkeypatch):
    sh("mkfs.ext4", "-q", f"/dev/{disk}")
    target = tmp_path / "mnt"
    target.mkdir()
    sh("mount", f"/dev/{disk}", str(target))
    try:
        (target / "file").write_text("keep me")
        os.sync()
        assert uc.clean(disk, config) == 1
        assert state() == "failed"

        # Even if the check of the mounts were to miss it, the kernel refuses
        monkeypatch.setattr(uc, "mount_points", lambda _: [])
        assert uc.clean(disk, config) == 1
        assert (target / "file").read_text() == "keep me"
    finally:
        sh("umount", str(target))
    assert b"keep me" in backing.read_bytes()


def test_automatically_mounted_disk_is_unmounted_and_wiped(
    disk, backing, config, tmp_path, monkeypatch
):
    sh("mkfs.ext4", "-q", f"/dev/{disk}")
    target = tmp_path / "with space"
    target.mkdir()
    monkeypatch.setattr(uc, "AUTOMOUNT", re.compile(re.escape(str(target))))
    sh("mount", f"/dev/{disk}", str(target))
    assert uc.clean(disk, config) == 0
    assert not target.is_mount()
    assert SECRET not in backing.read_bytes()


def test_disk_cannot_be_opened_exclusively_twice(disk):
    found = uc.identify(disk)
    with uc.claimed(found), pytest.raises(uc.Refused), uc.claimed(found):
        pass


def test_replaced_disk_is_not_formatted(disk, config, monkeypatch):
    wipe = uc.wipe

    def swap(fd, size):
        wipe(fd, size)
        # From now on the disk has another sequence number, as a new one would
        read = uc.read_sysfs
        monkeypatch.setattr(
            uc, "read_sysfs", lambda p: "999" if p.name == "diskseq" else read(p)
        )

    monkeypatch.setattr(uc, "wipe", swap)
    assert uc.clean(disk, config) == 1
    assert state() == "failed"
    assert uc.partitions(disk) == []
