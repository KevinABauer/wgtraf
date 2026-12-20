#!/usr/bin/env bash
# tests/wgtraf-live.sh: wgtraf against the real thing. On a Linux machine you can
# afford to break, as root, with wireguard-tools, nftables, iproute2, iperf3 and
# util-linux (script) installed:
#
#   sudo tests/wgtraf-live.sh                  # everything
#   sudo ENDPOINT=203.0.113.7 tests/wgtraf-live.sh   # the server's endpoint, if not the test link itself
#   sudo SKIP_NAT=1 tests/wgtraf-live.sh       # no forwarding to the Internet (no 1.1.1.1 to reach)
#
# It makes a tunnel wgt0 in /etc/wireguard, which must not exist, and a network
# namespace "wgtc" joined to the host by a veth pair, in which real clients are
# brought up with wg-quick from the configurations wgtraf hands out. Then it
# checks, against the kernel and not against wgtraf's own word: that peers are
# added, suspended, resumed and rekeyed in the running tunnel; that rate limits
# hold traffic to the rate (measured with iperf3); that a quota suspends and
# releases; that --nat lets a client out to the Internet; that systemd units are
# enabled, started and stopped; that ping and doctor see what is there; and that
# the display draws the real tunnel. Where ufw is active it opens the tunnel's
# port on the test link (and, for NAT, forwarding from the tunnel) and closes
# them again. Everything it made is removed at the end, pass or fail.
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd)
W=${WGTRAF:-$HERE/wgtraf}       # WGTRAF=/usr/local/bin/wgtraf tests the installed one
T=wgt0 NS=wgtc PORT=51877 NET=10.77.0 LINK=10.99.77
ENDPOINT=${ENDPOINT:-$LINK.1}
TMP=$(mktemp -d)
pass=0 fail=0
UFW=0; command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "^Status: active" && UFW=1

ok()   { pass=$((pass + 1)); echo "ok    $1"; }
bad()  { fail=$((fail + 1)); echo "FAIL  $1"; [ -n "${2:-}" ] && echo "      $2" | head -5; }
check() { local d=$1; shift; local out; if out=$("$@" 2>&1); then ok "$d"; else bad "$d" "$out"; fi; }
refuse() { local d=$1; shift; local out; if out=$("$@" 2>&1); then bad "$d" "$out"; else ok "$d"; fi; }
inns() { ip netns exec $NS "$@"; }
# A ping through the tunnel, tried for a few seconds: a handshake may have to happen first.
reach() { local i; for i in 1 2 3 4 5 6; do inns ping -c 1 -W 1 "$1" >/dev/null 2>&1 && return 0; sleep 0.5; done; return 1; }
noreach() { ! inns ping -c 2 -W 1 "$1" >/dev/null 2>&1; }
# The same after the server has forgotten the client (a resume, a restart): the client only starts a
# new handshake once it has gone unanswered for about 15 seconds. That is WireGuard, not wgtraf.
reach_again() { local i; for i in $(seq 1 30); do inns ping -c 1 -W 1 "$1" >/dev/null 2>&1 && return 0; done; return 1; }
# Megabits a second the client receives (down) or sends (up), by iperf3, over 4 seconds.
mbit() {
  local dir=$1 rev=""; [ "$dir" = down ] && rev=-R
  inns iperf3 -c $NET.1 -p 5277 -t 4 $rev -J 2>/dev/null |
    python3 -c 'import json,sys; d=json.load(sys.stdin); print(int(d["end"]["sum_received"]["bits_per_second"]/1e6))' 2>/dev/null || echo 0
}
between() { [ "$1" -ge "$2" ] && [ "$1" -le "$3" ]; }
client_up() { inns wg-quick up "$1" >/dev/null 2>&1; }
client_down() { inns wg-quick down "$1" >/dev/null 2>&1; }

