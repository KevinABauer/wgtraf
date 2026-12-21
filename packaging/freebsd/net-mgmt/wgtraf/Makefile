PORTNAME=	wgtraf
DISTVERSIONPREFIX=	v
DISTVERSION=	0.18.1
CATEGORIES=	net-mgmt

MAINTAINER=	kevin@bauer.jp
COMMENT=	WireGuard tunnel manager and live monitor
WWW=		https://wgtraf.net/

LICENSE=	MIT
LICENSE_FILE=	${WRKSRC}/LICENSE

RUN_DEPENDS=	wg-quick:net/wireguard-tools

USES=		python:run shebangfix
USE_GITHUB=	yes
GH_ACCOUNT=	KevinABauer
SHEBANG_FILES=	wgtraf

NO_ARCH=	yes
NO_BUILD=	yes
SUB_FILES=	pkg-message

PLIST_FILES=	bin/wgtraf \
		share/man/man1/wgtraf.1.gz
PORTDOCS=	CHANGELOG.md README.md design.md

OPTIONS_DEFINE=	DOCS QRENCODE
OPTIONS_DEFAULT=	QRENCODE
QRENCODE_DESC=	QR codes of new peers' configurations
QRENCODE_RUN_DEPENDS=	qrencode:graphics/libqrencode

do-install:
	${INSTALL_SCRIPT} ${WRKSRC}/wgtraf ${STAGEDIR}${PREFIX}/bin
	${INSTALL_MAN} ${WRKSRC}/docs/wgtraf.1 ${STAGEDIR}${PREFIX}/share/man/man1

do-install-DOCS-on:
	@${MKDIR} ${STAGEDIR}${DOCSDIR}
	${INSTALL_DATA} ${WRKSRC}/CHANGELOG.md ${WRKSRC}/README.md \
		${WRKSRC}/docs/design.md ${STAGEDIR}${DOCSDIR}

do-test:
	cd ${WRKSRC} && ${PYTHON_CMD} -I tests/wgtraf-test.py

.include <bsd.port.mk>
