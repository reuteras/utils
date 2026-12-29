# usbclean

Turns a Raspberry Pi into a station that wipes USB sticks. Plug a stick into the
chosen USB port and usbclean:

1. overwrites the whole stick with random data,
2. reads all of it back to check that the data was really written,
3. creates one new, empty exFAT partition.

> [!CAUTION]
> Every disk in the chosen port is erased **without asking**. Mark the port, and
> do not use the Pi for anything else that needs USB disks.

## What is and is not wiped

A disk is only wiped if all of these are true:

- it is in a port listed in `allowed_ports`; no port is allowed until you add one,
- it is not larger than `max_size_gib`, 512 by default,
- it is not write-protected,
- it is not in use. Disks mounted by a desktop under `/media/<user>/` are unmounted
  first; a disk mounted anywhere else, such as the one the Pi runs from, is refused.

The size limit does not protect a small backup disk. The port does.

The overwrite covers everything the computer can reach: all partitions, file names
and free space. Flash memory also has spare cells that only the stick itself can
reach, and these may keep old data. Physically destroy sticks that held really
sensitive data.

## Installation

You need a Raspberry Pi 4 or later for USB 3, with Raspberry Pi OS 12 (Bookworm) or
later. The Lite version is enough.

```bash
sudo apt update
sudo apt install fdisk exfatprogs git make
git clone https://github.com/reuteras/utils.git
cd utils/usbclean
sudo make install
```

After installation nothing is wiped yet. A stick in any port makes the red led blink.

### Choose the port

Plug a stick **without important data** into the port you want to use and run:

```console
$ sudo usbclean --list-ports
"0000:01:00.0-usb3-1"  /dev/sda  61.5 GB  SanDisk Ultra
```

Add the name to `allowed_ports` in `/etc/usbclean.toml`. A USB 3 socket has two names,
one for USB 3 sticks (`usb3`) and one for USB 2 sticks (`usb2`). Repeat with a USB 2
stick in the same socket and add that name as well if you want to wipe both kinds:

```toml
allowed_ports = ["0000:01:00.0-usb3-1", "0000:01:00.0-usb2-1.1"]
```

### Test it, then allow wiping

With `dry_run = true`, the default, usbclean only logs what it would do. Unplug the
stick, plug it in again and look at the log:

```bash
journalctl -u 'usbclean@*' -f
```

The green led blinks if the stick would have been wiped. Also try the other ports:
there the red led must blink. Then set `dry_run = false`. The file is read each time
a disk is plugged in, so nothing needs to be restarted.

## Leds

| Green | Red   | Meaning                                                    |
|-------|-------|------------------------------------------------------------|
| off   | off   | Ready, no stick                                            |
| off   | on    | Wiping, do not unplug                                      |
| on    | off   | Done: overwritten, verified and formatted                  |
| off   | blink | **Not clean**: refused or failed, see the log              |
| blink | off   | Dry run: the stick would have been wiped                   |

The leds go off when the stick is unplugged. They replace the normal functions of the
leds of the Pi, so with no stick the Pi looks as if it is switched off.

A stick that is in the port when the Pi starts is wiped too, also if it was already
clean.

## Time

The stick is written once and read once, so its own speed decides. A 64 GB stick that
writes 50 MB/s and reads 150 MB/s takes about half an hour. Progress is logged.

## Other commands

- `sudo usbclean sda` wipes a disk by hand, with the same checks and configuration.
- `sudo make uninstall` removes everything except `/etc/usbclean.toml`.
- `create_files.sh` fills the current directory with files until it is stopped, to
  prepare a stick for a test.
