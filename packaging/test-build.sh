#!/usr/bin/env bash
# packaging/test-build.sh: build, lint and install-test the RPM, Debian and Arch
# packages in throwaway containers.
#
#   git archive --format=tar.gz --prefix=wgtraf-X.Y.Z/ -o /tmp/wgtraf-X.Y.Z.tar.gz HEAD
#   packaging/test-build.sh /tmp/wgtraf-X.Y.Z.tar.gz [fedora|debian|arch|el9|el10 ...]
#
# Needs podman (or docker as PODMAN=docker); PODMAN_OPTS adds options to every
# run, e.g. PODMAN_OPTS="--network host" on a host whose firewall (ufw) does
# not forward for containers, so that they can fetch packages. Every container is removed
# afterwards, memory is capped so a build cannot starve the host, and the
# inputs are mounted read-only. Each build runs the test suite, and each
# installed package replays the demo recording as a smoke test. Built packages
# and lint output land in ./packaging-out/.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
TARBALL=$(readlink -f "${1:?usage: test-build.sh wgtraf-X.Y.Z.tar.gz [distro...]}")
shift
DISTROS=("${@:-fedora debian arch}")
read -ra DISTROS <<<"${DISTROS[*]}"
PODMAN=${PODMAN:-podman}
VERSION=$(basename "$TARBALL" .tar.gz); VERSION=${VERSION#wgtraf-}
W=$(mktemp -d)          # mode 0700: nobody else can swap inputs or outputs
OUT=$PWD/packaging-out
mkdir -p "$OUT" "$W/in" "$W/out"
cp -r "$HERE" "$W/in/packaging"
cp -r "$HERE/../debian" "$W/in/debian"
cp "$TARBALL" "$W/in/"
trap 'rm -rf "$W"' EXIT

# What every installed package must do: say its version, have its units, and
# replay the demo recording made by the tarball's own generator. The man page is
# looked for in each package's list of files, not on disk: the Fedora and Arch
# images are set up not to install documentation.
SMOKE='
set -e
wgtraf --version
printf "first line: "; head -1 "$(command -v wgtraf)"
ls /usr/lib/systemd/system/wgtraf-due.timer
grep -H ExecStart /usr/lib/systemd/system/wgtraf-due.service
tar -xzf /w/wgtraf-*.tar.gz -C /tmp
python3 /tmp/wgtraf-*/tests/make-demo.py /tmp/demo >/dev/null
n=$(wgtraf --dir /tmp/demo/wireguard --replay /tmp/demo/replay.txt --dump | wc -l)
echo "demo replay: $n events"
[ "$n" -ge 4 ]
'

run() { # IMAGE SCRIPT
  # shellcheck disable=SC2086
  "$PODMAN" run --rm ${PODMAN_OPTS:-} --memory=600m --memory-swap=2g -e V="$VERSION" -e SMOKE="$SMOKE" \
    -v "$W/in":/w:ro,Z -v "$W/out":/out:Z "$1" bash -c "$2"
}

build_fedora() {
  run registry.fedoraproject.org/fedora:latest '
set -e
dnf -y -q install rpm-build rpmlint make python3 systemd-rpm-macros procps-ng >/dev/null
mkdir -p ~/rpmbuild/SOURCES && cp /w/wgtraf-$V.tar.gz ~/rpmbuild/SOURCES/
cp /w/packaging/rpm/*.patch ~/rpmbuild/SOURCES/ 2>/dev/null || true
rpmbuild -ba /w/packaging/rpm/wgtraf.spec > /out/rpm-build.log 2>&1 || { tail -30 /out/rpm-build.log; exit 1; }
grep -E "passed, [0-9]+ failed" /out/rpm-build.log | tail -1
cp ~/rpmbuild/RPMS/noarch/*.rpm ~/rpmbuild/SRPMS/*.rpm /out/
echo "--- rpmlint"; rpmlint /w/packaging/rpm/wgtraf.spec ~/rpmbuild/RPMS/noarch/*.rpm 2>&1 | tee /out/rpm-lint.txt | tail -12 || true
echo "--- files"; rpm -qlp ~/rpmbuild/RPMS/noarch/*.rpm
rpm -qlp ~/rpmbuild/RPMS/noarch/*.rpm | grep -q "man1/wgtraf.1"
dnf -y -q install ~/rpmbuild/RPMS/noarch/*.rpm >/dev/null
bash -c "$SMOKE"'
}

# RHEL and its kin, which the same spec is built for in COPR's epel chroots: built and installed on
# AlmaLinux, without the lint.
build_el() { # RELEASE
  run docker.io/library/almalinux:$1 '
set -e
dnf -y -q install rpm-build make python3 systemd-rpm-macros procps-ng >/dev/null
mkdir -p ~/rpmbuild/SOURCES && cp /w/wgtraf-$V.tar.gz ~/rpmbuild/SOURCES/
cp /w/packaging/rpm/*.patch ~/rpmbuild/SOURCES/ 2>/dev/null || true
rpmbuild -ba /w/packaging/rpm/wgtraf.spec > /out/el-build.log 2>&1 || { tail -30 /out/el-build.log; exit 1; }
grep -E "passed, [0-9]+ failed" /out/el-build.log | tail -1
ls ~/rpmbuild/RPMS/noarch/
rpm -qlp ~/rpmbuild/RPMS/noarch/*.rpm | grep -q "man1/wgtraf.1"
dnf -y -q install ~/rpmbuild/RPMS/noarch/*.rpm >/dev/null
bash -c "$SMOKE"'
}
build_el9() { build_el 9; }
build_el10() { build_el 10; }

build_debian() {
  # Debian unstable, where a new package is uploaded: the source package, lintian at its most
  # particular, the watch file asked for the release, the files'
  # layout held to 'wrap-and-sort -bast', and the package's own test run against what was installed.
  run docker.io/library/debian:sid '
set -e
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq && apt-get install -y -qq --no-install-recommends \
  build-essential debhelper dh-python python3 python3-debian lintian devscripts libwww-perl man-db >/dev/null 2>&1
mkdir /b && cd /b
cp /w/wgtraf-$V.tar.gz wgtraf_$V.orig.tar.gz && tar -xzf wgtraf_$V.orig.tar.gz
cp -r /w/debian wgtraf-$V/debian
cd wgtraf-$V
dpkg-buildpackage -us -uc > /out/deb-build.log 2>&1 || { tail -30 /out/deb-build.log; exit 1; }
grep -E "passed, [0-9]+ failed" /out/deb-build.log | tail -1
cd /b && cp *.deb *.dsc *.debian.tar.* /out/
echo "--- lintian"; lintian -I --pedantic --profile debian *.changes 2>&1 | tee /out/deb-lint.txt
echo "--- wrap-and-sort -bast"; mkdir -p /tmp/s && cp -r /w/debian /tmp/s/debian && (cd /tmp/s && wrap-and-sort -bast)
if diff -ru /w/debian /tmp/s/debian; then echo "nothing to change"; else echo "wrap-and-sort would change the lines above"; exit 1; fi
echo "--- uscan"; (cd wgtraf-$V && uscan --report-status --no-download 2>&1 | tail -3) || true
echo "--- files"; dpkg -c wgtraf_*_all.deb | awk "{print \$6}" | grep -v "/$"
dpkg -c wgtraf_*_all.deb | grep -q "man1/wgtraf.1"
apt-get install -y -qq ./wgtraf_*_all.deb >/dev/null 2>&1
bash -c "$SMOKE"
echo "--- autopkgtest"
apt-get install -y -qq --no-install-recommends autopkgtest >/dev/null 2>&1
cd /b && autopkgtest ./wgtraf_*_all.deb ./wgtraf-$V -- null > /out/deb-autopkgtest.log 2>&1 ||
  { tail -30 /out/deb-autopkgtest.log; exit 1; }
grep -E "^offline +PASS|passed, [0-9]+ failed" /out/deb-autopkgtest.log | tail -2
# Last, since it makes the .dsc anew: the source-only upload, unsigned, as debsign and dput are given it.
echo "--- source-only upload"
mkdir /out/deb-source && (cd /b/wgtraf-$V && dpkg-buildpackage -S -sa -us -uc -d > /out/deb-source-build.log 2>&1) &&
  lintian -I --pedantic --profile debian /b/wgtraf_*_source.changes 2>&1 | tee /out/deb-source-lint.txt &&
  cp /b/wgtraf_*.orig.tar.gz /b/wgtraf_*.debian.tar.* /b/wgtraf_*.dsc /b/wgtraf_*_source.changes /b/wgtraf_*_source.buildinfo /out/deb-source/ &&
  ls /out/deb-source'
}

build_arch() {
  run docker.io/library/archlinux:latest '
set -e
pacman -Syu --noconfirm --needed base-devel namcap python >/dev/null 2>&1 ||
  pacman --disable-sandbox -Syu --noconfirm --needed base-devel namcap python >/dev/null
useradd -m b && mkdir /home/b/p
cp /w/packaging/arch/PKGBUILD /w/wgtraf-$V.tar.gz /home/b/p/ && chown -R b /home/b/p
cd /home/b/p
# Before a release the PKGBUILD has zeros for a checksum, which no download can match. The tarball
# here is the one this script was handed, so for that case alone the check is left out.
skip=""; grep -q "^sha256sums=(.0000000000000000" PKGBUILD && skip=--skipchecksums && echo "checksum: not released yet, not checked"
su b -c "makepkg -f --noconfirm --nodeps $skip" > /out/arch-build.log 2>&1 || { tail -30 /out/arch-build.log; exit 1; }
grep -E "passed, [0-9]+ failed" /out/arch-build.log | tail -1
cp *.pkg.tar.zst /out/
echo "--- namcap"; { namcap PKGBUILD; namcap *.pkg.tar.zst; } 2>&1 | tee /out/arch-lint.txt | tail -12
echo "--- files"; pacman -Qlp *.pkg.tar.zst | awk "{print \$2}" | grep -v "/$"
pacman -Qlp *.pkg.tar.zst | grep -q "man1/wgtraf.1"
pacman -Udd --noconfirm *.pkg.tar.zst >/dev/null
bash -c "$SMOKE"'
}

status=0
for d in "${DISTROS[@]}"; do
  echo "=== $d"
  if "build_$d"; then echo "=== $d: ok"; else echo "=== $d: FAILED"; status=1; fi
done
cp -r "$W/out/." "$OUT/" 2>/dev/null
exit $status