cleanup() {
  set +e
  pkill -f "iperf3 -s -B $NET.1" 2>/dev/null
  for c in "$TMP"/wgtc0.conf "$TMP"/wgtd0.conf; do [ -f "$c" ] && client_down "$c"; done
  "$W" remove $T --purge >/dev/null 2>&1
  ip link del $T 2>/dev/null
  ip link del wgtdum 2>/dev/null
  systemctl disable wg-quick@$T.service >/dev/null 2>&1
  rm -f /etc/wireguard/$T.conf /etc/wireguard/$T.conf.bak
  nft delete table inet wgtraf_$T 2>/dev/null
  ip netns del $NS 2>/dev/null
  ip link del wgtv0 2>/dev/null
  if [ $UFW = 1 ]; then
    ufw delete allow in on wgtv0 to any port $PORT proto udp >/dev/null 2>&1
    ufw delete allow in on $T >/dev/null 2>&1
    ufw route delete allow in on $T >/dev/null 2>&1
  fi
  if [ -e "$TMP/k8" ]; then ip link del wgt8 2>/dev/null; rm -f /etc/wireguard/wgt8.conf /etc/wireguard/wgt8.conf.bak; fi
  "$W" remove wgl0 --purge >/dev/null 2>&1
  WGTRAF_DIR="$TMP/b" ip netns exec $NS "$W" remove wgl0 --purge >/dev/null 2>&1
  ip link del wgl0 2>/dev/null
  if [ $UFW = 1 ]; then
    ufw delete allow in on wgtv0 to any port 51878 proto udp >/dev/null 2>&1
    ufw delete allow in on wgl0 >/dev/null 2>&1
  fi
  rm -rf "$TMP"
}
trap cleanup EXIT

[ "$(id -u)" = 0 ] || { echo "wgtraf-live: run as root"; exit 2; }
for c in wg wg-quick ip tc nft iperf3 python3 script; do
  command -v $c >/dev/null || { echo "wgtraf-live: $c is not installed"; exit 2; }
done
[ -e /etc/wireguard/$T.conf ] && { echo "wgtraf-live: /etc/wireguard/$T.conf exists; not touching it"; exit 2; }
ip link show $T >/dev/null 2>&1 && { echo "wgtraf-live: an interface $T exists; not touching it"; exit 2; }

echo "wgtraf-live: $("$W" --version), kernel $(uname -r), endpoint $ENDPOINT:$PORT, ufw $([ $UFW = 1 ] && echo active || echo off)"
ip netns add $NS
ip link add wgtv0 type veth peer name wgtv1
ip link set wgtv1 netns $NS
ip addr add $LINK.1/30 dev wgtv0 && ip link set wgtv0 up
inns ip addr add $LINK.2/30 dev wgtv1 && inns ip link set wgtv1 up && inns ip link set lo up
inns ip route add default via $LINK.1
[ $UFW = 1 ] && ufw allow in on wgtv0 to any port $PORT proto udp >/dev/null

# ---------------------------------------------------------------- the tunnel
check "add --up: the tunnel is made and brought up" "$W" add $T --address $NET.1/24 --port $PORT --endpoint "$ENDPOINT" --up
check "the kernel has the interface, listening on the port asked for" test "$(wg show $T listen-port)" = $PORT
check "its file is readable by root only" test "$(stat -c %a /etc/wireguard/$T.conf)" = 600
check "list shows it up" sh -c "'$W' list | grep -q '^$T  *up '"
[ $UFW = 1 ] && ufw allow in on $T >/dev/null

