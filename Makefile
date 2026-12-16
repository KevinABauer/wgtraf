PREFIX  ?= /usr/local
DESTDIR ?=
PYTHON  ?= python3
VERSION := $(shell sed -n 's/^VERSION = "\(.*\)"/\1/p' wgtraf)

.PHONY: all install uninstall test demo

all:
	@echo "wgtraf $(VERSION): make install | uninstall | test | demo"

install:
	install -D -m 755 wgtraf $(DESTDIR)$(PREFIX)/bin/wgtraf

uninstall:
	rm -f $(DESTDIR)$(PREFIX)/bin/wgtraf

test:
	$(PYTHON) -I tests/wgtraf-test.py

# A recording to try the display with: no WireGuard or root needed.
demo:
	$(PYTHON) tests/make-demo.py /tmp/wgtraf-demo
