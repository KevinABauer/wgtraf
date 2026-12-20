# wgtraf: design notes

Why things are the way they are, and the traps that cost time.

## Shape

- **One file, standard library only**, like dnstraf: it has to run on a bare
  server with nothing but Python 3 (3.8 and later) and wireguard-tools.
- **No state of its own.** The wg-quick file is the only record. Peer names,
  the public endpoint and DNS for generated configurations, and the suspended
  marks are comments in it, so a tunnel can still be run with plain `wg-quick`
  and edited by hand, and removing wgtraf loses nothing.
- **It drives `wg`, `wg-quick`, `ip` and `systemctl`** rather than speaking
  netlink. Every call goes through `run()`, which is what `--dry-run` and the
  tests hook.

## The file editor (`Section`, `Conf`)

- A file is kept line for line in sections; reading and writing it back is
  byte-identical apart from trailing whitespace. Unknown keys and comments
  are never touched.
- Comment lines directly above a `[Peer]` header travel with that peer (they
  are its name in hand-written files, and should go when the peer goes).
- A suspended peer is its whole block with `#suspended# ` in front of every
  line. It was chosen over moving the block to another file because wg-quick
  ignores it, the address stays visibly reserved, and one `sed` undoes it.
- `Conf.stripped()` is the equivalent of `wg-quick strip`: only the keys `wg`
  itself knows, and no suspended peers. It goes to `wg syncconf` through a
  temporary 0600 file, so a change never restarts the tunnel.

## Applying a change to a running tunnel

`apply()` runs `wg syncconf`, then does the one thing wg-quick does at start
that syncconf does not: routes for AllowedIPs outside the tunnel's own
networks (`ip route replace` for new ones, `ip route del` for those no longer
wanted, nothing when `Table = off`). A change of a default route (`/0`) is
only announced, because wg-quick's policy routing for it is set up at start:
`wgtraf restart` applies it. Address, MTU and DNS changes likewise need a
restart, and `set` says so.

## Suspending a tunnel

Down, plus `# Suspended = yes` in `[Interface]`. If the tunnel was enabled at
boot the unit is disabled and the mark is `boot`, so that resume can enable
it again. `up` refuses a suspended tunnel so that "suspended" cannot be undone
by accident.

Tunnels enabled at boot are started and stopped through
`systemctl start|stop wg-quick@NAME`, not `wg-quick` directly, so that
systemd's idea of the unit stays true. systemd's unit only reads
`/etc/wireguard`, so with `--dir` elsewhere wgtraf never calls systemctl.

## Things that happen later

Expiry dates and the end of a timed suspension are comments in the file
(`# Expires`, `# Resume`, UTC). There is no daemon keeping time: `due()` reads
the files and does what has come due, and is called by `wgtraf due` (from a
timer), by `watch`, and by the display every 30 seconds. All three may run at
once, which is what `Lock` is for (`flock` on `.wgtraf.lock`, re-entrant
within a process, skipped where the directory does not exist yet).

An expired peer keeps its `# Expires`: that is how `resume` knows to refuse it
and how the screens know why it is suspended, with no second mark to keep in
step. `peer set --expires` does not resume it by itself, since the file does
not say whether expiry was the only reason it was suspended.

## Quotas

`account()` is called from `due()`. It reads `wg show all dump`, adds the
difference from the counters it saw last time to each peer's count for the
current period, and writes `.wgtraf-usage.json` if anything changed. A
counter lower than last time means the tunnel restarted and counts whole; a
peer seen for the first time only sets the baseline. A peer over its quota is
suspended with `# Held = quota`, which is what lets it be released
automatically later (a peer suspended by hand is never released by a new
month). This is the one piece of state outside the tunnel files, because
usage has to outlive the kernel's counters; losing it loses the counts and
nothing else.

Counting is by polling, once a minute from the timer or every 30 seconds
under `watch` or the display, so wgtraf spends next to nothing on it; the
price is the overshoot and restart gap described in the README.

## Over a quota

Cutting a peer off is a blunt answer to "has used a lot", so the default is
to hold it to a low rate (`# Over`, 1 Mb/s unless it says otherwise) and to
have said so at 80% and 95%. Holding is the rate-limit machinery again:
`# Held = throttle` on the peer, and `rate_of()` gives the lower of the
peer's own limit and the over-quota rate each way, so everything that
applies limits (the `tc` rebuild, the `PostUp` line, the screens) needs to
know nothing more. `# Held = quota` remains for a peer that was suspended
for it (`--over suspend`): the two marks are different so that a peer held
to a rate and then suspended by hand is not resumed by a new month.

The warnings are remembered in the usage file (`warned`), so that the timer
says each once; the monitor keeps its own mark per peer for its events.

## Rate limits

Policing, not shaping: `tc qdisc add dev IF clsact`, then per peer address a
`flower` filter on `egress` (dst_ip, what the peer downloads) and on `ingress`
(src_ip, what it uploads), each with `action police`. No class tree, no IFB
device, nothing to tear down but the one qdisc, and all the work is in the
kernel. Details that matter:

- A peer's filters share one policer per direction through `index`, so its
  IPv4 and IPv6 addresses and any networks behind it draw on one allowance.
  The index is a CRC of tunnel, key and direction: police indexes are global
  to the network namespace, not per device.
- `mtu 65535`: the tunnel hands `tc` packets already merged by GRO and GSO.
  With the policer's default (about 2 kB) everything larger counts as over
  the rate and is dropped, which strangles a fast connection.