# ---------------------------------------------------------------- a peer
check "peer add -o: a client's configuration is written" "$W" peer add $T client1 -o "$TMP/wgtc0.conf"
KEY1=$("$W" peer list $T --json | python3 -c 'import json,sys; print([p["public_key"] for p in json.load(sys.stdin) if p["name"]=="client1"][0])')
check "the running tunnel has the new peer, without a restart" sh -c "wg show $T peers | grep -qxF '$KEY1'"
check "a real client comes up from that configuration with wg-quick" client_up "$TMP/wgtc0.conf"
check "and reaches the server through the tunnel" reach $NET.1
check "the kernel shows a handshake with it" sh -c "[ \"\$(wg show $T latest-handshakes | awk '{print \$2}')\" -gt 0 ]"
check "status says it is up" sh -c "'$W' status --seconds 0 --json | python3 -c 'import json,sys; t=json.load(sys.stdin)[\"tunnels\"]; p=[p for x in t for p in x[\"peers\"] if p[\"name\"]==\"client1\"][0]; sys.exit(0 if p[\"state\"]==\"up\" and p[\"endpoint\"] else 1)'"
check "status --ping times a round trip through the tunnel" sh -c "'$W' status --ping --seconds 3 --json | python3 -c 'import json,sys; t=json.load(sys.stdin)[\"tunnels\"]; p=[p for x in t for p in x[\"peers\"] if p[\"name\"]==\"client1\"][0]; sys.exit(0 if isinstance(p[\"ping\"], float) and 0 < p[\"ping\"] < 0.5 else 1)'"
check "doctor finds nothing wrong with it" "$W" doctor $T client1
check "doctor: it answers ping" sh -c "'$W' doctor $T client1 | grep -q 'answers ping'"
check "check finds nothing wrong with the file" "$W" check $T

# ---------------------------------------------------------------- the display, on the real tunnel
script -qec "env TERM=xterm-256color LINES=30 COLUMNS=100 '$W' monitor --snapshot '$TMP/screen.txt' --snapshot-after 2.5 --save-dir '$TMP'" /dev/null >/dev/null 2>&1
check "the display draws the real tunnel and its peer" sh -c "grep -q '│$T ' '$TMP/screen.txt' && grep -q 'client1' '$TMP/screen.txt' && grep -q '$LINK.2:' '$TMP/screen.txt'"
script -qec "env TERM=xterm-256color LINES=30 COLUMNS=100 '$W' monitor --page traffic --ping --snapshot '$TMP/traffic.txt' --snapshot-after 3.5 --save-dir '$TMP'" /dev/null >/dev/null 2>&1
check "the traffic page lists it as a user" sh -c "grep -q 'Top users' '$TMP/traffic.txt' && grep -q 'client1' '$TMP/traffic.txt'"

# ---------------------------------------------------------------- undo
"$W" peer add $T passing --public-key "$(wg genkey | wg pubkey)" >/dev/null
check "a peer just added is in the running tunnel" test "$(wg show $T peers | wc -l)" = 2
check "undo takes it out again, file and kernel" sh -c "'$W' undo $T >/dev/null && [ \"\$(wg show $T peers | wc -l)\" = 1 ] && ! grep -q passing /etc/wireguard/$T.conf"
check "undo again puts it back" sh -c "'$W' undo $T >/dev/null && [ \"\$(wg show $T peers | wc -l)\" = 2 ]"
"$W" peer remove $T passing >/dev/null

# ---------------------------------------------------------------- suspend, resume
( timeout 12 "$W" watch --interval 1 --metrics-listen 127.0.0.1:9586 --metrics-interval 1 --metrics-file "$TMP/wgtraf.prom" > "$TMP/events.txt" 2>&1 & )
sleep 3
check "watch serves metrics for Prometheus, with the real peer in them" sh -c "python3 -c 'import urllib.request; print(urllib.request.urlopen(\"http://127.0.0.1:9586/metrics\", timeout=5).read().decode())' | grep -q '^wgtraf_peer_up{tunnel=\"$T\",peer=\"client1\"} 1'"
check "and keeps them in a file, counters from the kernel included" sh -c "grep -Eq '^wgtraf_peer_receive_bytes_total\\{tunnel=\"$T\",peer=\"client1\"\\} [1-9][0-9]*' '$TMP/wgtraf.prom'"
check "suspend: the peer is taken out of the running tunnel" sh -c "'$W' suspend $T client1 >/dev/null && ! wg show $T peers | grep -qxF '$KEY1'"
check "and the client can no longer reach the server" noreach $NET.1
check "the file keeps it, commented out" grep -q "^#suspended# PublicKey = $KEY1" /etc/wireguard/$T.conf
sleep 2
check "resume: it is back in the running tunnel" sh -c "'$W' resume $T client1 >/dev/null && wg show $T peers | grep -qxF '$KEY1'"
check "and the client reaches the server again, once it has made a new handshake" reach_again $NET.1
sleep 3
check "watch reported the suspension and the return as events" sh -c "grep -q ' client1 susp ' '$TMP/events.txt' && grep -q ' client1 resume ' '$TMP/events.txt'"

