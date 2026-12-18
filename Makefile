PREFIX  ?= /usr/local
DESTDIR ?=
UNITDIR ?= $(PREFIX)/lib/systemd/system
PYTHON  ?= python3
VERSION := $(shell sed -n 's/^VERSION = "\(.*\)"/\1/p' wgtraf)

.PHONY: all install install-units uninstall test demo dist notes clean

all:
	@echo "wgtraf $(VERSION): make install | install-units | uninstall | test | demo | dist | notes"

install:
	install -D -m 755 wgtraf $(DESTDIR)$(PREFIX)/bin/wgtraf
	install -D -m 644 docs/wgtraf.1 $(DESTDIR)$(PREFIX)/share/man/man1/wgtraf.1

# The systemd units of contrib/, pointed at where wgtraf was installed. Not enabled: see their comments.
install-units:
	for u in wgtraf-due.service wgtraf-due.timer wgtraf-watch.service; do \
	  install -D -m 644 contrib/$$u $(DESTDIR)$(UNITDIR)/$$u && \
	  sed -i 's|/usr/local/bin/wgtraf|$(PREFIX)/bin/wgtraf|' $(DESTDIR)$(UNITDIR)/$$u || exit 1; \
	done

uninstall:
	rm -f $(DESTDIR)$(PREFIX)/bin/wgtraf $(DESTDIR)$(PREFIX)/share/man/man1/wgtraf.1
	rm -f $(DESTDIR)$(UNITDIR)/wgtraf-due.service $(DESTDIR)$(UNITDIR)/wgtraf-due.timer \
	  $(DESTDIR)$(UNITDIR)/wgtraf-watch.service

test:
	$(PYTHON) -I tests/wgtraf-test.py

# A recording to try the display with: no WireGuard or root needed.
demo:
	$(PYTHON) tests/make-demo.py

# Release artefacts for the tag v$(VERSION): the single file, a source tarball, checksums.
dist:
	rm -rf dist && mkdir -p dist
	git archive --format=tar.gz --prefix=wgtraf-$(VERSION)/ -o dist/wgtraf-$(VERSION).tar.gz v$(VERSION)
	git show v$(VERSION):wgtraf > dist/wgtraf && chmod 755 dist/wgtraf
	cd dist && sha256sum wgtraf wgtraf-$(VERSION).tar.gz > SHA256SUMS

# The CHANGELOG section for $(VERSION), for the release notes.
notes:
	@awk '/^## \[$(VERSION)\]/{f=1; next} /^## \[/{f=0} f' CHANGELOG.md | sed -e '/./,$$!d'

clean:
	rm -rf dist packaging-out
