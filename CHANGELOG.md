# Changelog

All notable changes to wgtraf. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.18.2] - 2026-12-21

No change to the program: where it can be had from.

### Packaging
- **A FreeBSD port** (`packaging/freebsd/net-mgmt/wgtraf`) and **an OpenBSD
  port** (`packaging/openbsd/net/wgtraf`), each built, checked by its
  system's own tools (portlint and the staging checks; portcheck), installed
  and run on that system, with the test suite as its test target. They
  install the program, its manual page and the documents, and say after
  installing what differs on that system and the cron line `due` needs.
- **Debian:** the package's one-line description is the one its bug has,
  and the changelog closes that bug; `lintian -I --pedantic` has nothing
  left to say. `test-build.sh` also makes the source-only upload.

## [0.18.1] - 2026-12-21

### Security
- **A removed tunnel left a second copy of its keys behind.** `remove`
  without `--purge` sets the file aside as `TUNNEL.conf.removed-DATE`, as
  it says; it also left `TUNNEL.conf.bak`, which nothing would ever look at
  again. That copy is now deleted with the tunnel, and `remove` says that
  the file it keeps holds the private key.
- **`check` names what is left of tunnels that are gone**: every
  `.conf.removed-DATE` file and every `.conf.bak` without its tunnel, with
  what it still holds (the private key, how many preshared keys) and
  whether others can read it.
- **A release can be verified from the repository.** The public half of the
  signing key is `docs/wgtraf-release-key.asc`; `SECURITY.md` has the
  fingerprint, the lines that verify a tarball and a tag, and where to
  report a vulnerability.

### Tests
- **Two checks pinged where the suite may not.** The checks of hosts
  pinging their peers were to be left out where the process may not ping,
  but the name that said so had come to mean something else further up the
  suite, so they ran, and failed, wherever an unprivileged build may not
  send an echo: COPR's builders, and Debian's. They ask afresh now. The RPM
  of 0.18.0 carried this as a patch (`0.18.0-2`).

### Packaging
- **Debian:** debhelper 14 with the single-binary sequence (the Makefile installs, and
  the `Depends` debhelper works out are no longer written by hand), policy
  4.7.4 without `Priority` and `Rules-Requires-Root`, a version 5
  `debian/watch` on the GitHub template, `debian/upstream/metadata`, the
  files laid out as `wrap-and-sort -bast` leaves them, and the changelog
  installed once. `test-build.sh` builds the source package on unstable
  and holds it to pedantic lintian, uscan, wrap-and-sort and autopkgtest.
- RPMs are in COPR (`kevinabauer/wgtraf`) for Fedora and EPEL 9 and 10.
- The systemd units name their manual page (`Documentation=`).

## [0.18.0] - 2026-12-21

The first release that runs on three systems: Linux, FreeBSD and OpenBSD.

### Added
- **FreeBSD.** wgtraf runs on FreeBSD 13.2 and later with the
  wireguard-tools package: tunnels and peers, the display, `watch`,
  `status`, `top`, events and metrics, usage and quotas that suspend,
  `doctor`, `check`, `undo`, start at boot through `rc.conf`. The files
  are in `/usr/local/etc/wireguard`. Not done there yet, and refused in
  words: `--limit`, a quota that holds to a rate, and `--nat`.
  Everything that differs between systems is asked of one object;
  nothing Linux does has changed. Tested on FreeBSD 15.1:
  the offline suite, and `tests/wgtraf-live-freebsd.sh` against the
  kernel with a real client in a jail.

- **OpenBSD, running.** Built on the same object as FreeBSD, and run on
  OpenBSD 8.0 with wireguard-tools 1.0.20210914 and Python 3.14: adding,
  changing, suspending and removing tunnels and peers, routes, preshared
  keys, `check`, `doctor`, ping, `status`, and starting at boot.
  - A tunnel's name is not its interface there. wg-quick runs tunnel
    `office` on the first free `wgN` and writes the name into that
    interface's description; `wg` knows only the `wgN`. wgtraf reads the
    descriptions as wg-quick does and asks `wg` by the kernel's name, so a
    tunnel called `wg0` that runs on `wg1` is still `wg0` everywhere in
    wgtraf.
  - Nothing on OpenBSD starts a wg-quick tunnel at boot, so `--boot` and
    `enable` keep a line of their own in `/etc/rc.local`.
  - Routes go in as wg-quick puts them: by the tunnel's own address.
    Routes have a priority there, and what a route in a tunnel's way means
    goes by it: at the tunnel's own priority the tunnel will not start, at
    a better one (a network the machine is on) it starts and the other
    route is the one used. `check` says which.
  - Rate limits, quotas that hold to a rate, and `--nat` are refused in
    words until they are built on pf.