# ---------------------------------------------------------------- rate limits, measured
iperf3 -s -B $NET.1 -p 5277 -D >/dev/null 2>&1; sleep 0.5
FREE=$(mbit down)
check "without a limit the tunnel carries well over 100 Mb/s (it carried $FREE)" test "$FREE" -gt 100
check "peer set --limit 20M/5M is accepted by the kernel" "$W" peer set $T client1 --limit 20M/5M
check "the kernel has a policer on each direction" sh -c "[ \"\$(tc filter show dev $T egress | grep -c police)\" -ge 1 ] && [ \"\$(tc filter show dev $T ingress | grep -c police)\" -ge 1 ]"
DOWN=$(mbit down); UP=$(mbit up)
check "what the client downloads is held near 20 Mb/s (measured $DOWN)" between "$DOWN" 12 23
check "what it uploads is held near 5 Mb/s (measured $UP)" between "$UP" 2 6
check "the tunnel's file has a PostUp line so the limits survive a restart" grep -q "^PostUp = .* limits %i || true" /etc/wireguard/$T.conf
chmod 777 /etc/wireguard
refuse "nothing is changed while others can write to the tunnels' directory" "$W" peer set $T client1 --limit 30M/5M
chmod 700 /etc/wireguard
check "restart: the tunnel comes back with the limits in place" sh -c "'$W' restart $T >/dev/null && [ \"\$(tc filter show dev $T egress | grep -c police)\" -ge 1 ]"
reach_again $NET.1; pkill -f "iperf3 -s -B $NET.1"; iperf3 -s -B $NET.1 -p 5277 -D >/dev/null 2>&1; sleep 0.5
AGAIN=$(mbit down)
check "and still holds after the restart (measured $AGAIN)" between "$AGAIN" 12 23
check "limits --show prints the kernel's counters" sh -c "'$W' limits $T --show | grep -q police"
check "peer set --limit none takes the policers away" sh -c "'$W' peer set $T client1 --limit none >/dev/null && ! tc filter show dev $T egress | grep -q police"
OPEN=$(mbit down)
check "and the tunnel is fast again (it carried $OPEN)" test "$OPEN" -gt 100

