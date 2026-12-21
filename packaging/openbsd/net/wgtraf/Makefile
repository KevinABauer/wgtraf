COMMENT =		WireGuard tunnel manager and live monitor

GH_ACCOUNT =		KevinABauer
GH_PROJECT =		wgtraf
GH_TAGNAME =		v0.18.1

CATEGORIES =		net

HOMEPAGE =		https://wgtraf.net/

MAINTAINER =		Kevin Bauer <kevin@bauer.jp>

# MIT
PERMIT_PACKAGE =	Yes

MODULES =		lang/python
MODPY_ADJ_FILES =	wgtraf

RUN_DEPENDS =		net/wireguard-tools

NO_BUILD =		Yes
PKG_ARCH =		*

do-install:
	${INSTALL_SCRIPT} ${WRKSRC}/wgtraf ${PREFIX}/bin/
	${INSTALL_MAN} ${WRKSRC}/docs/wgtraf.1 ${PREFIX}/man/man1/
	${INSTALL_DATA_DIR} ${PREFIX}/share/doc/wgtraf
	${INSTALL_DATA} ${WRKSRC}/CHANGELOG.md ${WRKSRC}/README.md \
		${WRKSRC}/docs/design.md ${PREFIX}/share/doc/wgtraf/

do-test:
	cd ${WRKSRC} && ${MODPY_BIN} -I tests/wgtraf-test.py

.include <bsd.port.mk>