- **Three systems in one deployment.** `tests/wgtraf-mesh.sh A B C` joins
  three machines in a triangle with three `wgtraf link` commands over SSH,
  checks handshakes, pings, a preshared key, suspend and resume, and the
  figures `status --host` and `top --host` give, and takes it apart again.
  Run with a Linux, a FreeBSD and an OpenBSD server: 24 checks, none
  failing. `docs/three-systems.md` is the record of it, with a diagram and
  what was measured; the README has OpenBSD's own section.

### Fixed
- **`--interface` with `--host` showed nothing.** With several hosts a
  tunnel is `HOST:TUNNEL`, and the name asked for was compared with that.
  A bare name now means that tunnel on every host (the two ends of a link);
  `HOST:TUNNEL` means the one. Found by the three-system run.
- **The display ends when its terminal has gone.** Where that is told by
  a signal it always did. FreeBSD only lets the reading of keys come back
  empty, and the display took that for nobody typing: closing its window,
  or the tmux session it was in, left it running unseen, and suspending
  peers over their quota as a running display does. Found on a FreeBSD
  box, with thirty-nine of them left behind by one afternoon's
  screenshots.
- On Linux too, `up` and `down` no longer wait on wg-quick's output
  through a pipe: a `PostUp` line that left a process running would have
  made wgtraf wait for it for ever, as FreeBSD's own wg-quick did.
- When wg-quick fails, the error shown is what went wrong and not the
  last command it ran to undo the tunnel.
- **Ping never timed an answer on the BSDs.** The kernel's receive time
  comes in a message whose kind is the option's own number on Linux and
  another on the BSDs: 2 on FreeBSD, 4 on OpenBSD, each asked of its
  kernel. Answers arrived and were all counted as untimed.

### Tests
- The suite runs on FreeBSD and on OpenBSD themselves. It begins as on
  Linux whatever machine runs it; commands only GNU has (`head -c`) are
  gone from it; the checks that ping stand-in peers on 127.9.0.x are
  left out where the loopback answers on 127.0.0.1 alone.

## [0.17.4] - 2026-12-20

### Added
- **`check` and `doctor` warn of a route that is in a tunnel's way.** Where
  a peer's AllowedIPs name a network that another device already has a
  route to, at the metric the tunnel's route would have, `wg-quick up`
  fails ("RTNETLINK answers: File exists") and takes the tunnel down
  again: it cannot start, at the next restart or the next boot. Confirmed
  on the kernel, as was that a route at another metric is no hindrance.
  0.17.3 left such a route alone when a change was applied; the file is
  now also looked at before a restart finds out. The note printed when a
  change meets such a route says the same.

## [0.17.3] - 2026-12-20

### Fixed
- **`peer set --no-psk` did not take the preshared key out of a running
  tunnel.** `wg syncconf` leaves a peer the key it has where the file gives
  it none (wireguard-tools 1.0.20210914, the current release; confirmed on
  the kernel). The file said no key, the kernel still asked for one, and
  the peer could not connect until a restart. The key is now taken away by
  name after every sync, for any peer whose file has none.
- **A route that another device already had was taken from it.** A peer
  whose AllowedIPs name a network this machine is itself on got that
  network's route by `ip route replace`, and the machine lost its way to
  its own network. Such a route is now left where it is, and the command
  says so. A route to the same network at another metric is not in the
  way and is added as before.
- **Options saved under `sudo` belonged to root.** Where sudo keeps the
  caller's HOME, the display run as root wrote `options.json` into the
  caller's home as root's file, and the caller could no longer change
  their own options. The file, and any directory made for it, now belong
  to the owner of the directory they are put in. The owner is set on the
  new file before it has its name, and a link is never followed.
- **The copy kept for `undo` was not a copy.** A file with Windows line
  ends was kept, and put back, with Unix ones. The copy is now the file
  byte for byte, and `undo` puts back just that.
- **The `blue` theme on a terminal with eight colours** showed trouble as
  red on blue, which cannot be read. It is white on red there, and a
  question or an error on the status line is a red bar.

