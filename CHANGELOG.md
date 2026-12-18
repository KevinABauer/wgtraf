# Changelog

All notable changes to wgtraf. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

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
