# Changelog

All notable changes to wgtraf. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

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
