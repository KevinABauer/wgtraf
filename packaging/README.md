# Packaging

For the maintainer. Five packages are described here. The first three are
built from the release tarball `wgtraf-X.Y.Z.tar.gz` (`make dist`, from the
tag `vX.Y.Z`); the two ports fetch GitHub's own tarball of the tag:

| | File | Installs |
| --- | --- | --- |
| RPM (Fedora, EPEL, openSUSE) | `packaging/rpm/wgtraf.spec` | `/usr/bin/wgtraf`, the man page, the three systemd units |
| Debian, Ubuntu | `debian/` at the top of the repository | the same |
| Arch | `packaging/arch/PKGBUILD` | the same |
| FreeBSD | `packaging/freebsd/net-mgmt/wgtraf` | `/usr/local/bin/wgtraf`, the man page, the documents |
| OpenBSD | `packaging/openbsd/net/wgtraf` | the same, and a `pkg-readme` |

The first three depend on Python 3, wireguard-tools and iproute, and recommend
qrencode (QR codes for new peers) and an SSH client (`--host`). They run the
whole offline test suite at build time. The systemd units are installed but
not enabled: `wgtraf-due.timer` is the one most installations want
(`systemctl enable --now wgtraf-due.timer`).

## Building and testing them

```sh
git archive --format=tar.gz --prefix=wgtraf-X.Y.Z/ -o /tmp/wgtraf-X.Y.Z.tar.gz HEAD
packaging/test-build.sh /tmp/wgtraf-X.Y.Z.tar.gz            # fedora, debian and arch
packaging/test-build.sh /tmp/wgtraf-X.Y.Z.tar.gz fedora     # one of them
packaging/test-build.sh /tmp/wgtraf-X.Y.Z.tar.gz el9 el10   # the same spec on AlmaLinux 9 and 10
```

On a host whose firewall does not forward for containers (ufw does not, by
default), add `PODMAN_OPTS="--network host"` in front, or the containers
cannot fetch their build tools.

`test-build.sh` builds each package in a throwaway podman container with
memory capped, lints it (rpmlint, lintian, namcap), installs it, and replays
the demo recording through the installed program. It needs a Linux machine
with podman and about 2 GB free for images; they are not kept.

## Before a release

- Set `Version` in the spec, `pkgver` in the PKGBUILD and the top entry of
  `debian/changelog` to the new version, and the date in `docs/wgtraf.1`.
- The spec and the PKGBUILD fetch the tarball from the GitHub release, so the
  release must be published, and the repository public, before they build
  anywhere but in `test-build.sh`.
- Put the release tarball's checksum (`dist/SHA256SUMS`) into the PKGBUILD's
  `sha256sums` in a commit after the tag, since a tarball cannot contain its
  own checksum. Until then it holds zeros, never `SKIP`: zeros match no
  tarball, so a PKGBUILD without its checksum refuses to build from a
  download. `test-build.sh` leaves the check out for that case only.
- `debian/` is left out of the tarball (`export-ignore`), as Debian takes it
  from the repository.
- The two ports name a release and the checksum of GitHub's tarball of its
  tag, so they too move in a commit after the tag: `DISTVERSION` and
  `make makesum` on FreeBSD, `GH_TAGNAME` and `make makesum` on OpenBSD.
  Until then they are for the release before.

## The ports

Each is tried on its own system, in that system's ports tree:

```sh
# FreeBSD: copy packaging/freebsd/net-mgmt/wgtraf to /usr/ports/net-mgmt/wgtraf
make makesum && portlint -AC && make stage-qa check-plist test package

# OpenBSD: copy packaging/openbsd/net/wgtraf to /usr/ports/net/wgtraf
make makesum && make package && make test && /usr/ports/infrastructure/bin/portcheck
```

`make test` is the whole suite. Neither port installs a service: starting
tunnels at boot is `rc.conf` on FreeBSD and `/etc/rc.local` on OpenBSD, which
wgtraf writes itself, and `wgtraf due` is a cron line the package's message
gives.

## Status

Last release: v0.18.2. Tags are signed since v0.18.0 (tag, tarball, single
file, checksums and their signatures on GitHub). `SUBMIT.md` has the steps
for the signed tag, the release and COPR. The repository is public, so the
spec and the PKGBUILD fetch the release's tarball by themselves. RPMs for
Fedora and for RHEL 9 and 10 with EPEL are built in COPR:
`dnf copr enable kevinabauer/wgtraf && dnf install wgtraf`.

Built and install-tested at 0.18.2, from a tarball of the commit, with
`test-build.sh` on Debian 13 with podman 5.4: Fedora 45 (rpmlint: only
spelling complaints about names), AlmaLinux 9 and 10 for the `epel-9` and
`epel-10` chroots, Debian unstable, and Arch (namcap: the usual notes about
dependencies it cannot see being used). The whole test suite passes inside
each build. The Debian build is the source package with debhelper 14, and
is held to `lintian -I --pedantic` (one tag left:
`initial-upload-closes-no-bugs`, until the package has a bug to close),
`wrap-and-sort -bast` (nothing to change), `uscan` and `autopkgtest`.

The suite is also run once as an ordinary user who may not ping, which is
how COPR's and Debian's builders run it and how the builds here do not:
`docs/design.md`, "What the first COPR build taught", has the line.
