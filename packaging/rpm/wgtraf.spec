Name:           wgtraf
Version:        0.18.2
Release:        1%{?dist}
Summary:        WireGuard tunnel manager and live monitor in the style of iptraf-ng

License:        MIT
URL:            https://wgtraf.net
Source0:        https://github.com/KevinABauer/wgtraf/releases/download/v%{version}/%{name}-%{version}.tar.gz

BuildArch:      noarch
BuildRequires:  make
BuildRequires:  python3 >= 3.8
BuildRequires:  systemd-rpm-macros
Requires:       python3 >= 3.8
Requires:       wireguard-tools
Requires:       iproute
Recommends:     iproute-tc
Recommends:     qrencode
Recommends:     openssh-clients
%if 0%{?suse_version}
Requires:       python3-curses
%endif

%description
wgtraf adds, removes and configures WireGuard tunnels and their peers, working
on the ordinary wg-quick files, and shows them on a full-screen terminal
display in the style of iptraf-ng: every tunnel and peer with its endpoint,
latest handshake, throughput and state, a live list of events, the overall
flow, and the top users. Peers and tunnels can be suspended and resumed, given
expiry dates, traffic quotas and rate limits, and several servers can be
watched on one screen over SSH.

It is a single Python 3 script with no dependencies beyond the standard
library, wireguard-tools and iproute.

%prep
%autosetup -p1

%build
# A single Python script: nothing to build.

%install
%make_install PREFIX=%{_prefix}
make install-units DESTDIR=%{buildroot} PREFIX=%{_prefix} UNITDIR=%{_unitdir}
sed -i '1s|^#!.*|#!/usr/bin/python3|' %{buildroot}%{_bindir}/wgtraf

%check
/usr/bin/python3 -I tests/wgtraf-test.py

%files
%license LICENSE
%doc README.md CHANGELOG.md docs/design.md
%{_bindir}/wgtraf
%{_mandir}/man1/wgtraf.1*
%{_unitdir}/wgtraf-due.service
%{_unitdir}/wgtraf-due.timer
%{_unitdir}/wgtraf-watch.service

%changelog
* Mon Dec 21 2026 Kevin Bauer <kevin@bauer.jp> - 0.18.2-1
- New release: ports for FreeBSD and OpenBSD, no change to the program

* Mon Dec 21 2026 Kevin Bauer <kevin@bauer.jp> - 0.18.1-1
- New release: the test fix of 0.18.0-2 is in the tarball

* Mon Dec 21 2026 Kevin Bauer <kevin@bauer.jp> - 0.18.0-2
- The suite's two checks that ping are left out where the builder may not ping

* Mon Dec 21 2026 Kevin Bauer <kevin@bauer.jp> - 0.18.0-1
- Initial package
