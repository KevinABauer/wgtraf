# Three systems, one set of tunnels

wgtraf 0.18.0 runs on Linux, FreeBSD and OpenBSD. This page is the record of
one deployment that used all three at once: three servers, each joined to the
other two by a WireGuard tunnel, every tunnel made and watched by wgtraf from
one of them. It was run on 21 December 2026 and can be run again with
`tests/wgtraf-mesh.sh`.

![Three servers, each joined to the other two by a WireGuard tunnel that wgtraf made](three-systems.svg)

## The machines

| | System | wg | Python | Tunnel files | At boot |
| --- | --- | --- | --- | --- | --- |
| Linux | Debian 13, kernel 6.12 | wireguard-tools 1.0.20210914 | 3.13 | `/etc/wireguard` | systemd's `wg-quick@` |
| FreeBSD | 15.1-RELEASE | 1.0.20250521, kernel WireGuard | 3.12 | `/usr/local/etc/wireguard` | `rc.conf` and the wireguard service |
| OpenBSD | 8.0 | wireguard-tools 1.0.20210914 | 3.14 | `/etc/wireguard` | a line in `/etc/rc.local` |

Three rented servers under a millisecond apart, each with a public address:
the Linux one bare metal, the two BSDs virtual machines. wgtraf was installed on each
as the README says for that system: `make install` on Linux, two `install`
lines on the BSDs. It is the same single file on all three.

## What was typed

On the Linux server, which reaches the other two as root over SSH by the
names `freebsd` and `openbsd` in its `~/.ssh/config`:

```sh
wgtraf link local   freebsd --network 10.90.0.0/30 --name wgl1 --psk --up \
       --endpoint-a 192.0.2.10    --endpoint-b 198.51.100.20
wgtraf link freebsd openbsd --network 10.90.0.4/30 --name wgl2 --up \
       --endpoint-a 198.51.100.20 --endpoint-b 203.0.113.30
wgtraf link openbsd local   --network 10.90.0.8/30 --name wgl3 --up \
       --endpoint-a 203.0.113.30  --endpoint-b 192.0.2.10

wgtraf --host local,freebsd,openbsd          # all of it in one screen
```

(The public addresses here are documentation ones, in place of the servers'
own. `--endpoint-a` and `--endpoint-b` say where each end is reached by the
other; they are needed because `local` and a name that only `~/.ssh/config`
knows are not addresses.)

Each `link` makes a tunnel at both ends, gives each end its address, makes
each the other's only peer and brings both up. Each end makes its own key;
only public keys pass between them. With `--psk` the first end makes a
preshared key and the second is handed it through the SSH connection. None
of the three commands says which system either end is.

## What each system did with it

The same `wgtraf add`, `wgtraf peer add` and `wgtraf up` ran at every end.
What they turned into was each system's own:

| | Linux | FreeBSD | OpenBSD |
| --- | --- | --- | --- |
| The tunnel's file | `/etc/wireguard/wgl1.conf` | `/usr/local/etc/wireguard/wgl1.conf` | `/etc/wireguard/wgl2.conf` |
| The interface | `wgl1`, `wgl3` | `wgl1`, `wgl2` | the next free `wgN`, described as `wg-quick: wgl2`; wgtraf still calls it `wgl2` |
| UDP ports taken | 51820, 51821 | 51820, 51821 | 51822, 51823: two other tunnels there had the first two |
| The peer's route | `ip route` | `route add`, read back with `netstat -rn` | `route add` by the tunnel's own address, read back with `route -n get` |
| Brought up by | wg-quick | wg-quick, its output taken from a file: it leaves a route monitor running that never lets go of a pipe | the same |

## What was checked

`tests/wgtraf-mesh.sh local freebsd openbsd` makes the three links, checks
them and takes them apart: **24 checks, 0 failed.**

- Each machine has the same wgtraf as the one the test is run from.
- Three `link` commands succeed, one with a preshared key.
- All six ends have shaken hands, as `wgtraf status --host` sees them over
  SSH; the preshared key is at both ends of `wgl1` and nowhere else.
- Each end pings the other through its tunnel, in both directions:

  | Link | From | To | Average of five |
  | --- | --- | --- | --- |
  | `wgl1` | Linux | FreeBSD | 0.45 ms |
  | `wgl1` | FreeBSD | Linux | 0.49 ms |
  | `wgl2` | FreeBSD | OpenBSD | 0.76 ms |
  | `wgl2` | OpenBSD | FreeBSD | 0.35 ms |
  | `wgl3` | OpenBSD | Linux | 0.91 ms |
  | `wgl3` | Linux | OpenBSD | 0.52 ms |