- `burst` is a quarter of a second at the rate, at least 64 kB, so that TCP
  can ramp up without the policer cutting every window.
- The whole set is rebuilt (qdisc deleted and made again) on every change. It
  takes milliseconds and means there is never a stale filter to find.
- `wgtraf limits` takes no lock: it is called from `PostUp` while
  `wgtraf up` holds it.
- The `PostUp` line ends in `|| true`, because wg-quick tears the tunnel down
  again if a `PostUp` fails.

## Keys

Private keys are 32 random bytes from the kernel, clamped; public keys are
computed with an X25519 written here from RFC 7748 (checked against the RFC's
vectors in the tests). It is not constant-time, which matters for a server
doing handshakes and not for making a key once on the machine that owns it.
Doing it here means generating a peer needs no `wg` binary and the tests need
no WireGuard.

A generated peer's private key is printed (or written with `-o`) once and
kept nowhere. That is deliberate: a server that keeps its clients' private
keys can impersonate them.

## The monitor

- The source is `wg show all dump`, polled once a second by default. That
  output carries the private and preshared keys; `parse_dump()` drops them at
  once and keeps only "has a preshared key".
- `Monitor.update()` turns consecutive dumps into rates, session totals and
  events. Counters that go backwards mean the tunnel restarted, and count as
  no traffic rather than a huge negative rate.
- Peer state comes from the latest handshake: WireGuard makes a new one about
  every two minutes while there is traffic, so three minutes without one
  means the session has lapsed. That is `idle` unless this side sends
  keepalives, in which case there should have been one and the peer is `down`.
- The first sample is a baseline: no rates and no events, so starting the
  monitor does not report every existing peer as new.
- A tunnel coming up or going down is one event, not one per peer.

## Alerts

`Notifier` is dnstraf's, cut down: syslog, and a command run once per event
with no shell and the details in the environment (nothing from a peer ever
reaches a command line). Commands run in the background, four at a time, with
a bounded queue and a timeout, so a hook that hangs cannot stall the monitor.
The monitor keeps two lists of events: `events` for the screen, and `fresh`,
which `take()` empties, for whoever passes them on.

## Several hosts

`--host` does not read other machines' files or run `wg` on them: it runs
`wgtraf feed` there, once, over one long-lived `ssh` per host, and reads a
line of JSON a sample. The feed is the dump with the keys hidden
(`hide_dump`) and the files with theirs redacted, so the receiving side can
build the same `Conf` objects and feed the same `Monitor` as for local
tunnels, and no key is ever sent. It does mean wgtraf must be installed on
every host, which also keeps the two ends agreeing about the format.

- `HostFeed` never blocks: the pipes are non-blocking and `poll()` takes
  whatever whole lines have arrived, keeping the newest. A feed that ends is
  restarted with a growing delay; its last sample stays on the screen and its
  last line of stderr goes in the title bar.
- Samples from different hosts arrive at different moments and carry their
  host's clock. `Monitor.update()` therefore takes a `times` map and works out
  each tunnel's rates against the time of its own previous sample; a sample
  it has already seen is skipped, or the same bytes would count twice and
  every other rate would read zero. Handshake ages use the host's clock too.
- Tunnel names become `HOST:TUNNEL`. `named()` gives the Tunnel column the
  room, taken from Peer and Endpoint, so that the tables still fit 80
  columns.
- A change made in the display is already a wgtraf command line
  (`run_command`); for a tunnel on another host the same list is quoted and
  run there over `ssh` (`Sources.run`). Nothing about a host's files is
  decided on the machine with the screen.
- Host names are checked against a strict pattern before they reach `ssh`,
  so that a "host" beginning with a dash cannot become an ssh option.
- Another host is not trusted. `feed_sample()` takes a line apart and keeps
  only what has the right shape; `parse_dump()` drops lines whose tunnel is
  not a tunnel name or whose key is not key-like; `clean()` removes control
  characters from every string that came from elsewhere, including a host's
  stderr and the output of a command run there, so that a compromised or
  merely odd host cannot write escape sequences to an administrator's
  terminal. `HostFeed.MAX` bounds what is read and held per host. Numbers
  are bounded as well (`sane()`, `_int()`): JSON allows `NaN`, `Infinity` and
  integers of any length, and any of them reaching a rate or a `%d` would
  raise in the middle of drawing.
- `due()` is only run for the local machine: each host does its own timed
  work from its own timer or `watch`.
- Ping is done where the tunnel is: `feed --ping` runs a monitor and a
  prober of its own and sends how each peer answered (`FarHealth` on the
  receiving side). Toggling `g` restarts the feeds with or without it.

## Links