### Documentation
- **The manual page says what every option does.** It named sixteen of the
  seventy-five options nowhere (those that shape a peer's configuration,
  `--name-b` and `--port-b` of `link`, the display's `--sort`, `--filter`,
  `--dump` and others) and listed many more without a word on them. Every
  command's options are now described, with new sections on the events,
  the environment and each exit status, and the notes kept in a tunnel's
  file are all listed. A test compares the page with the program: an
  option, a value to choose from, an event, a variable or a note that the
  page does not name fails it.

### Tests
- A terminal with eight colours, one with none, and one with too few
  colour pairs for a theme (made with `tic`) are each drawn for real.
  The fallback to the theme without colours had never been run.
- On the kernel: a preshared key given and taken away again without a
  restart, and a route that belongs to another device left with it.

## [0.17.2] - 2026-12-19

### Added
- **A warning when a tunnel's file is a symbolic link.** wgtraf writes a
  change as a new file put in the old one's place, so a link is replaced by
  a file and what it pointed to is left as it was, unchanged and unread from
  then on. Every command a person runs now says so on stderr as it starts,
  the display says it on its status line as it opens, `wgtraf check` lists
  it as a warning, and the change that replaces the link says that it did.
  `due`, `watch`, `feed` and `limits`, which run unattended, stay quiet
  until that change.

### Fixed
- **`undo` after `peer rekey` started the peer's usage count again.** The
  count is kept under the peer's key; undo put the old key back and left the
  count under the new one, where the next tick threw it away. A peer that
  gets its earlier key back (and its new one again, by a second undo) now
  keeps its count.
- `peer rekey` lost what the peer had used since the last count, up to a
  minute's traffic: it is counted before the old key leaves the kernel.
- **A file or directory that could not be read gave a page of traceback**
  where 0.16 gave one line with "(wgtraf needs root)". The handler was
  dropped by mistake in 0.17.0, and no test noticed. It is back, with a
  test.

## [0.17.1] - 2026-12-19

### Fixed
- The pipes of a connection to another host were left for the interpreter
  to close when the connection was dropped and made anew, and so was the
  standard input of a command that ended without reading it. They are
  closed at once. Found by running the tests with Python's warnings on.

## [0.17.0] - 2026-12-19

A review of the whole program before its first public release: five
independent readings of the code, each finding checked against the running
program, and the tests' coverage measured. What follows is what they found.

### Fixed: a running tunnel
- **A change applied to a running tunnel reset what its file does not say.**
  `wg syncconf` sets the listening port, the firewall mark and the private
  key from the file even where the file has none: to nothing. A tunnel that
  routes everything has its mark from wg-quick, not from its file, so adding
  or suspending a peer on it (or an expiry, by itself) cut it off until it
  was restarted; a tunnel with no `ListenPort` got a new port. What the
  running tunnel has is now carried over.
- `resume TUNNEL`: if the tunnel would not come up, the file no longer said
  it was suspended and a timed resume was not tried again. `suspend TUNNEL`
  likewise marks the file only once the tunnel is down.
- A file that names a routing table (`Table = 1234`) has its routes put in
  that table, not in the main one.
- Rate limits: with overlapping networks (a peer that routes everything
  beside ordinary peers) a packet could be counted against the wrong peer's
  limit. Filters are now asked longest prefix first, and a peer without a
  limit inside a limited network is let through.

### Fixed: files
- **An imported file could hide a command.** A line marked `#suspended#`
  above a suspended peer was taken for part of that peer and written without
  its mark when the peer was resumed: a hidden `PostUp` would then run as
  root, past `import`'s check for such lines. Only comments are taken so.
- A key written `Private Key = ...` (wg allows the space) was shown in clear
  by `--dry-run`.
- A key given twice in a file: the last one counts, as it does for wg.
- A command that changed nothing could still rewrite a file with Windows
  line ends, and so overwrite the copy kept for `undo`.
- Files are flushed to disk before they replace the old one.
- The next free address is no longer one inside a network routed to another
  peer.
- One very long line (from another host, say) could stall the program for
  minutes.

### Fixed: quotas
- A peer held to a rate whose rule was changed to `--over suspend` was set
  free instead of suspended.
- Where the kernel would not take a rate (no `tc` installed), the file said
  the peer was held when it was not. `--limit` and `--quota` now say at once
  when `tc` is missing.
- A peer within its quota again but expired meanwhile, or with a timed
  suspension that ran out while it was over its quota, produced an error
  every minute.
- A peer suspended for its quota and then suspended by hand is no longer
  resumed by a new month.
- A clock that is plainly wrong (a machine just started, before its clock is
  set) no longer starts every period again and lets everybody go; the units
  now wait for the clock.