# ---------------------------------------------------------------- a quota
"$W" due --quiet >/dev/null 2>&1
check "peer set --quota 20M/day --over 4M" "$W" peer set $T client1 --quota 20M/day --over 4M
"$W" due --quiet >/dev/null 2>&1
inns iperf3 -c $NET.1 -p 5277 -n 16M >/dev/null 2>&1
check "due warns once it has used 80% of its quota" sh -c "'$W' due | grep -q 'client1 on $T has used [89][0-9]% of its quota'"
check "and says so only once" sh -c "! '$W' due | grep -q 'has used'"
inns iperf3 -c $NET.1 -p 5277 -n 10M >/dev/null 2>&1
check "due: over its quota it is held to the rate for that, not suspended" sh -c "'$W' due | grep -q 'client1 on $T is over its quota: held to 4M/4M'"
check "the kernel still has it" sh -c "wg show $T peers | grep -qxF '$KEY1'"
HELD=$(mbit down)
check "and it is held near 4 Mb/s (measured $HELD)" between "$HELD" 2 5
check "usage --reset lets it go, and says so" sh -c "'$W' usage $T --reset client1 | grep -q 'client1 on $T is within its quota again'"
LOOSE=$(mbit down)
check "and it is fast again (it carried $LOOSE)" test "$LOOSE" -gt 100
check "peer set --over suspend: the other thing that can be done at 100%" "$W" peer set $T client1 --over suspend
"$W" usage $T --reset client1 >/dev/null 2>&1
inns iperf3 -c $NET.1 -p 5277 -n 30M >/dev/null 2>&1
check "due: a peer that has used more than its quota is suspended" sh -c "'$W' due | grep -q 'client1 on $T is over its quota'"
check "the kernel no longer has it" sh -c "! wg show $T peers | grep -qxF '$KEY1'"
refuse "resume refuses while it is over" "$W" resume $T client1
check "usage shows what it used, over 100% of the quota" sh -c "'$W' usage $T | grep client1 | grep -Eq '1[0-9]{2}%|[2-9][0-9]{2}%'"
check "usage --reset lets it go, and says so" sh -c "'$W' usage $T --reset client1 | grep -q 'client1 on $T resumed'"
check "the kernel has it again" sh -c "wg show $T peers | grep -qxF '$KEY1'"
check "and the client reaches the server again" reach_again $NET.1
"$W" peer set $T client1 --quota none --over none >/dev/null

# ---------------------------------------------------------------- a new key
check "peer rekey: a new configuration is written" "$W" peer rekey $T client1 -o "$TMP/rekeyed.conf"
check "the client's old key no longer gets through" noreach $NET.1
client_down "$TMP/wgtc0.conf"; cp "$TMP/rekeyed.conf" "$TMP/wgtc0.conf"
check "with the new configuration it does" sh -c "ip netns exec $NS wg-quick up '$TMP/wgtc0.conf' >/dev/null 2>&1 && for i in 1 2 3 4 5 6; do ip netns exec $NS ping -c 1 -W 1 $NET.1 >/dev/null 2>&1 && exit 0; sleep 0.5; done; exit 1"

# ---------------------------------------------------------------- systemd
check "enable: systemd will start it at boot" sh -c "'$W' enable $T >/dev/null && systemctl is-enabled --quiet wg-quick@$T.service"
check "down, then up, go through systemd's unit" sh -c "'$W' down $T >/dev/null && ! ip link show $T >/dev/null 2>&1 && '$W' up $T >/dev/null && systemctl is-active --quiet wg-quick@$T.service && ip link show $T >/dev/null"
check "suspend TUNNEL: down, and not started at boot" sh -c "'$W' suspend $T >/dev/null && ! ip link show $T >/dev/null 2>&1 && ! systemctl is-enabled --quiet wg-quick@$T.service"
refuse "up refuses a suspended tunnel" "$W" up $T
check "doctor says why it is not working" sh -c "'$W' doctor $T | grep -q 'is suspended'"
check "resume TUNNEL: up, and started at boot again" sh -c "'$W' resume $T >/dev/null && ip link show $T >/dev/null && systemctl is-enabled --quiet wg-quick@$T.service"
check "the client reaches the server again" reach_again $NET.1

