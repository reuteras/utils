.PHONY: install uninstall test

install:
	@command -v sfdisk > /dev/null && command -v mkfs.exfat > /dev/null \
		|| { echo "Install these first: apt install fdisk exfatprogs"; exit 1; }
	install -m 755 usbclean.py /usr/local/sbin/usbclean
	test -e /etc/usbclean.toml || install -m 644 usbclean.toml /etc/usbclean.toml
	install -m 644 usbclean@.service usbclean-idle.service /etc/systemd/system/
	systemctl daemon-reload
	systemctl enable --now usbclean-idle.service
	install -m 644 90-usbclean.rules /etc/udev/rules.d/
	udevadm control --reload

uninstall:
	rm -f /etc/udev/rules.d/90-usbclean.rules
	udevadm control --reload
	systemctl disable usbclean-idle.service
	rm -f /etc/systemd/system/usbclean@.service /etc/systemd/system/usbclean-idle.service
	systemctl daemon-reload
	rm -f /usr/local/sbin/usbclean
	@echo "Kept: /etc/usbclean.toml"

# The tests that wipe virtual disks need root; see tests/test_usbclean_disk.py
test:
	cd .. && uv run pytest tests/test_usbclean.py