### Fixed: adding and changing peers
- `peer add` and `peer rekey` checked `-o`, `--client-allowed-ips` and
  `--client-dns` only after the peer was saved; a mistake there lost the new
  private key, which exists nowhere else. Everything is checked first, and
  if the running tunnel refuses the change the configuration is handed over
  all the same.
- `peer add --allowed-ips NET` with a generated key left the peer's own
  address out of its AllowedIPs, so its traffic was dropped.
- An empty peer name matched a peer that has no name: `peer remove wg0 ""`
  removed it.
- `link` waited a minute and failed when one end was this machine under its
  own name. Ctrl-C half way now removes what was made, and the message says
  what was in fact removed.
- `usage --json` and `stale --json` print JSON alone on stdout.

### Fixed: the display
- **A confirmation could be answered before it was seen**: keys typed ahead
  or pasted (`Dy`) removed a peer. A question is now answered only by a key
  pressed after it has been on the screen for a moment, and not at all on a
  screen too small to show it.
- A new peer's configuration, shown once, is no longer closed by Enter (the
  key that made it, pressed twice): Esc or q.
- The detail page stays on the peer it was opened on.
- At a prompt, what is typed is always in sight.
- Saving a configuration never fails because a file of that name exists.
- Starting with `--theme` or `--private` and then changing another option no
  longer saved those as well.
- The display starts under a locale the machine does not have, ends cleanly
  on SIGTERM and SIGHUP, says so when it has no terminal, and does not stop
  watching when the tunnels' directory cannot be written or another wgtraf
  holds its lock.

### Fixed: watching
- With `--host`, every tunnel of another host was reported as coming up at
  each start; a host that went silent kept its last figures for ever, with
  nothing said. A silent host is now marked `no news`, said once, left out
  of the metrics, and its connection made anew.
- A tunnel restarted between two looks produced an event of no known kind,
  which no notification passed on; a peer that reconnected and left again
  during a gap was reported as rekeyed.
- `--on-event` with a command that cannot be run is refused at the start,
  and a command that fails later is said.
- A key pressed just after a sample showed every rate as nothing.
- `monitor --dump` and `top --json` take `--private`.
- `--dry-run` with `--host` was a real run on the other host.

### Changed
- Options are no longer accepted by their first letters (`--s` for
  `--suspend`).
- The default SSH command adds `ServerAliveInterval`, so that a dead
  connection is noticed.
- A fault inside wgtraf is one line and exit status 2; `WGTRAF_DEBUG=1`
  shows where.

## [0.16.1] - 2026-12-18

### Fixed
Found by looking at every theme in a real terminal:
- The selected row and, in `green`, the title bar were bold black on a
  coloured bar, which most terminals draw as dark grey: hard to read in
  `blue` and `dark`, unreadable in `green`. Black is now never bold-brightened.
- `light`: rows that are up were a pale green on white, and headings grey.
  With 256 colours the theme now uses a dark green, red and magenta.
- `blue`: rows that are down were pure red on blue; with 256 colours they are
  a lighter red that can be read.
- `green` and `mono`: a row that is down was a reverse bar, like the row
  under the cursor. Down is now bold and underlined, a warning underlined.
- The options page cut off the longer descriptions on an 80-column screen.

## [0.16.0] - 2026-12-18

### Added
- **`link --psk`**: a preshared key for a link. The first end makes it and
  the second is handed it over the SSH connection on its standard input, so
  it is on no command line at either end and in nothing `link` prints.
- **`peer add --psk-stdin`**: add a peer with the preshared key the other
  side made, read from standard input.
- **Rates in bytes**: `--limit`, `--over` and `--alert-rate` take bytes a
  second when written with a capital B (`2MB`, `500kB`). What is kept is the
  rate in bits, as before. With rates shown in bytes, a peer's rate limit on
  its detail page is in bytes too.

### Changed
- A rate written `10MB` used to be read as ten megabits; it is now ten
  megabytes. `10M`, `10Mb` and `10Mbit` are megabits as before.

### Fixed
- Privacy mode: a message on the status line about a peer with no name
  showed the start of its key, and one quoting a public key showed the key.
  Both are hidden now, and a time of day in a message is no longer taken for
  an IPv6 address.

## [0.15.0] - 2026-12-18

### Added
Three more options on the options page (`o`), each also settable for one
run from the command line:
- **Rates in bits or bytes** a second (`--rates bits|bytes`), in every table
  and figure, with the column headings to match.