# ---------------------------------------------------------------- out to the Internet
if [ -z "${SKIP_NAT:-}" ]; then
  client_down "$TMP/wgtc0.conf"
  check "set --nat on, and a restart" sh -c "'$W' set $T --nat on >/dev/null && '$W' restart $T >/dev/null"
  check "nftables has the tunnel's own table, masquerading" sh -c "nft list table inet wgtraf_$T | grep -q masquerade"
  check "forwarding is switched on" test "$(cat /proc/sys/net/ipv4/ip_forward)" = 1
  if [ $UFW = 1 ]; then
    check "doctor says that ufw does not forward from the tunnel" sh -c "'$W' doctor $T | grep -q 'ufw route allow in on $T'"
    ufw route allow in on $T >/dev/null
    check "and no longer, once it does" sh -c "! '$W' doctor $T | grep -q 'ufw route allow'"
  fi
  check "peer add --full-tunnel: a client that sends everything through" "$W" peer add $T client2 --full-tunnel -o "$TMP/wgtd0.conf"
  check "it comes up" client_up "$TMP/wgtd0.conf"
  check "and reaches the Internet through the tunnel and this host" reach 1.1.1.1
  check "the server counted that traffic for client2" sh -c "'$W' status --seconds 0 --json | python3 -c 'import json,sys; t=json.load(sys.stdin)[\"tunnels\"]; p=[p for x in t for p in x[\"peers\"] if p[\"name\"]==\"client2\"][0]; sys.exit(0 if p[\"rx\"] > 0 and p[\"tx\"] > 0 else 1)'"
  client_down "$TMP/wgtd0.conf"
  check "set --nat off takes the table away at once, with no restart" sh -c "'$W' set $T --nat off >/dev/null && ! nft list table inet wgtraf_$T >/dev/null 2>&1"
  check "and it stays away over a restart" sh -c "'$W' restart $T >/dev/null && ! nft list table inet wgtraf_$T >/dev/null 2>&1"
fi

# ---------------------------------------------------------------- a link between two machines
# The far machine is the namespace: "ssh" to it is a script that runs the command there, and its
# tunnels' files are in a directory of its own.
printf '%s\n' '#!/bin/sh' 'while [ "${1#-}" != "$1" ]; do shift; [ "$1" = BatchMode=yes ] || [ "${1#ConnectTimeout}" != "$1" ] || [ "${1#ServerAlive}" != "$1" ] && shift; done' \
  'shift' "exec ip netns exec $NS sh -c \"\$*\"" > "$TMP/nsssh"
mkdir -p "$TMP/b"
if [ $UFW = 1 ]; then ufw allow in on wgtv0 to any port 51878 proto udp >/dev/null; ufw allow in on wgl0 >/dev/null; fi
FAR="--ssh 'sh $TMP/nsssh' --remote-wgtraf 'WGTRAF_DIR=$TMP/b $W'"
check "link: a tunnel is made at both ends and brought up" sh -c "'$W' link local wgtc $FAR --network 10.90.0.0/30 --port 51878 --endpoint-a $LINK.1 --endpoint-b $LINK.2 --routes-b 10.123.0.0/24 --up --psk"
check "this end has the interface, with the far end as its peer" sh -c "[ \"\$(wg show wgl0 peers | wc -l)\" = 1 ]"
check "the far end has it too" sh -c "[ \"\$(ip netns exec $NS wg show wgl0 peers | wc -l)\" = 1 ]"
check "the two ends reach each other through the link" sh -c "for i in 1 2 3 4 5 6 7 8; do ping -c 1 -W 1 10.90.0.2 >/dev/null 2>&1 && exit 0; sleep 0.5; done; exit 1"
check "and both have had a handshake" sh -c "[ \"\$(wg show wgl0 latest-handshakes | awk '{print \$2}')\" -gt 0 ] && [ \"\$(ip netns exec $NS wg show wgl0 latest-handshakes | awk '{print \$2}')\" -gt 0 ]"
check "the two ends hold the same preshared key, which the kernel has too" sh -c "a=\$(wg show wgl0 preshared-keys | awk '{print \$2}'); b=\$(ip netns exec $NS wg show wgl0 preshared-keys | awk '{print \$2}'); [ \${#a} = 44 ] && [ \"\$a\" = \"\$b\" ] && grep -q \"PresharedKey = \$a\" /etc/wireguard/wgl0.conf '$TMP/b/wgl0.conf'"
check "what is behind the far end is routed into the link" sh -c "ip route get 10.123.0.5 | grep -q 'dev wgl0'"
refuse "a second link of the same name is refused" sh -c "'$W' link local wgtc $FAR --network 10.92.0.0/30 --port 51879 --endpoint-a $LINK.1 --endpoint-b $LINK.2"
check "and the first is untouched by that" sh -c "ping -c 1 -W 2 10.90.0.2 >/dev/null && [ -e /etc/wireguard/wgl0.conf ] && [ -e '$TMP/b/wgl0.conf' ]"
check "doctor is content with this end's side of it" "$W" doctor wgl0
"$W" remove wgl0 --purge >/dev/null 2>&1
WGTRAF_DIR="$TMP/b" ip netns exec $NS "$W" remove wgl0 --purge >/dev/null 2>&1

