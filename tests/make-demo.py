#!/usr/bin/env python3
"""Make a recording to try the display with, without WireGuard or root: three
tunnels' files and ninety seconds of 'wg show all dump' output for them. All
names and addresses are documentation ones and the keys are made up.

    python3 tests/make-demo.py          # prints the wgtraf command to run
    python3 tests/make-demo.py DIR      # into DIR, which must not exist yet

Without DIR the recording goes to a new directory only you can read. It never
writes into a directory that is already there: wgtraf is usually run as root,
and a fixed name under /tmp could be a link somebody else put there.

The screens in the README come from this (docs/screenshots).
"""
import base64
import hashlib
import os
import random
import sys
import tempfile


def key(name):
    return base64.b64encode(hashlib.sha256(("wgtraf demo " + name).encode()).digest()).decode()


T0 = 1765880000         # 2025-12-16 10:13:20 UTC
SECONDS = 90
# name, tunnel, address, endpoint, keepalive, average rx and tx in bytes/s, how it behaves
PEERS = [
    ("alice-laptop", "wg0", "10.8.0.2/32", "198.51.100.7:40000", 0, 180e3, 1.4e6, "busy"),
    ("bob-phone", "wg0", "10.8.0.3/32", "198.51.100.23:51123", 0, 9e3, 60e3, "roams"),
    ("osaka-office", "wg0", "10.8.0.4/32, 192.168.40.0/24", "203.0.113.9:51820", 25, 420e3, 310e3, "busy"),
    ("carol-tablet", "wg0", "10.8.0.5/32", "", 0, 0, 0, "suspended"),
    ("dave-desktop", "wg0", "10.8.0.6/32", "", 0, 0, 0, "never"),
    ("erin-laptop", "wg0", "10.8.0.7/32", "198.51.100.88:38211", 0, 0, 0, "idle"),
    ("frank-phone", "wg0", "10.8.0.8/32", "198.51.100.140:9021", 0, 2e3, 5e3, "late"),
    ("toronto", "wg1", "10.9.0.2/32, 192.168.60.0/24", "192.0.2.50:51821", 25, 2.6e6, 0.9e6, "busy"),
    ("backup-site", "wg2", "10.10.0.2/32", "192.0.2.77:51822", 25, 0, 0, "busy"),
]
TUNNELS = [("wg0", "10.8.0.1/24", 51820, False), ("wg1", "10.9.0.1/30", 51821, False),
           ("wg2", "10.10.0.1/30", 51822, True)]


def main(out=None):
    if out is None:
        out = tempfile.mkdtemp(prefix="wgtraf-demo-")
    else:
        os.mkdir(out, 0o700)        # fails if it exists, link or not
    conf_dir = os.path.join(out, "wireguard")
    os.mkdir(conf_dir, 0o700)
    for name, address, port, suspended in TUNNELS:
        lines = ["[Interface]"] + (["# Suspended = yes"] if suspended else [])
        lines += ["PrivateKey = " + key(name + " private"), "Address = " + address, "ListenPort = %d" % port]
        for peer, tunnel, allowed, endpoint, keepalive, _, _, how in PEERS:
            if tunnel != name:
                continue
            block = ["[Peer]", "# Name = " + peer, "PublicKey = " + key(peer), "AllowedIPs = " + allowed]
            if keepalive:
                block.append("PersistentKeepalive = %d" % keepalive)
            mark = "#suspended# " if how == "suspended" else ""
            lines += [""] + [mark + b for b in block]
        with open(os.path.join(conf_dir, name + ".conf"), "w", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
    rng = random.Random(7)
    rx = {p[0]: rng.randrange(10 ** 6, 10 ** 9) if p[5] or p[7] == "idle" else 0 for p in PEERS}
    tx = {p[0]: rng.randrange(10 ** 6, 10 ** 9) if p[6] or p[7] == "idle" else 0 for p in PEERS}
    shake = {p[0]: T0 - rng.randrange(5, 110) for p in PEERS}
    frames = []
    for i in range(SECONDS + 1):
        now = T0 + i
        lines = ["@ %d" % now]
        for name, _, port, suspended in TUNNELS:
            if suspended:
                continue
            lines.append("\t".join([name, key(name + " private"), key(name), str(port), "off"]))
            for peer, tunnel, allowed, endpoint, keepalive, arx, atx, how in PEERS:
                if tunnel != name or how == "suspended":
                    continue
                if how == "late" and i < 40:             # added while the monitor runs
                    continue
                hs = shake[peer]
                if how == "never":
                    hs, endpoint = 0, ""
                elif how == "idle":
                    hs = T0 - 5400
                elif now - hs >= 120:                    # WireGuard makes new keys every two minutes
                    hs = shake[peer] = now
                if how == "roams" and i >= 55:
                    endpoint = "203.0.113.201:40711"
                if i and arx:
                    burst = 3.0 if peer == "alice-laptop" and 30 <= i < 50 else 1.0
                    rx[peer] += int(arx * burst * rng.uniform(0.3, 1.7))
                    tx[peer] += int(atx * burst * rng.uniform(0.3, 1.7))
                lines.append("\t".join([name, key(peer), "(none)", endpoint or "(none)",
                                        allowed.replace(" ", ""), str(hs), str(rx[peer]), str(tx[peer]),
                                        str(keepalive) if keepalive else "off"]))
        frames.append("\n".join(lines) + "\n")
    replay = os.path.join(out, "replay.txt")
    with open(replay, "w", newline="\n") as f:
        f.write("".join(frames))
    print("wgtraf --dir %s --replay %s" % (conf_dir, replay))


if __name__ == "__main__":
    if len(sys.argv) > 2 or sys.argv[1:2] in (["-h"], ["--help"]):
        sys.exit(__doc__)
    try:
        main(*sys.argv[1:])
    except OSError as e:
        sys.exit("make-demo: %s: %s" % (e.strerror, e.filename))