- `wgtraf check` finds nothing wrong in the files on any of the three.
- Every end has counted bytes in and bytes out.
- FreeBSD suspends its Linux peer on `wgl1`: the link carries nothing from
  the Linux side, `wgl2` on the same machine is untouched, and after `resume`
  the link carries packets again.
- `wgtraf top --host` lists the six ends by what they have carried.
- After the three are removed, nothing of them is running and no file is
  left on any machine.

Throughput through `wgl1`, by iperf3 over five seconds with one stream: 816
Mbit/s from Linux to FreeBSD and 888 Mbit/s back. It was not measured on the
other two links: the OpenBSD server had no iperf3.

## The screen

`wgtraf --host local,freebsd,openbsd --private` while a transfer ran through
`wgl1` and pings through the others
([the whole screen](screenshots/three-hosts.txt)):

```
┌─ Peers by name ──────────────────────────────────────────────────────────────────────────────────────────────────────────┐
│Tunnel         Peer         Endpoint              Handshk   Rx b/s   Tx b/s State Allowed IPs           Rx total  Tx total│
│freebsd:wgl1   guest        (hidden)               1m 26s    43.3M     1.4M up    (hidden)               628 MiB   589 MiB│
│freebsd:wgl2   openbsd      (hidden)                   6s      925     1.0k up    (hidden)              2.55 KiB  2.87 KiB│
│local:wgl1     freebsd      (hidden)               1m 27s     1.4M    41.8M up    (hidden)               589 MiB   632 MiB│
│local:wgl3     openbsd      (hidden)                   8s     5.1k     5.1k up    (hidden)              13.6 KiB  13.7 KiB│
│openbsd:office site         -                       never        0        0 never (hidden)                   0 B       0 B│
│openbsd:wg0    p1           -                       never        0        0 never (hidden)                   0 B       0 B│
│openbsd:wgl2   freebsd      (hidden)                   6s      994      994 up    (hidden)              2.73 KiB  2.92 KiB│
│openbsd:wgl3   guest        (hidden)                   7s     5.0k     5.0k up    (hidden)              13.4 KiB  13.5 KiB│
└──────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┘
```

Every tunnel is `HOST:TUNNEL`. `guest` is the Linux server's own host name,
which is what the other end of a link calls its peer. `office` and `wg0` are
two tunnels the OpenBSD server already had, with no peer connected: `wg0`
there runs on the kernel's `wg1`, since `office` took `wg0` first, and
wgtraf shows it by its name all the same. `--private` hides endpoints and
addresses; it is how this screen can be shown at all.

## The tests behind it

Besides the triangle, each system runs wgtraf's own tests. At 0.18.0, none
failing:

| | The suite, system commands played by stand-ins | Against the real kernel |
| --- | --- | --- |
| Linux | 666 checks | 103 checks, `tests/wgtraf-live.sh`: a client in a network namespace |
| FreeBSD 15.1 | 663 checks | 70 checks, `tests/wgtraf-live-freebsd.sh`: a client in a VNET jail |
| OpenBSD 8.0 | 664 checks | the triangle above |
| Windows | 522 checks: the parts that need no terminal | wgtraf does not manage tunnels there |

The suite also passes on Python 3.8 and on 3.14, and the packages for
Fedora, RHEL 9 and 10, Debian and Arch build and install from the release's
tarball and run the suite as they build.

## What the triangle found

- **`wgtraf status --host a,b --interface wgl1` showed nothing.** With
  `--host` a tunnel is named `HOST:TUNNEL`, and the name asked for was
  compared with that. A bare name now means that tunnel on every host, which
  is what the two ends of a link need; `HOST:TUNNEL` still means the one.
- **A firewall that lets nothing in still links.** The Linux server's
  firewall (ufw) lets in SSH and nothing else, and no rule was added for the
  test. Each end of a link calls the other and keeps the link open with a
  keepalive, so the Linux side's own packets opened the way for the answers.
  That is enough for a pair with one open side; two closed sides would need
  the port let in at one of them, as `link` says when it ends.
- **A server's SSH port is not always free.** The test first reached the
  Linux server through SSH as well, from itself. Its SSH server refused some
  of those connections: machines guessing passwords from the internet were
  holding the places it keeps for connections not yet logged in
  (`MaxStartups`). `local` needs no connection; and where a host does drop
  one, the display names it in the title bar and tries again.

## What it does not show

- The three servers are close to one another: there is no distance, loss or
  address translation between them.
- The links carried IPv4 only, and nothing was routed through a machine to a
  network behind it (`--routes-a`, `--routes-b`).
- Nothing was restarted. Starting at boot was proven on FreeBSD by a reboot
  when the port was made, not in this run.
- Rate limits, a quota that holds a peer to a rate, and `--nat` exist on
  Linux only; the BSDs refuse them in words. A quota that suspends works on
  all three.
- Throughput was measured on one link of the three.