- **Privacy** (`--private`): endpoints, addresses and public keys are hidden
  on every page, in events and in saved screens, and a peer with no name is
  shown as `(unnamed)`. For a screenshot or a shared screen.
- **Bell** (`--bell off|bell|flash`): the terminal rings, or flashes, when a
  tunnel goes down, a peer stops answering, or one goes over its quota.

`--rates` and `--private` also work with `status` and `top`, where
`--private` hides the same things in `--json` output.

## [0.14.0] - 2026-12-18

### Added
- **Five themes** for the display: `blue` (as before), `dark`, `light`,
  `green` and `mono` (no colours at all).
- **An options page**, `o`: choose the theme, see at once how it draws each
  kind of thing, and have the choice remembered (in
  `~/.config/wgtraf/options.json`). `--theme NAME` sets one for a single run.

## [0.13.1] - 2026-12-18

### Security
The three things left open by the review:
- wgtraf changes nothing in a tunnels' directory that does not belong to
  root or that others can write to (it only warned, in `check`), and says
  how to put that right.
- The `PostUp` line for rate limits now names the directory when it is not
  `/etc/wireguard`, so that limits on tunnels kept elsewhere also survive a
  restart.
- A new peer's configuration, with its private key, is cleared from the
  display after five minutes if the page is still open.

## [0.13.0] - 2026-12-18

### Added
- **Prometheus metrics** for `watch` and the display:
  `--metrics-listen [ADDR:]PORT` serves them over HTTP at `/metrics` (on this
  machine only unless an address is given), `--metrics-file PATH` keeps them
  in a file replaced in one step, `--metrics-interval` sets how often.
  Tunnels up and suspended, peers by state, and for each peer whether it is
  up, suspended or held, its latest handshake, the kernel's byte counters,
  its quota and what it has used, its ping time and loss, plus a count of
  events by kind. Peers are labelled by name; no key is exported.

## [0.12.0] - 2026-12-18

### Added
- **`wgtraf link HOST-A HOST-B --network NET`** joins two machines by a
  tunnel made at both ends in one go: addresses from the network, each end
  the other's peer with its endpoint and a keepalive, optionally networks
  behind each end (`--routes-a`, `--routes-b`), `--up` and `--boot`. Hosts
  are reached over SSH as for `--host`; `local` is this machine. Each end
  makes its own key and only public keys cross. A failure part-way removes
  what had been made.
- `wgtraf add` says which UDP port the new tunnel listens on.

### Verified on the real system
- A link between the host and a second network namespace: both ends up, a
  handshake at each, ping across, and the far end's network routed in.

## [0.11.0] - 2026-12-18

### Added
- **`wgtraf undo TUNNEL`**, and `U` in the display: the tunnel's file goes
  back to what it was before the last change, the running tunnel follows
  (peers, routes, rate limits), and undoing again puts the change back. It
  says when what it restored needs a restart. A change that retired a key
  cannot be undone, because the file with the old key is not kept.

## [0.10.0] - 2026-12-18

### Added
- **Soft quotas.** A peer that reaches its quota is now held to a low rate
  instead of being cut off: 1 Mb/s by default, `--over RATE` to choose
  (`--over 2M/512k`), `--over suspend` for the old behaviour. Its own rate
  limit still applies where it is lower.
- **Warnings on the way:** at 80% and 95% of a quota `wgtraf due` says so
  once, and `watch` and the display get a `quota` event (also at 100%).
- `usage` and the display show the rate a peer is held to and why.

### Changed
- **A quota no longer suspends by default.** Existing `# Quota` notes now
  hold the peer to 1 Mb/s when it is over; add `--over suspend` to a peer to
  keep suspending it.

### Verified on the real system
- 20M quota with `--over 4M`: warned at 8x%, held at 100%, 3 to 4 Mb/s
  measured while held, full speed again after the count was reset.

## [0.9.3] - 2026-12-18

The first version run against a real kernel: Debian 13, Linux 6.12,
wireguard-tools 1.0.20210914, with real clients in a network namespace.

### Added
- **`tests/wgtraf-live.sh`**, the test against the real thing: 63 checks of
  wgtraf against the kernel's own word (`wg`, `tc`, `nft`, `systemctl`,
  iperf3), on a machine that can be broken. It found everything below.
- `wgtraf doctor` knows `ufw`: it says when the tunnel's port is not allowed,
  when nothing arriving from the tunnel is, and, with NAT, when forwarding
  from it is not, each with the command that allows it.