`link` is not a third way of making tunnels: it runs `add`, `peer add`,
`enable` and `up` at each end through the same runner the display uses for
other hosts, and reads each end's public key and port from what `add` says.
So a link is two ordinary tunnels, each of which every other command works
on, and there is nothing to keep in step. Each end generates its own key,
and a private key never leaves its machine. A preshared key has to be the
same at both ends, so one end must tell the other; `link --psk` does it
without a command line: the first end makes the key (`peer add --psk`, which
says it, through SSH), and the second is handed it on standard input
(`peer add --psk-stdin`; the runner's `feed`). A command line is visible to
every user of both machines for as long as the command runs, and lands in
shell histories and audit logs; standard input is not and does not.

What `add` says is not trusted for more than it is: the key it reports is
checked to be a key, the port to be a port, before either goes into the
other end's command. If any step fails, `remove --purge` is run at the ends
already made, since a tunnel with no peer at one end and nothing at the
other is worse than none.

## NAT

`--nat` writes three lines into `[Interface]`, each ending in the comment
`# wgtraf nat`, which is how they are found again: forwarding switched on by
`sysctl`, one `nft` command that makes a table named after the tunnel
(`wgtraf_NAME`, with anything nftables would not take in a name turned into
`_`), and its removal on the way down. A table of its own means taking NAT
away is deleting one table, and nothing of the host's own firewall is read
or touched. The table is flushed before it is filled, so a tunnel that was
not taken down cleanly does not end up masquerading twice. `nft` is checked
for when `--nat` is asked for, because wg-quick tears a tunnel down again if
a `PostUp` fails.

## New keys

`peer rekey` is `peer add` for a peer that exists: same addresses, same
preshared key, new key pair, configuration shown once. Its usage record is
moved to the new key, since the count belongs to the peer. `rekey` for the
tunnel itself is applied to the running tunnel at once, which cuts every
peer off until it has the new public key; that is what the command is for,
so it does not ask.

## Stale peers

The kernel forgets a peer's latest handshake when the tunnel restarts, so
`account()` keeps the latest one it has ever seen (`seen`) and when it first
knew of the peer (`since`) in the usage file. `stale` reads those. A peer that
has never connected is only called stale once wgtraf has known of it for the
whole period.

## Ping

`Prober` speaks ICMP itself (raw socket, falling back to the unprivileged
datagram kind) rather than running `ping` once per peer per second. It never
waits: each round sends one echo per target and collects whatever answers
came in since the last round. Because answers are read up to a second late,
the round trip is taken from the kernel's receive time (`SO_TIMESTAMP`), not
from when wgtraf got round to reading. Every echo carries a random token so
that other programs' pings, and the copies of our own requests a raw socket
sees on the loopback, are not counted.

Only peers in state `up` are pinged: a packet to an idle peer makes WireGuard
start a handshake, which would turn every reachable `idle` peer into `up` and
make the monitor change what it measures. `loss` is only reported for a peer
that has answered before, since many peers never answer ping at all.

`doctor` is `check_conf()` plus what can be seen of the running tunnel, with
the checks ordered so that the first failure is the explanation and the rest
is not printed. Its `ping()` is a `Prober` used synchronously.

## Themes and options

A theme is a table: for each of eleven parts of the screen (`THEME_ROLES`)
a foreground, a background and whether it is bold, reversed or underlined.
The drawing code has always asked for a part by name (`self.a["err"]`), so a
theme is applied by filling that one dictionary again; nothing that draws
knows which theme is in use. `mono` has no colours, which makes it both the
theme for terminals that have none and one that does not depend on telling
red from green: every theme keeps up, down and warning apart by more than
hue where it can, and `mono` does it by weight and underline alone;
reverse is kept for the row under the cursor and the bars, so that a row
that is down is never taken for the cursor.

Two things only showed when the themes were looked at in a terminal (run
each in tmux, `capture-pane -e`, and render the result), not in the text
snapshots the tests compare. Bold black is drawn dark grey by most
terminals, since bold means bright to them: `theme_plan` uses colour 16
where there are 256 colours, which nothing brightens, and drops the bold
where there are 8. And the eight plain colours have no green that reads on
white nor red that reads on blue, so a theme may name one of the 256
(`green/28`) with the plain colour as what a lesser terminal gets.

`OPTIONS` is the list the options page is drawn from: a key, a title, the
choices and a line about each. Adding an option is adding a row to it and
acting on the value where it matters. What is chosen is kept per user
(`$XDG_CONFIG_HOME/wgtraf/options.json`), not with the tunnels: it is about
a person's eyes, not about the server. A saved value that is no longer one
of the choices is ignored rather than trusted.

Units and privacy are not passed down to every table: `SHOW` is read by the
few functions that turn a figure, an address or a key into text (`fmt_rate`,
`private`, `hide_addresses`, `PeerStat.shown`), so every screen follows and a
new one cannot forget to. Privacy hides at the point of showing, never in
the data: commands still act on the real key. Events are stored whole and
masked when drawn, since what an event says is free text with addresses in
it. The bell does not look at events either, which may have been capped or
taken by the notifier: the monitor counts trouble as it happens
(`Monitor.trouble`) and the display rings when the count has grown.

Free text (an event, a message on the status line) is masked by pattern:
addresses, anything that is the shape of a key, and the start of the key of
a peer that has no name. A run of hex and colons is only hidden if it really
is an IPv6 address, or every time of day would be.

Rates are entered in bits unless a capital B says bytes, and always kept in
bits: the comment in the tunnel's file is the state, and it should mean one
thing whatever the display is set to.

## Metrics

`metrics_text()` is a view of the same `Monitor` the screens are built from,
so the numbers on the screen and in Prometheus cannot disagree. `Metrics`
is told of every sample by the monitor itself (`Monitor.metrics`), which
keeps the loops free of it. The HTTP side is the standard library's server
on a thread that only ever hands out bytes prepared by the main loop: it
reads nothing from the request but the path, times a slow client out, and
listens on the loopback unless asked. Byte counts are the kernel's own
counters, exported as counters, so a tunnel restart is the reset Prometheus
already knows how to handle. Two peers of a tunnel that would get the same
label (unnamed, with keys that start alike) are told apart by a few more
characters of the key, since two series may not be alike.

## The display

- Each screen is built as plain text rows by functions that know nothing of
  curses (`tunnel_table`, `peer_table`, `user_table`, `flow_table`,
  `flow_lines`, `detail_lines`, `event_lines`). `Display` only frames and
  colours them. That is what lets the tests check the screens anywhere.
- `layout()` picks the optional columns that fit the width and shares what is
  left among the columns that may grow, so 72 columns work and 200 are used.
- Each list has its own cursor. On the first row it follows whoever is first;
  moved elsewhere it stays on that peer while the list reorders. Otherwise a
  list sorted by rate would slide a different peer under the cursor between
  looking and pressing `x`. The question `x` asks names the peer, and acts on
  the one it named.
- Everything the display changes is a wgtraf command line (`["peer", "set",
  "wg0", KEY, "--limit", "2M"]`) handed to `run_command()`, which parses it
  with the real parser and runs it in the same process under the lock, with
  what it says caught for the status line. There is no second implementation
  to drift, and the same list can be sent to another host.
- A peer is named by its full public key in those commands, never by its
  label, so a name that looks like an option or matches two peers cannot
  send a change to the wrong one. Text typed at a prompt may not start with
  a dash, for the same reason.
- A new peer's configuration lives in `Display.text` only while its page is
  open; leaving the page drops it.
- The charts and bars are ASCII (`#`), not block characters, so they survive
  any terminal and the text screenshots.
- Text is measured in columns, not characters (`wlen`, `clip`, `fit`): a
  Japanese name is five characters and ten columns, and a table built with
  `len()` and `ljust()` pushes the right-hand frame out by five. Everything
  that pads or cuts goes through those three.
- Keys are read with `get_wch()`, which hands back a string for a character
  and a number for a key. That distinction has to be kept: read as numbers,
  `ă` is 259 and so is the up arrow. `read_key()` returns ASCII and keys as
  numbers, and anything else as `WIDE` with the character, which only a
  prompt or the filter accepts (`Display.typed`).
- `Display.note()` records every character drawn, by row and column, and
  `screen_text()` writes the screen out from that. Reading the screen back
  with `inch()` returns one byte of a wide character.

## Traps

- argparse: options shared by every command (`--dir`, `--dry-run`) live on
  the subcommands. `main()` moves them there when they are given before the
  command, since the top-level parser would otherwise take the bare word as
  the start of `monitor`'s arguments.
- Do not compare against "0s ago" for a time taken from `time.time()` in the
  test: the second can tick over between the test and the code.
- Do not chain "run the tests" and "commit" with `;`: a failing run must
  stop the commit (`&&`).
- Do not test with random keys where the order of peers matters: an unnamed
  peer is shown by the start of its key, which sorts anywhere.
- The filter also matches public keys, so a short filter can match a peer by
  accident of its key.
- Frame titles sit one cell in from the corner: a screen search for a box
  title is `─ Title ─`, not `┌ Title`.
- The live display tests ping real addresses: the test tunnel's network is
  inside 127.0.0.0/8, so the echoes never leave the machine (and are
  answered, which a made-up 10.x network would not be).
- Python on Windows has no curses: there the display tests are skipped and
  only the text builders run. Run the suite on Linux before a release.
- A command's output can be one string of many lines (a configuration):
  `run_command()` splits it, or the display cannot find `[Interface]` in it.
- The stand-in tunnel of the live tests does not drop a peer when wgtraf
  suspends it, as the kernel would: a test that then expects "resume" must
  take the peer out of the stand-in's dump first, or the monitor sees it
  running and offers "suspend" again.
- The live display tests put stand-ins for `wg`, `wg-quick`, `tc`, `ip`,
  `systemctl`, `qrencode` and `ssh` first on `PATH`. A stand-in that exits non-zero
  for "nothing to show" makes wgtraf refuse to start, as the real `wg` would.
  The test tunnel is not called `wg0`, so that a stand-in that failed to
  shadow the real command could not touch a real tunnel.

## What is trusted

- **The operator and the files in the directory are trusted**, because they
  are root: a tunnel's file can run anything through `PostUp`. So the checks
  on local input are about mistakes and about not being the weak point:
  names are validated before they reach a command line, a tunnel name cannot
  begin with a dash, the directory's ownership is checked by `check`.
- **A file from elsewhere is not** (`import`): its hook lines are shown and
  refused unless asked for.
- **Lines wgtraf writes for bash** (`PostUp` for limits and NAT) are built
  from a quoted path, a tunnel name that has passed `IFACE_RE`, and a table
  name reduced to `[A-Za-z0-9_]`. The limits line is not written at all when
  the program it would run as root is somewhere others can write
  (`trusted_path`): a checkout in a home directory must not become a boot-time
  root command.
- **Another host is not trusted** (see Several hosts), and gets from this one
  only `public_view()` of each file: a whitelist of keys and notes, built
  line by line, so that nothing unexpected in a hand-edited file can ride
  along. Hiding values in the whole file, which is what the first version
  did, sends everything nobody thought of.
- **Secrets on disk** stay in the tunnels' directory: the file, its `.bak`,
  and the `.tmp` handed to `wg syncconf`, whose name does not end in `.conf`
  so that it is never taken for a tunnel.

## What the review of 0.9.0 taught

Two independent readings of the whole file, one of the local privileged
side and one of everything that comes from outside, found what the tests
written alongside the code had not. Worth keeping in mind:

- **Read a file exactly as its real reader does.** `str.splitlines()` splits
  at nine characters bash does not; a mark that means "this block is
  commented out" must mean nothing anywhere else. Any difference is a way
  to show the operator one file and give wg-quick another after a save.
- **A validator is only as good as the library under it.** `ipaddress`
  accepts any text after `%`. Check the characters first (`ADDRESS_RE`), and
  keep a backstop where values are written (`Section._put` refuses control
  characters).
- **`$` is not the end of the string**: it also matches before a final
  newline. Every pattern that validates uses `\Z`.
- **`str.isdigit()` is not `[0-9]`**, `float()` of many digits is `inf`, and
  `int(inf)` raises. Numbers from outside are matched with an explicit
  pattern and a length.
- **Catching the errors you expect is not enough on a loop that must not
  die.** The display and `watch` now turn any exception from a sample into
  a message, because the alternative is one host taking down the view of
  all the others.
- **Bound everything derived from input, not just the input.** A 4 MiB line
  is a bound on a line, not on the 86,000 peers in it or the history kept
  for each.
- **A shared list is a place where one source can crowd out another.**
  Events are capped per tunnel and per host before they reach it.
- **Act only on what was named.** The display routes a change by the tunnel
  word's position in the command and by nothing else, and the prober pings
  only what this machine's own tunnels list.

## What the review of 0.16 taught

Five readers, each given one part of the file and told to find what breaks,
found some fifty things; two were confirmed on a real system before anything
was changed. The lessons that are more than their fixes:

- **`wg syncconf` is not "only the differences".** For peers it is. For the
  interface it sets port, mark and key from the file, and what the file
  lacks becomes nothing. wg-quick marks a tunnel with a `/0` peer at `up`
  and writes that nowhere, so the natural way to apply a change (the file,
  stripped) quietly cut such tunnels off. `sync_text` asks the running
  tunnel for what the file does not say. The live test did not see it
  because its tunnel had a port and no default route: a test tunnel that is
  too tidy proves little, and there is now an untidy one beside it.
- **A mark that means "this is commented out" must only ever uncomment
  comments.** The `#suspended#` prefix was taken off whatever stood above a
  suspended header. Anything that turns text back into settings has to
  check that what it turns back is what it would have put there itself.
- **Do everything that can fail before the step that cannot be undone.** A
  generated private key exists in memory only; `-o` to an existing file was
  discovered after the peer was saved. Now `client_plan` runs first, and
  what can still fail afterwards (the running tunnel, the disk) no longer
  stops the configuration being handed over.
- **The file must not say what has not happened.** A tunnel marked resumed
  that did not come up, a peer marked held that the kernel did not hold:
  each made the next automatic step skip it. The order is now: do it, then
  write that it is done; or write, and take it back when doing fails.
- **A question on a screen is answered by whoever types next, including
  nobody.** Typed-ahead and pasted keys reach a confirmation before it is
  drawn. The display throws input away when a question first appears and
  takes no answer for 0.4 s (`Display.GUARD`).
- **"First sample" is per source.** A global first-sample flag made every
  other host's tunnels news when its feed answered a second later.
- **Old data must look old.** A host that stops talking is the most
  interesting thing on the screen, and it was the one thing not shown.
- **Linear time needs saying.** Two optional-space groups in one pattern
  take quadratic time on a line of spaces; `kv()` splits by hand.

Coverage of the offline suite is measured with coverage.py, with the
display's own processes included through a `.pth` file that starts it in
every Python process (`COVERAGE_PROCESS_START`); the list of uncovered lines
by function is what the tests added in 0.17.0 were written from.

- **A handler that nothing tests is a handler that is gone.** 0.17.0 put the
  last-resort `except Exception` above the lines that turned an `OSError`
  into one line with "needs root", and took their `except` line with it. Every
  suite passed: nothing ever made a command meet a file it could not read.
  Found only by reading `main()` again for another reason.

## Symbolic links, and a key that comes back (0.17.2)

A tunnel's file is replaced, never written into: a new file, synced, then
`os.replace`. That is what makes a change safe against a power cut, and it is
why a symbolic link does not survive one. Writing through the link was the
other choice and was not taken: the file would then live in a directory
`trust_dir()` never looked at, its `.bak` and the lock would be somewhere
else again, and "who can change what runs as root" would have two answers.
So the link is replaced, and said three times: as any command starts
(`link_warning()`, stderr, so JSON on stdout stays clean), on the display's
status line, and by `save()` at the moment the link goes. What runs
unattended (`due`, `watch`, `feed`, `limits`) says only the last, or a timer
would say it every minute.

Usage is kept under `TUNNEL/KEY`, so anything that changes a peer's key must
carry the record: `move_usage()`, used by `peer rekey` and by `undo`. Undo
knows a rekey by `rekeyed()`: a peer in each version of the file whose lines
are the same but for `PublicKey`, with exactly one candidate. Anything
looser would hand one person's count to another after a remove and an add.

## What 0.17.3 put right

- **`wg syncconf` adds and replaces, it does not take away, a peer's
  preshared key.** Like the port and the mark in 0.17.0, found by asking the
  kernel and not the documentation. `drop_psks()` runs after every sync:
  one `wg show IFACE preshared-keys`, and a `wg set ... preshared-key
  /dev/null` for each running peer that has a key the file does not.
- **`ip route replace` is not `add` that cannot fail.** It replaces the
  route of the same prefix and metric whoever has it. `route_owner()` asks
  first (`ip route show exact`), and a route by another device at our
  metric (0, or 1024 for IPv6) is left alone with a note. Refusing the
  whole command was the other choice; but `apply()` runs after the file is
  saved, from a dozen commands and the timer, and a note is what each of
  them can deliver.
  What `apply()` cannot do, `check` and `doctor` do since 0.17.4: the
  file is looked at for such a route before a restart finds it, because
  `wg-quick up` uses `ip route add`, fails on it, and takes the tunnel down
  again. Both facts were taken from the kernel, not from reading wg-quick.
- **Root writing into a directory that is not root's** is the one place
  wgtraf does that (`sudo` that keeps HOME, and the options file). The file
  is given to the directory's owner with `fchown` on the descriptor of the
  new file, before the rename, and a directory just made through a
  descriptor opened with `O_NOFOLLOW` and only while it is still root's:
  a path is never chowned, since whoever owns the directory decides what a
  path there means by the time root gets to it.
- **A copy is bytes.** `read_text()` reads with universal newlines and
  `write_private()` writes `\n`; fine for a file wgtraf is changing anyway,
  wrong for the copy of the one it was. `.bak` and `undo` move bytes.
- **The eight plain colours have one background that carries an alarm:
  red.** A theme's second choice can now be a name as well as a number
  (`"red/blue"`: red where there are eight colours, the theme's blue where
  203 is to be had for the letters).

## Other systems: FreeBSD

wgtraf talks to `wg`, `wg-quick` and the tunnel files, which FreeBSD has as
Linux does (kernel WireGuard since 13.2; `wg` in the base system, `wg-quick`
from the wireguard-tools package). What is not the same sits behind one
object, `OS`: a `Linux` class holding what used to be spread over twenty call
sites, and a `FreeBSD` class that overrides where it must. `WGTRAF_OS` in the
environment names the system to be, for the tests only: the offline suite
plays Linux's commands on any machine, and has a section that puts a
`FreeBSD` in `OS`'s place and plays `sysrc`, `route`, `netstat`, `sysctl` and
`pfctl`. `tests/wgtraf-live-freebsd.sh` is the real thing, with a VNET jail
and an epair where the Linux one has a namespace and a veth.

| | Linux | FreeBSD |
| --- | --- | --- |
| tunnel files | `/etc/wireguard` | `/usr/local/etc/wireguard` |
| at boot | `systemctl enable wg-quick@X` | `sysrc wireguard_interfaces=...`, `wireguard_enable=YES` |
| up, down | through systemd where enabled, else wg-quick | wg-quick |
| routes | `ip route replace/del/show exact` | `route -q -n add/delete`, `netstat -rn` |
| forwarding | `/proc/sys/net/...` | `sysctl net.inet.ip.forwarding` |
| doctor's firewall | ufw's rules | pf: only that it is on |
| doctor's clock | `timedatectl` | not asked |
| rate limits | tc policers | refused (to be dummynet) |
| NAT | nftables table per tunnel | refused (to be pf) |

Decisions:

- **Refuse, never half do.** `--limit`, a quota whose `Over` is a rate, and
  `--nat` fail before anything is written. A file brought from Linux that
  already says them is not rejected: a peer over a quota that says "a rate"
  is suspended instead and told why (a quota nothing enforces is none), and
  a `# Limit` is said not to be in place at every apply.
- **The whole list is written to rc.conf**, read first and set again, not
  appended to with `sysrc +=`.
- **Up and down by wg-quick, not the service.** `service wireguard start`
  and `stop` act on every tunnel in the list at once.

What FreeBSD 15.1 taught, each by asking it:

- **`wg-quick up` never lets go of its output.** It leaves `route -n
  monitor` running for as long as the tunnel is up, with the descriptors it
  was started with. `run()` read a command's output from pipes and so
  waited for ever: the first `wgtraf up` would have hung. A command that
  may leave a process behind is now run `loose`: its output goes to a file.
  The same holds for anything that wraps wgtraf: FreeBSD's `timeout`
  waits for every descendant, and a `$(...)` waits for the pipe.
- **`wg syncconf` is as on Linux.** It sets the port and the mark to
  nothing where the file has none, and leaves a preshared key the file no
  longer has. There is a firewall mark here too. `sync_text()` and
  `drop_psks()` are needed as they are.
- **A route that exists stops a tunnel here as well.** `route add` says
  "File exists", wg-quick destroys the interface and exits 1. There is no
  metric to put two routes side by side: any route by another interface is
  in the way. A loopback address does not make a route to its network; a
  static route or a real interface does.
- **`Table = N` is FIB N**, passed as `-fib N` after the family. With
  `net.fibs` at 1, a file that names table 1 does not come up at all.
- **netstat** lists a route to one address without its `/32`, and this
  host's own addresses as routes by `lo0`.
- **The time of a packet's arrival is asked for by one number and comes
  labelled with another**: `SO_TIMESTAMP` is 0x400 and what arrives is
  `SCM_TIMESTAMP`, 2. On Linux both are 29, which hid the difference.
  Python knows neither number here. Only a raw socket can ping; the
  datagram kind Linux gives to users does not exist.
- **No terminfo, and a termcap whose xterm has neither a flash nor a second
  screen.** `--bell flash` rings, and the display leaves its last screen on
  the terminal when it ends. The tests ask the terminal database what it
  has instead of assuming.
- **Only 127.0.0.1 answers on the loopback**, not all of 127/8: the tests
  that ping stand-in peers there are for Linux.
- **A terminal that goes away says so by end of input, not always by a
  signal.** Ending a tmux session left the display running: no SIGHUP
  came, reads of the keyboard returned nothing at once, and the loop
  treated that as nobody typing (it only made sure not to spin). A display
  does what `due` does, so thirty-nine left behind by screenshots
  suspended a test's peer for its quota before the test's own `due` could:
  the test said "Nothing is due" and was right. `terminal_gone()` ends the
  display when input is ready and yet empty. The lesson for a test box
  as well: look for one's own processes by name before saying it is clean.
- **Start at boot was proven by a reboot.** A tunnel made with `--boot` was
  up fifteen seconds after the machine came back, brought up by the
  package's service from the list wgtraf keeps in rc.conf.
- **Replies leave from the address the peer called.** With two more
  addresses on the same interface and a Linux client pointed at each in
  turn, the packets on the wire (tcpdump) answered from that address, not
  from the host's first one. A tunnel can be offered on any address the
  host has; an address the provider routes to the host still has to be put
  on an interface first.
- **A Linux client against a FreeBSD server**, both by wgtraf (`peer add
  -o` there, `import --up` here, `peer set --endpoint` to move it): a
  handshake at once, 0.4 ms through the tunnel, 25 Mb/s each way for
  minutes with the quota counting it, `--ping` timing it from the FreeBSD
  side.

Still to do: rate limits on dummynet and NAT on pf, each measured as on
Linux; an rc.d script for `watch` and a cron line for `due`; a port.

## Other systems: OpenBSD (run on 8.0)

`class OpenBSD(FreeBSD)`. What it inherits unchanged was checked on the box:
`sysctl net.inet.ip.forwarding`, `pfctl -s info`, `route -n get`. What is its
own, each seen there before it was written down:

- **The tunnel's name is not the interface's.** OpenBSD cannot rename an
  interface, so wg-quick takes the first free `wgN` (from `wg show
  interfaces`) and sets `description "wg-quick: NAME"`; it finds its tunnel
  again by reading `ifconfig`. `wg` itself only knows `wgN`. So the OS object
  has `real(iface)`, `named(reals)` and `dump_named(text)`: identities on
  Linux and FreeBSD, a look at `ifconfig` here. They are called in the eight
  places `wg` is run and nowhere else; everything above that speaks of
  tunnels by name. A tunnel `wg0` can run on `wg1` while `office` holds
  `wg0`: tested on the box, peers went to the right one. Not handled: an
  interface made by hand (`hostname.wgN`, no description) whose name is also
  a wg-quick tunnel's; the tunnel wins.
- **`wg-quick up` does not let go of its output.** It backgrounds a route
  monitor (`route -n monitor` in a subshell) that still holds the script's
  descriptor 3, a copy of stderr. `subprocess.run` with pipes waits for the
  end of a pipe that never ends. Found here and on FreeBSD on the same day;
  `run(..., loose=True)` (the FreeBSD branch's form of the cure) takes the
  command's output from a file, and `up` and `down` use it on every system.
- **At boot.** The package brings no rc.d script. `/etc/rc.local` is what the
  system offers for this and runs last, when the network is up:
  `/usr/local/bin/wg-quick up NAME  # wgtraf`, one line a tunnel, by full
  path since rc's PATH has no `/usr/local/bin`. Only wgtraf's own lines are
  ever touched, the file's mode is kept, and it is made (0644) where there
  was none.
- **Routes.** `route -q -n add -inet NET -iface ADDR`, where ADDR is the
  tunnel's own first address of that family, read from `ifconfig wgN`
  (never the link-local one): what wg-quick does. `netstat -rn` shortens
  networks (`192.168.77/24`), so a route is looked up with `route -n get`
  and taken for the network's own only if destination and mask are exactly
  it. A route is deleted only while it is the tunnel's.
- **Priorities.** `route add` gives 8 (static); a network the machine is on
  has 4 (connected). Another interface's route at 8: `route add` says "File
  exists", wg-quick takes the tunnel down again, as on Linux. At 4: both
  stand, the tunnel comes up, and the connected one is used. `route_clash()`
  words the two, and Linux keeps its own sentence.
- **The receive time of a packet.** `SO_TIMESTAMP` is 0x800 (Python does not
  know it there), and the time arrives as a message of kind 4
  (`SCM_TIMESTAMP`), not of the option's number as on Linux. Asked of the
  kernel with a datagram to itself. FreeBSD's 2 is from its header only.
- **Not done:** rate limits (pf queues), NAT (a `nat-to` rule in an anchor
  of wgtraf's own), `doctor` reading pf's rules, a cron line for `due`, a
  package. The loopback answers on 127.0.0.1 alone, so the three tests that
  ping stand-in peers at 127.9.0.x are skipped there.

## Three systems at once

`tests/wgtraf-mesh.sh` is the test across machines: three hosts, three
`link` commands, a triangle. It is a shell script and not part of the suite
because it needs three machines and their SSH; it runs on any Unix that
reaches them, and `local` may be one of the three. `docs/three-systems.md`
is the record of the run that used a Linux, a FreeBSD and an OpenBSD server,
with the figures.

- **It uses only what a user would type**: `link`, `status --host`,
  `suspend`, `resume`, `check`, `top --host`, `remove --purge`. Nothing in it
  knows which system an end is; where the three print differently (ping's
  last line) it reads what they have in common.
- **`--interface` with `--host`** was compared with `HOST:TUNNEL` and so
  matched nothing. A bare name is now that tunnel on every host: the two
  ends of a link share a name, and that is the question asked of them.
- **`local` for the machine the test is on.** Reaching it by SSH from itself
  works, but a public server's sshd refuses connections at random while
  password guessers hold its `MaxStartups` places, and the test then fails
  for a reason that is not wgtraf's.
- **No firewall rule was added.** Each end calls the other, so a host that
  lets nothing in (the Linux one, by ufw) links to hosts that do.

## What a review of 0.18.0 said about keys left behind

Three things were said; two were so.

- **`remove` left `TUNNEL.conf.bak`.** The file set aside as
  `.conf.removed-DATE` is the decision the user made; the `.bak` beside it
  was nobody's decision, and with the tunnel gone `undo` can never use it.
  It goes with the tunnel. `check` now looks at files that are no tunnel's
  (`set_aside()`): removed files and orphaned copies are warnings, not
  errors, since keeping a removed tunnel's file is allowed; what matters is
  that somebody is told it is there.
- **The signature could not be checked by anyone else.** The key was on no
  keyserver in a form gpg would take and not in the repository. The public
  key is now a file here, tested by importing it into an empty keyring and
  verifying a released tarball with it.
- **Not so: "`peer rekey` leaves a retired key in `.bak`".** What `peer
  rekey` retires is the peer's key pair, and the server only ever had its
  public half. The `.bak` holds the old public key, and the tunnel's private
  key that the live file holds as well. It is kept on purpose: `undo` after
  a `peer rekey` is a tested path (0.17.2). `keep=False` is for changes that
  retire a secret this side holds: the tunnel's own key, a preshared key.

## What the first COPR build taught

0.18.0 passed in five package builds here and failed in all five of COPR's.
The builds here ran as root in a container, where a raw socket pings; COPR
builds as an ordinary user in a namespace where neither a raw socket nor an
echo datagram is allowed (`net.ipv4.ping_group_range` is `1 0`). Two checks
were guarded by a name, `times`, that an unrelated line 700 lines further up
had since given another meaning. The cure is to ask the question where it is
needed, and the way to see it again before COPR does:

```sh
podman run --rm --sysctl "net.ipv4.ping_group_range=1 0" --user 1000 -e HOME=/tmp \
    -v "$PWD":/w:ro -w /w docker.io/library/python:3.14-slim python -I tests/wgtraf-test.py
```

(not with `--network host`, which does not let a container have its own
sysctls). A released tarball is not changed: the RPM of 0.18.0 carried the
two-line cure as a patch, and 0.18.1 has it in the tarball.

## What the real kernel taught

Stand-ins for `wg` and `tc` check that wgtraf asks for the right thing; only
the real ones say whether the right thing works. `tests/wgtraf-live.sh` was
written the day a machine was there to run it on, and on its first run:

- **Ping: time the send before sending.** Over loopback, and over a fast
  tunnel, the echo reply has been received by the kernel before `sendto`
  returns. A send time taken afterwards is later than the receive time.
- **Ping: a new socket's first timestamps are not timestamps.** Asking for
  `SO_TIMESTAMP` switches packet stamping on for the whole kernel, and that
  takes effect a moment later. A packet received before then is stamped when
  it is read, which here is a whole sampling interval after it arrived.
  Hence `Prober.WARM`, and an answer that is known but not timed.
- **Turning something off must not rely on the line that was just removed.**
  NAT's `PostDown` line deletes its table; `set --nat off` removes that line;
  so nothing deleted the table. Anything with an undo line in the file needs
  its undo done directly when the line goes.
- **A resumed peer is not a reconnected peer.** The server forgets the
  session; the client finds out by not being answered for 15 seconds. Tests
  that ping straight after a resume fail, and so do operators who expect it
  to be instant. It is in the README.
- **An unpacked tree is not an installed program.** Files copied from another
  machine kept its user id, so `trusted_path()` refused to write the limits
  hook, correctly, and limits did not survive a restart. The live test now
  runs from a root-owned tree (or `WGTRAF=/usr/local/bin/wgtraf`).
- **`ufw` is in front of everything.** The port, traffic from the tunnel, and
  forwarding for NAT are three separate rules, and a table of our own cannot
  override a drop in ufw's. `doctor` reads `ufw status` and says which is
  missing.
- **Tests that pass on a slow machine can fail on a fast one**, and the
  failures were real: the ping bug only showed on a 12-core box where the
  reply beat the return of the send.

## Tests

`tests/wgtraf-test.py` loads the single file as a module, replaces `run()`
with a recorder that plays `wg`, `wg-quick`, `systemctl` and `qrencode`, and
runs every command against a temporary directory through `main()`. The
monitor is fed made-up dumps. Where there is a pty the real display is drawn
from a replay at 80x24, 120x32 and 200x50 with keys typed into it
(`--keys`, `--snapshot`: undocumented test aids) and read back as text. The
display is also run for real, without `--replay`, against stand-in system
commands, to check that each key changes the file and asks the system for
the right thing.

`tests/make-demo.py` writes a believable recording with documentation
addresses; the screens in `docs/screenshots` are that recording at 100x30.

Not covered by the offline suite: `wg syncconf`, `wg-quick` and `ip route`
doing the real thing. That needs a machine with WireGuard and root.