# ---------------------------------------------------------------- what the file does not say
# A tunnel made by hand: its port chosen on the command line, and a mark on its own packets as wg-quick
# gives a tunnel that routes everything. Neither is in its file, and its key need not be. 'wg syncconf'
# would set all three to nothing; a change made through wgtraf must leave them as they are.
if [ ! -e /etc/wireguard/wgt8.conf ] && ! ip link show wgt8 >/dev/null 2>&1; then
  (umask 077; wg genkey > "$TMP/k8")
  printf '[Interface]\nPrivateKey = %s\nAddress = 10.98.0.1/24\n' "$(cat "$TMP/k8")" > /etc/wireguard/wgt8.conf
  chmod 600 /etc/wireguard/wgt8.conf
  ip link add wgt8 type wireguard && wg set wgt8 private-key "$TMP/k8" listen-port 51991 fwmark 51820 \
    && ip addr add 10.98.0.1/24 dev wgt8 && ip link set wgt8 up
  check "a peer is added to a tunnel whose port and mark are not in its file" sh -c "'$W' peer add wgt8 far --public-key \"\$(wg genkey | wg pubkey)\" >/dev/null && [ \"\$(wg show wgt8 peers | wc -l)\" = 1 ]"
  FAR=$(wg show wgt8 peers | head -1)
  # 'wg syncconf' leaves a peer the preshared key it has where the file gives it none.
  check "peer set --new-psk: the running peer has a preshared key" sh -c "'$W' peer set wgt8 far --new-psk >/dev/null && wg show wgt8 preshared-keys | grep -F '$FAR' | grep -qv '(none)'"
  check "peer set --no-psk: and none again, without a restart" sh -c "'$W' peer set wgt8 far --no-psk >/dev/null && wg show wgt8 preshared-keys | grep -F '$FAR' | grep -q '(none)'"
  check "the port it listens on is as it was" sh -c "[ \"\$(wg show wgt8 listen-port)\" = 51991 ]"
  check "and the mark on its own packets" sh -c "[ \"\$(wg show wgt8 fwmark)\" = 0xca6c ]"
  check "and its key" sh -c "[ \"\$(wg show wgt8 public-key)\" = \"\$(wg pubkey < '$TMP/k8')\" ]"
  check "a limit on a peer that routes everything is put in place" sh -c "'$W' peer add wgt8 all --public-key \"\$(wg genkey | wg pubkey)\" --allowed-ips 0.0.0.0/0 --limit 5M >/dev/null && tc filter show dev wgt8 egress | grep -q police"
  check "and the kernel lets the peer beside it through, asked before the one that routes everything" sh -c "tc filter show dev wgt8 egress | awk '/pref/ {p=\$5} /gact action pass/ {a=p} /police/ {b=p} END {exit !(a != \"\" && b != \"\" && a < b)}'"
  check "the mark and the port are still as they were after that" sh -c "[ \"\$(wg show wgt8 fwmark)\" = 0xca6c ] && [ \"\$(wg show wgt8 listen-port)\" = 51991 ]"
  # What a peer has used is kept under its key. A new key, and then the old one back by undo, must
  # both leave the count with the peer.
  cat > "$TMP/far.py" <<'PY'