### Fixed
- **Ping times were wrong.** On a fast path the answer is back before the
  send call returns, and the send time was taken after it, giving 0 ms; and
  the kernel does not time what a socket receives in its first moments,
  which gave a round trip of exactly one sampling interval. The send time is
  now taken first, the first answers on a new socket count as answers but
  are not timed (shown as `ok`), and `status --ping` takes three samples so
  that a time is there to show.
- **`set --nat off` left the tunnel masquerading:** the line that removes
  the nftables table had just left the file, so nothing removed it. The
  table is now deleted at once.
- With `--host`, a long host name pushed the tunnel's name out of the
  tables. The login name is no longer shown and the host is what is cut.

### Verified on the real system
- Peers added, suspended, resumed and rekeyed without restarting the tunnel.
- Rate limits: 20M/5M asked for, 19 and 4 Mb/s measured, on a tunnel that
  carries 5 Gb/s without; they survive a restart through the `PostUp` line.
- A quota suspends at the next `due` and releases on reset.
- `--nat`: a full-tunnel client reaches the Internet through the host.
- systemd: enable, up, down, suspend and resume of a tunnel.
- `--host` over real SSH, including a change made from the display.

## [0.9.2] - 2026-12-18

### Security
The rest of the review of the whole program. None of these let another
machine run a command here; several let a file from elsewhere, or a hostile
`--host` machine, do harm.

Files and arguments:
- Rewriting a tunnel's file could turn a comment into a live line: a
  `#suspended#` mark was honoured outside a suspended block, and a line was
  split at characters (U+2028 and others) that wg-quick does not split at.
  A file from elsewhere could carry a `PostUp` that only appeared after
  wgtraf saved it. Files are now read line for line as wg-quick reads them.
- `--address`, `--ip`, `--allowed-ips`, `--dns` and `--client-dns` could carry
  a line break into the file (through an IPv6 scope, or unchecked DNS text)
  and with it a `PostUp` line. They are now checked, and no setting can be
  written with a control character in it.
- `import` leaves out wgtraf's own notes (`Suspended`, `Resume`, `Held`), which
  could have had the timer bring a tunnel or peer up later, and refuses a
  file with a line it cannot account for.
- A section or key spaced the way `wg` accepts (`[ Peer ]`, `Public Key`)
  is now seen, so no peer can be in a file without being listed.
- A peer whose `PublicKey` is not a key is not a peer: it could have been
  taken for an option when acted on from the display.
- A new peer's configuration is not saved into the tunnels' directory, and
  `-o` never replaces a file. Saved screens are readable by their owner only.
- No backup is kept of a file whose key or preshared key was just retired.
- systemd units are named in full (`wg-quick@NAME.service`); NAT table names
  of tunnels differing only in punctuation no longer collide; the lock file
  is not opened through a link; the units run with `UMask=0077` and
  `NoNewPrivileges`.

Other hosts (`--host`):
- One crafted note in a served file (`# Quota` with an enormous or zero
  value, a malformed `# Limit`), an impossible handshake time, or samples
  timed a nanosecond apart could stop the display, `watch`, `status` and
  `top`. Such values are now refused or ignored, and the display and `watch`
  survive data nobody foresaw: it becomes a line in the title bar.
- Broken characters (lone surrogates) and text-reversing marks are removed
  along with control characters from everything that is shown or logged.
- A host could flood the event list and the `--on-event` queue and so hide
  another host's trouble. Events are now capped per tunnel and per host each
  sample, with one line saying how many were left out, and trouble takes
  the place of routine events when the queue is full.
- Memory and time are bounded: at most 256 tunnels and 5,000 peers are
  taken from one host, served files are limited in size, parsing no longer
  slows quadratically, the output of a command run on another host is read
  with a limit, and only the newest lines of a feed are tried.
- With `--ping`, this machine pinged any address a host listed for its
  peers. It now pings only its own tunnels' peers.
- A ping answer is only counted from the address that was asked.
- A change is routed to a host by the tunnel's place in the command, and
  refused if that host is not on the screen; an IPv6 host name is no longer
  split at its first colon.

### Fixed
- Operator mistakes that ended in a traceback are now one-line errors: an
  unbalanced quote in `--on-event`, a `--replay` time that is not a number,
  a duration or quota with an absurd number of digits.

## [0.9.1] - 2026-12-18

### Security
From a review of the whole program:
- `wgtraf import` refuses a file with `PreUp`, `PostUp`, `PreDown` or
  `PostDown` lines, which wg-quick runs as root, unless `--allow-hooks`.
- The `PostUp` line for rate limits quotes the program's path, and is only
  written when that program and its directory can be changed by root alone.
- A tunnel name may no longer start with `-`, `.`, `=` or `+`, so it cannot be
  taken for an option by the commands it is passed to.
- The stripped copy of a tunnel's file given to `wg syncconf`, which holds
  the private key, is made in the tunnels' own directory, not in `/tmp`.
- `wgtraf feed` sends only what another machine needs to show a tunnel
  (names, public keys, addresses, wgtraf's notes), no longer the whole file
  with its key values hidden: a key left in a commented-out line, or a
  secret in a `PostUp` line, no longer leaves the host.
- `--dry-run` hides key values in commented-out lines too.
- `wgtraf check` warns when the tunnels' directory does not belong to root
  or can be written to by others.

## [0.9.0] - 2026-12-18

### Added
- **Names beyond ASCII in the display:** a peer's name can be typed in any
  script at the prompts and in the filter, and the tables, events and detail
  page stay aligned beside names whose characters are two columns wide
  (Chinese, Japanese, Korean) or combine with the one before.

### Changed
- A saved screen (F2) is written from wgtraf's own record of what it drew,
  not read back from the terminal library, which could not return wide
  characters.

## [0.8.0] - 2026-12-18

### Added
- **Ping across hosts:** with `--host`, `--ping` and `g` have each host ping
  its own peers and report; `loss` and `reply` events come through too.
- **`add --nat`** and **`set --nat on|off`:** let a tunnel's peers out to the
  Internet through the host (forwarding, and an nftables table of the
  tunnel's own, put in place by `PostUp` and removed by `PostDown`).
- **`peer rekey`** gives one peer a new key pair and prints its new
  configuration (`e` then `k` in the display); **`rekey`** gives the tunnel
  itself a new key and names the peers to tell.
- **`wgtraf stale`** lists peers that have not connected for `--days`
  (default 90), or never; `--suspend` suspends them. The latest handshake of
  every peer is now remembered across tunnel restarts.
- A man page, `wgtraf(1)`; `make install` installs it, `make install-units`
  the systemd units, `make dist` the release files.
- Package descriptions for RPM, Debian and Arch, and
  `packaging/test-build.sh` to build and test them in containers.

### Security
- A counter in a dump made of digits other than 0 to 9 (which Python calls
  digits but cannot convert) no longer raises.

### Not yet verified
- The packages have not been built. The `nft` commands of `--nat` have not
  been run on a real system.

## [0.7.2] - 2026-12-17

### Security
- Numbers from a `--host` machine are checked too: `NaN`, `Infinity`,
  negative values and numbers too large to work with are refused in a
  sample, and a counter in a dump that is not a whole number of sane size
  counts as nothing. Before, such a value could stop the display.

## [0.7.1] - 2026-12-17

### Security
- A host given with `--host` is no longer trusted with the terminal or with
  memory. Control characters are taken out of everything another host sends
  (its samples, its error messages, the output of commands run there) and
  out of peer names read from files, so that nothing can send escape
  sequences to the terminal. A sample is checked for shape and for tunnel
  names that are tunnel names. A feed that sends more than 4 MiB without the
  end of a sample is cut off and retried later, instead of being held in
  memory.

### Fixed
- A test that failed when the clock's second ticked over during it.

## [0.7.0] - 2026-12-17

### Added
- **Several servers in one screen:** `--host a,b` for `monitor`, `watch`,
  `status` and `top` shows the tunnels of other machines, reached over SSH,
  as `HOST:TUNNEL`, with the flow, top users and events of all of them
  together. `local` in the list is this machine. Changes made in the display
  run on the host the tunnel is on.
- **`wgtraf feed`**, which `--host` runs on each machine: a sample a line as
  JSON, with the private and preshared keys taken out.
- `--ssh` and `--remote-wgtraf` to say how the other machines are reached and
  how wgtraf is run there.

### Changed
- Rates are worked out per tunnel against the time of its own sample, which
  is what lets hosts with different clocks share a screen.

## [0.6.0] - 2026-12-16

### Added
- **`wgtraf doctor TUNNEL [PEER]`** looks for why a tunnel or a peer is not
  working, in the order things usually go wrong, and says what to change.
- **Ping:** `g` in the display, and `--ping` for `monitor`, `watch` and
  `status`, ping the peers that are up through the tunnel: a Ping column
  (and Loss where there is room), more on the detail page, and `loss` and
  `reply` events for a peer that stops answering although its handshake is
  recent. No external `ping` is used.
- **`wgtraf apply TUNNEL`** brings a running tunnel in line with a file that
  was edited by hand.

## [0.5.0] - 2026-12-16

### Added
- **Managing from the display:** `a` adds a peer and shows its configuration
  once (`w` saves it to a file, `c` shows a QR code); `e` changes the selected
  peer's name, rate limit, quota or expiry; `D` removes it; `u` takes a tunnel
  down or brings it up; `R` restarts it. Each asks first.
- `?` (or `h`) lists the keys; `j` and `k` move the cursor like the arrows.

### Changed
- `D` and `R` are no longer the same as `d` and `r`: `D` removes a peer and
  `R` restarts a tunnel.

## [0.4.0] - 2026-12-16

### Added
- **Quotas:** `peer add|set --quota SIZE[/PERIOD]` (per day, week or month,
  or in total). `wgtraf due` counts what each peer has used and suspends one
  that has reached its quota; it comes back when the period turns, the quota
  is raised, or its count is reset.
- **`wgtraf usage`:** what every peer has used this period, quota or not;
  `--reset PEER`, `--json`. The traffic page gains Used, Quota and Limit
  columns where there is room, and the detail page shows them.
- **Rate limits:** `peer add|set --limit RATE[/RATE]`, enforced by the
  kernel (policers on the tunnel's `clsact` hook), set up by wgtraf and by a
  `PostUp` line it keeps in the tunnel's file. `wgtraf limits TUNNEL` puts
  them in place again; `--show` prints the kernel's counters.

### Not yet verified
- The `tc` commands for rate limits have not been run on a real tunnel.

## [0.3.0] - 2026-12-16

### Added
- **Expiry:** `peer add --expires WHEN` and `peer set --expires WHEN|none`.
  A peer whose date has passed is suspended (kept in the file), and `resume`
  refuses it until it has a new date.
- **Timed suspension:** `suspend TUNNEL [PEER] --for WHEN` brings the peer or
  tunnel back by itself. In the display, `x` and `X` offer an hour (`h`) and a
  day (`d`) besides "until resumed" (`y`).
- **`wgtraf due`** does what has come due; `--list` shows the schedule. It is
  run by the timer in `contrib/`, by `wgtraf watch`, and by the display while
  it is open.
- `peer list` shows the expiry date and why a peer is suspended; so does the
  detail page.
- A lock on the directory while a file is changed, so that the timer, the
  display and a command never write over each other.

## [0.2.0] - 2026-12-16

### Added
- **`wgtraf watch`:** the monitor without the display, made to run as a
  service: one line per event on stdout (`--quiet` for none).
- **`--on-event CMD`** runs a command once per event, without a shell, with
  the details in `WGTRAF_*` environment variables; **`--syslog`** logs them.
  `--notify` chooses the events (default: all but `rekey` and `idle`).
- **`--alert-rate RATE[:SECONDS]`:** `rate` and `rate-ok` events when a peer
  stays at or above a rate; the display's title bar counts the peers over it.
- `contrib/wgtraf-watch.service`, a systemd unit.

### Changed
- Events carry the peer's public key.

## [0.1.0] - 2026-12-16

First version.

### Added
- **Tunnels:** `add`, `import`, `set`, `remove`, `up`, `down`, `restart`,
  `enable`, `disable`, `list` and `check`, working on the wg-quick files in
  `/etc/wireguard` (or `--dir`).
- **Peers:** `peer add`, `peer remove`, `peer set` and `peer list`. `peer add`
  picks the next free address, makes the peer's keys and prints its
  configuration (`-o FILE`, `--qr`), or takes the peer's own `--public-key`.
  Changes reach a running tunnel through `wg syncconf`, with routes for
  networks behind a peer added and removed.
- **Suspend and resume** for a peer (out of the running tunnel, kept in the
  file as `#suspended#` lines) and for a tunnel (down, and not started at
  boot until resumed).
- **Monitor page:** tunnels, peers and a live list of events (handshakes,
  peers going idle or down, roaming, peers added, removed, suspended).
- **Traffic page:** overall flow with peak, average and history, flow by
  tunnel, and the top users; `x` suspends or resumes the selected user and
  `X` the whole tunnel, after asking.
- **Peer detail page**, sorting, filtering, pause, reset, and F2 to save the
  screen as text.
- `status` and `top` print the same figures as text or JSON; `monitor --dump`
  prints one line per event.
- `--dry-run` on every command; `--replay` to show a recording instead of
  the running tunnels.