import json, re, sys
key = re.search(r"# Name = far\n(?:.*\n)*?PublicKey = (\S+)", open("/etc/wireguard/wgt8.conf").read()).group(1)
path = "/etc/wireguard/.wgtraf-usage.json"
data = json.load(open(path))
if len(sys.argv) > 1:
    data["wgt8/" + key]["used"] = int(sys.argv[1])
    json.dump(data, open(path, "w"))
print(key, data.get("wgt8/" + key, {}).get("used"))
PY
  "$W" usage wgt8 >/dev/null 2>&1
  FARKEY=$(python3 "$TMP/far.py" 12345 | cut -d' ' -f1)
  check "peer rekey: what the peer has used goes with it to the new key" sh -c "'$W' peer rekey wgt8 far --server-endpoint 192.0.2.1:51991 -o '$TMP/far.conf' >/dev/null && [ \"\$(python3 '$TMP/far.py' | cut -d' ' -f2)\" = 12345 ] && ! wg show wgt8 peers | grep -qF '$FARKEY'"
  check "undo after it: the old key is back in the kernel, and the count is still the peer's" sh -c "'$W' undo wgt8 >/dev/null && [ \"\$(python3 '$TMP/far.py')\" = '$FARKEY 12345' ] && wg show wgt8 peers | grep -qF '$FARKEY'"
  # A network this machine is itself on has its route by another device: that route is not taken.
  if ip link add wgtdum type dummy 2>/dev/null; then
    ip addr add 10.96.5.1/24 dev wgtdum && ip link set wgtdum up
    check "a peer for a network that already has a route by another device: said, and the route left where it is" sh -c "'$W' peer add wgt8 lan --public-key \"\$(wg genkey | wg pubkey)\" --allowed-ips 10.96.5.0/24 | grep -q '10.96.5.0/24 already has a route by wgtdum' && ip route show exact 10.96.5.0/24 | grep -q 'dev wgtdum' && ! ip route show exact 10.96.5.0/24 | grep -q 'dev wgt8'"
    check "check warns that the tunnel will not start while that route is there" sh -c "'$W' check wgt8 | grep -q '10.96.5.0/24, an AllowedIP of lan, already has a route by wgtdum'"
    ip link del wgtdum 2>/dev/null
    check "and no longer, once the route is gone" sh -c "! '$W' check wgt8 | grep -q 'already has a route'"
  fi
  # A file that is a symbolic link: said as a command opens, and said again by the change that
  # puts a file in the link's place.
  mv /etc/wireguard/wgt8.conf "$TMP/real8.conf" && ln -s "$TMP/real8.conf" /etc/wireguard/wgt8.conf
  check "a tunnel's file that is a symbolic link is warned of as a command opens" sh -c "'$W' list 2>&1 >/dev/null | grep -q 'wgt8.conf is a symbolic link to'"
  check "a change puts a file in the link's place and says so; the tunnel runs on as it was" sh -c "'$W' peer set wgt8 far --keepalive 25 2>/dev/null | grep -q 'was a symbolic link' && [ ! -L /etc/wireguard/wgt8.conf ] && ! grep -q 'PersistentKeepalive' '$TMP/real8.conf' && [ \"\$(wg show wgt8 listen-port)\" = 51991 ]"
  ip link del wgt8 2>/dev/null
  rm -f /etc/wireguard/wgt8.conf /etc/wireguard/wgt8.conf.bak
fi

# ---------------------------------------------------------------- the end of it
check "remove --purge: the interface, the unit and the file are gone" sh -c "'$W' remove $T --purge >/dev/null && ! ip link show $T >/dev/null 2>&1 && ! systemctl is-enabled --quiet wg-quick@$T.service && [ ! -e /etc/wireguard/$T.conf ]"

echo
echo "$pass passed, $fail failed"
[ $fail = 0 ]
