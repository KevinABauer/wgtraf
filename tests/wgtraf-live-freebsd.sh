#!/usr/bin/env bash
# tests/wgtraf-live-freebsd.sh: wgtraf against the real thing, on FreeBSD. On a
# machine you can afford to break, as root, with wireguard-tools (which brings
# bash), python3 and iperf3 installed:
#
#   tests/wgtraf-live-freebsd.sh
#   WGTRAF=/usr/local/bin/wgtraf tests/wgtraf-live-freebsd.sh    # the installed one
#
# It makes a tunnel wgt0 in /usr/local/etc/wireguard, which must not exist, and
# a jail "wgtc" with a network stack of its own (VNET), joined to the host by an
# epair, in which a real client is brought up with wg-quick from the
# configuration wgtraf hands out. Then it checks, against the kernel and not
# against wgtraf's own word: that peers are added, suspended, resumed and
# rekeyed in the running tunnel; that routes are added and taken away; that a
# quota suspends and releases; that rc.conf is kept and the wireguard service
# starts and stops what wgtraf enabled; that what is not done on FreeBSD yet is
# refused in words; that ping and doctor see what is there; and that the
# display draws the real tunnel. Everything it made is removed at the end, pass
# or fail. rc.conf must not name any tunnel of its own beforehand.
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd)
W=${WGTRAF:-$HERE/wgtraf}
D=/usr/local/etc/wireguard
T=wgt0 JAIL=wgtc PORT=51877 NET=10.77.0 LINK=10.99.77
TMP=$(mktemp -d)
pass=0 fail=0 EP=""

ok()   { pass=$((pass + 1)); echo "ok    $1"; }
bad()  { fail=$((fail + 1)); echo "FAIL  $1"; [ -n "${2:-}" ] && echo "      $2" | head -5; }
# What a command says is taken from a file, never a pipe: wg-quick leaves a route monitor running
# while a tunnel is up, and a pipe it had inherited would never close.
check() { local d=$1; shift; if "$@" > "$TMP/said" 2>&1 < /dev/null; then ok "$d"; else bad "$d" "$(cat "$TMP/said")"; fi; }
refuse() { local d=$1; shift; if "$@" > "$TMP/said" 2>&1 < /dev/null; then bad "$d" "$(cat "$TMP/said")"; else ok "$d"; fi; }
inj() { jexec $JAIL "$@"; }
reach() { local i; for i in 1 2 3 4 5 6; do inj ping -c 1 -t 1 "$1" >/dev/null 2>&1 && return 0; sleep 0.5; done; return 1; }
noreach() { ! inj ping -c 2 -t 2 "$1" >/dev/null 2>&1; }
# After the server has forgotten the client (a resume, a restart) the client only starts a new
# handshake once it has gone unanswered for about 15 seconds. That is WireGuard, not wgtraf.
reach_again() { local i; for i in $(seq 1 30); do inj ping -c 1 -t 1 "$1" >/dev/null 2>&1 && return 0; done; return 1; }
client_up() { inj wg-quick up "$1" >/dev/null 2>&1 < /dev/null; }
client_down() { inj wg-quick down "$1" >/dev/null 2>&1 < /dev/null; }
json() { python3 -c "import json,sys; d=json.load(sys.stdin); $1"; }

cleanup() {
  set +e
  pkill -f "iperf3 -s -B $NET.1" 2>/dev/null
  [ -f "$TMP/wgtc0.conf" ] && client_down "$TMP/wgtc0.conf"
  jail -r $JAIL 2>/dev/null
  "$W" remove $T --purge >/dev/null 2>&1 < /dev/null
  ifconfig $T destroy 2>/dev/null
  ifconfig wgt8 destroy 2>/dev/null
  route -q -n delete -inet 10.96.5.0/24 2>/dev/null
  [ -n "$EP" ] && ifconfig "$EP" destroy 2>/dev/null
  rm -f $D/$T.conf $D/$T.conf.bak $D/wgt8.conf $D/wgt8.conf.bak
  sysrc -x wireguard_interfaces wireguard_enable >/dev/null 2>&1
  ls $D/*.conf >/dev/null 2>&1 || rm -f $D/.wgtraf-usage.json $D/.wgtraf.lock      # nothing of ours is left
  rm -rf "$TMP"
}
trap cleanup EXIT

[ "$(uname -s)" = FreeBSD ] || { echo "wgtraf-live-freebsd: this is for FreeBSD; tests/wgtraf-live.sh is the one for Linux"; exit 2; }
[ "$(id -u)" = 0 ] || { echo "wgtraf-live-freebsd: run as root"; exit 2; }
for c in wg wg-quick iperf3 python3 script jail jexec sysrc; do
  command -v $c >/dev/null || { echo "wgtraf-live-freebsd: $c is not installed"; exit 2; }
done
[ -e $D/$T.conf ] && { echo "wgtraf-live-freebsd: $D/$T.conf exists; not touching it"; exit 2; }
ifconfig $T >/dev/null 2>&1 && { echo "wgtraf-live-freebsd: an interface $T exists; not touching it"; exit 2; }
[ -n "$(sysrc -n wireguard_interfaces 2>/dev/null)" ] && { echo "wgtraf-live-freebsd: rc.conf already names tunnels in wireguard_interfaces; not touching it"; exit 2; }
jls -j $JAIL >/dev/null 2>&1 && { echo "wgtraf-live-freebsd: a jail $JAIL exists; not touching it"; exit 2; }

echo "wgtraf-live-freebsd: $("$W" --version), FreeBSD $(freebsd-version), endpoint $LINK.1:$PORT"
EP=$(ifconfig epair create) || exit 2
EPB=${EP%a}b
ifconfig "$EP" inet $LINK.1/30 up
jail -c name=$JAIL vnet persist path=/ allow.raw_sockets=1 > /dev/null || exit 2
ifconfig "$EPB" vnet $JAIL
inj ifconfig lo0 inet 127.0.0.1/8 up
inj ifconfig "$EPB" inet $LINK.2/30 up
inj route -q add default $LINK.1 > /dev/null

# ---------------------------------------------------------------- the tunnel
check "add --up: the tunnel is made and brought up" "$W" add $T --address $NET.1/24 --port $PORT --endpoint $LINK.1 --up
check "the kernel has the interface, listening on the port asked for" test "$(wg show $T listen-port)" = $PORT
check "its file is where FreeBSD keeps them, readable by root only" test "$(stat -f %Lp $D/$T.conf)" = 600
check "list shows it up" sh -c "'$W' list | grep -q '^$T  *up '"
check "wgtraf comes back at once, although wg-quick left its route monitor running" sh -c "pgrep -f 'route -n monitor' >/dev/null"

# ---------------------------------------------------------------- a peer
check "peer add -o: a client's configuration is written" "$W" peer add $T client1 -o "$TMP/wgtc0.conf"
KEY1=$("$W" peer list $T --json | json 'print([p["public_key"] for p in d if p["name"]=="client1"][0])')
check "the running tunnel has the new peer, without a restart" sh -c "wg show $T peers | grep -qxF '$KEY1'"
check "a real client, in a jail with a network of its own, comes up from that configuration" client_up "$TMP/wgtc0.conf"
check "and reaches the server through the tunnel" reach $NET.1
check "the kernel shows a handshake with it" sh -c "[ \"\$(wg show $T latest-handshakes | awk '{print \$2}')\" -gt 0 ]"
check "status says it is up" sh -c "'$W' status --seconds 0 --json | python3 -c 'import json,sys; t=json.load(sys.stdin)[\"tunnels\"]; p=[p for x in t for p in x[\"peers\"] if p[\"name\"]==\"client1\"][0]; sys.exit(0 if p[\"state\"]==\"up\" else 1)'"
check "status --ping times a round trip through the tunnel, by the kernel's own receive time" sh -c "'$W' status --ping --seconds 3 --json | python3 -c 'import json,sys; t=json.load(sys.stdin)[\"tunnels\"]; p=[p for x in t for p in x[\"peers\"] if p[\"name\"]==\"client1\"][0]; sys.exit(0 if isinstance(p[\"ping\"], float) and 0 < p[\"ping\"] < 0.5 else 1)'"
check "doctor finds nothing wrong with it" "$W" doctor $T client1
check "doctor: its packets are routed into the tunnel, read from route(8)" sh -c "'$W' doctor $T client1 | grep -q 'are routed into $T'"
check "doctor: it answers ping" sh -c "'$W' doctor $T client1 | grep -q 'answers ping'"
check "check finds nothing wrong with the file" sh -c "'$W' check $T | grep -q '^0 errors'"

# ---------------------------------------------------------------- the display, on the real tunnel
script -q /dev/null env TERM=xterm-256color LINES=30 COLUMNS=100 "$W" monitor --snapshot "$TMP/screen.txt" --snapshot-after 2.5 --save-dir "$TMP" > /dev/null 2>&1 < /dev/null
check "the display draws the real tunnel and its peer" sh -c "grep -q '│$T ' '$TMP/screen.txt' && grep -q 'client1' '$TMP/screen.txt' && grep -q '$LINK.2:' '$TMP/screen.txt'"
script -q /dev/null env TERM=xterm-256color LINES=30 COLUMNS=100 "$W" monitor --page traffic --ping --snapshot "$TMP/traffic.txt" --snapshot-after 3.5 --save-dir "$TMP" > /dev/null 2>&1 < /dev/null
check "the traffic page lists it as a user" sh -c "grep -q 'Top users' '$TMP/traffic.txt' && grep -q 'client1' '$TMP/traffic.txt'"

# ---------------------------------------------------------------- routes
check "a network behind a peer gets its route, into the tunnel" sh -c "'$W' peer add $T site --public-key \"\$(wg genkey | wg pubkey)\" --allowed-ips $NET.9/32,192.168.77.0/24 >/dev/null && netstat -rn -f inet | grep -q '^192.168.77.0/24 .* $T\$'"
check "and loses it when the network is taken out of the peer" sh -c "'$W' peer set $T site --allowed-ips $NET.9/32 >/dev/null && ! netstat -rn -f inet | grep -q '^192.168.77.0/24'"
check "an IPv6 network as well" sh -c "'$W' peer set $T site --allowed-ips $NET.9/32,fd77:9::/64 >/dev/null && netstat -rn -f inet6 | grep -q '^fd77:9::/64 .* $T\$'"
route -q -n add -inet 10.96.5.0/24 $LINK.2
check "a network that another interface already has a route to: said, and the route left where it is" sh -c "'$W' peer add $T lan --public-key \"\$(wg genkey | wg pubkey)\" --allowed-ips 10.96.5.0/24 | grep -q '10.96.5.0/24 already has a route by $EP' && netstat -rn -f inet | grep -q '^10.96.5.0/24 .* $EP\$'"
check "check warns that the tunnel will not start while that route is there" sh -c "'$W' check $T | grep -q '10.96.5.0/24, an AllowedIP of lan, already has a route by $EP'"
route -q -n delete -inet 10.96.5.0/24
check "and no longer, once the route is gone" sh -c "! '$W' check $T | grep -q 'already has a route'"
"$W" peer remove $T lan > /dev/null 2>&1; "$W" peer remove $T site > /dev/null 2>&1

# ---------------------------------------------------------------- undo
"$W" peer add $T passing --public-key "$(wg genkey | wg pubkey)" > /dev/null
check "a peer just added is in the running tunnel" test "$(wg show $T peers | wc -l | tr -d ' ')" = 2
check "undo takes it out again, file and kernel" sh -c "'$W' undo $T >/dev/null && [ \"\$(wg show $T peers | wc -l | tr -d ' ')\" = 1 ] && ! grep -q passing $D/$T.conf"
check "undo again puts it back" sh -c "'$W' undo $T >/dev/null && [ \"\$(wg show $T peers | wc -l | tr -d ' ')\" = 2 ]"
"$W" peer remove $T passing > /dev/null

# ---------------------------------------------------------------- suspend, resume
( timeout 12 "$W" watch --interval 1 --metrics-listen 127.0.0.1:9586 --metrics-interval 1 --metrics-file "$TMP/wgtraf.prom" > "$TMP/events.txt" 2>&1 < /dev/null & )
sleep 2
check "suspend: the peer is out of the running tunnel" sh -c "'$W' suspend $T client1 >/dev/null && ! wg show $T peers | grep -qxF '$KEY1'"
check "and can no longer reach the server" noreach $NET.1
check "the port the tunnel listens on is as it was" test "$(wg show $T listen-port)" = $PORT
check "resume: it is back in the running tunnel" sh -c "'$W' resume $T client1 >/dev/null && wg show $T peers | grep -qxF '$KEY1'"
check "and reaches the server again" reach_again $NET.1
sleep 9
check "watch saw it suspended and resumed" sh -c "grep -q ' susp ' '$TMP/events.txt' && grep -q ' resume ' '$TMP/events.txt'"
check "and kept Prometheus metrics of the tunnel in a file" sh -c "grep -q '^wgtraf_tunnel_up{tunnel=\"$T\"} 1' '$TMP/wgtraf.prom'"

# ---------------------------------------------------------------- what is not done here yet
refuse "a rate limit is refused" "$W" peer set $T client1 --limit 10M
check "in words that say what can be had instead" sh -c "'$W' peer set $T client1 --limit 10M 2>&1 | grep -q 'not done on FreeBSD yet'"
refuse "a quota that would hold to a rate is refused" "$W" peer set $T client1 --quota 10M
refuse "NAT is refused" "$W" set $T --nat on
check "and the file says nothing of any of them" sh -c "! grep -Eq 'Limit|Quota|wgtraf nat' $D/$T.conf"

# ---------------------------------------------------------------- a quota that suspends
iperf3 -s -B $NET.1 -p 5277 -D > /dev/null 2>&1
sleep 1
check "a quota that suspends is taken" "$W" peer set $T client1 --quota 10M --over suspend
"$W" due > /dev/null 2>&1
inj iperf3 -c $NET.1 -p 5277 -n 16M > /dev/null 2>&1
check "due suspends the peer once it has used its quota up" sh -c "'$W' due | grep -q 'client1 on $T is over its quota, so suspended'"
check "it is out of the running tunnel" sh -c "! wg show $T peers | grep -qxF '$KEY1'"
check "usage shows what it used, over 100% of the quota" sh -c "'$W' usage $T | grep client1 | grep -Eq '1[0-9]{2}%|[2-9][0-9]{2}%'"
check "usage --reset lets it go, and says so" sh -c "'$W' usage $T --reset client1 | grep -q 'client1 on $T resumed'"
check "and it reaches the server again" reach_again $NET.1
"$W" peer set $T client1 --quota none > /dev/null 2>&1

# ---------------------------------------------------------------- a new key
check "peer rekey: a new configuration is written" "$W" peer rekey $T client1 -o "$TMP/rekeyed.conf"
check "the old key no longer works" noreach $NET.1
client_down "$TMP/wgtc0.conf"; cp "$TMP/rekeyed.conf" "$TMP/wgtc0.conf"
check "the new one does" sh -c "jexec $JAIL wg-quick up '$TMP/wgtc0.conf' >/dev/null 2>&1 </dev/null; for i in 1 2 3 4 5 6 7 8; do jexec $JAIL ping -c 1 -t 1 $NET.1 >/dev/null 2>&1 && exit 0; done; exit 1"
check "a preshared key is given to the running peer" sh -c "'$W' peer set $T client1 --new-psk >/dev/null && wg show $T preshared-keys | grep -vq '(none)'"
check "and taken away again without a restart" sh -c "'$W' peer set $T client1 --no-psk >/dev/null && ! wg show $T preshared-keys | grep -vq '(none)'"

# ---------------------------------------------------------------- at boot: rc.conf and the wireguard service
check "enable: the tunnel is named in rc.conf and the service switched on" sh -c "'$W' enable $T >/dev/null && [ \"\$(sysrc -n wireguard_interfaces)\" = $T ] && [ \"\$(sysrc -n wireguard_enable)\" = YES ]"
check "list shows that it starts at boot" sh -c "'$W' list | grep -q '^$T  *up  *yes '"
check "the service stops what wgtraf enabled" sh -c "service wireguard stop >/dev/null 2>&1 </dev/null; ! ifconfig $T >/dev/null 2>&1"
check "and starts it, as it will at boot" sh -c "service wireguard start >/dev/null 2>&1 </dev/null; [ \"\$(wg show $T listen-port)\" = $PORT ]"
check "suspend TUNNEL: down, and out of rc.conf's list" sh -c "'$W' suspend $T >/dev/null && ! ifconfig $T >/dev/null 2>&1 && [ -z \"\$(sysrc -n wireguard_interfaces)\" ]"
refuse "a suspended tunnel is not brought up" "$W" up $T
check "resume TUNNEL: in the list again, and up" sh -c "'$W' resume $T >/dev/null && [ \"\$(sysrc -n wireguard_interfaces)\" = $T ] && [ \"\$(wg show $T listen-port)\" = $PORT ]"
check "the client finds it again" reach_again $NET.1
check "disable: out of the list, and still running" sh -c "'$W' disable $T >/dev/null && [ -z \"\$(sysrc -n wireguard_interfaces)\" ] && [ \"\$(wg show $T listen-port)\" = $PORT ]"
check "down, then up" sh -c "'$W' down $T >/dev/null && ! ifconfig $T >/dev/null 2>&1 && '$W' up $T >/dev/null && [ \"\$(wg show $T listen-port)\" = $PORT ]"

# ---------------------------------------------------------------- what the file does not say
# A tunnel made by hand: the kernel has its port and a mark, and its file has neither. 'wg syncconf'
# sets what the file leaves out to nothing (seen on this kernel, as on Linux); a change made
# through wgtraf must leave them as they are.
if [ ! -e $D/wgt8.conf ] && ! ifconfig wgt8 >/dev/null 2>&1; then
  (umask 077; wg genkey > "$TMP/k8")
  printf '[Interface]\nPrivateKey = %s\nAddress = 10.98.0.1/24\n' "$(cat "$TMP/k8")" > $D/wgt8.conf
  chmod 600 $D/wgt8.conf
  ifconfig wg create name wgt8 > /dev/null && wg set wgt8 private-key "$TMP/k8" listen-port 51991 fwmark 51820 \
    && ifconfig wgt8 inet 10.98.0.1/24 up
  check "a peer is added to a tunnel whose port and mark are not in its file" sh -c "'$W' peer add wgt8 far --public-key \"\$(wg genkey | wg pubkey)\" >/dev/null && [ \"\$(wg show wgt8 peers | wc -l | tr -d ' ')\" = 1 ]"
  check "the port it listens on is as it was" sh -c "[ \"\$(wg show wgt8 listen-port)\" = 51991 ]"
  check "and the mark on its own packets" sh -c "[ \"\$(wg show wgt8 fwmark)\" = 0xca6c ]"
  check "and its key" sh -c "[ \"\$(wg show wgt8 public-key)\" = \"\$(wg pubkey < '$TMP/k8')\" ]"
  # What a peer has used is kept under its key: a new key, and the old one back by undo, leave it with the peer.
  cat > "$TMP/far.py" <<'PY'
import json, re, sys
key = re.search(r"# Name = far\n(?:.*\n)*?PublicKey = (\S+)", open("/usr/local/etc/wireguard/wgt8.conf").read()).group(1)
path = "/usr/local/etc/wireguard/.wgtraf-usage.json"
data = json.load(open(path))
if len(sys.argv) > 1:
    data["wgt8/" + key]["used"] = int(sys.argv[1])
    json.dump(data, open(path, "w"))
print(key, data.get("wgt8/" + key, {}).get("used"))
PY
  "$W" usage wgt8 > /dev/null 2>&1
  FARKEY=$(python3 "$TMP/far.py" 12345 | cut -d' ' -f1)
  check "peer rekey: what the peer has used goes with it to the new key" sh -c "'$W' peer rekey wgt8 far --server-endpoint 192.0.2.1:51991 -o '$TMP/far.conf' >/dev/null && [ \"\$(python3 '$TMP/far.py' | cut -d' ' -f2)\" = 12345 ] && ! wg show wgt8 peers | grep -qF '$FARKEY'"
  check "undo after it: the old key is back in the kernel, and the count is still the peer's" sh -c "'$W' undo wgt8 >/dev/null && [ \"\$(python3 '$TMP/far.py')\" = '$FARKEY 12345' ] && wg show wgt8 peers | grep -qF '$FARKEY'"
  mv $D/wgt8.conf "$TMP/real8.conf" && ln -s "$TMP/real8.conf" $D/wgt8.conf
  check "a tunnel's file that is a symbolic link is warned of as a command opens" sh -c "'$W' list 2>&1 >/dev/null | grep -q 'wgt8.conf is a symbolic link to'"
  check "a change puts a file in the link's place and says so; the tunnel runs on as it was" sh -c "'$W' peer set wgt8 far --keepalive 25 2>/dev/null | grep -q 'was a symbolic link' && [ ! -L $D/wgt8.conf ] && [ \"\$(wg show wgt8 listen-port)\" = 51991 ]"
  ifconfig wgt8 destroy 2>/dev/null
  rm -f $D/wgt8.conf $D/wgt8.conf.bak
fi

# ---------------------------------------------------------------- the end of it
client_down "$TMP/wgtc0.conf"
check "remove --purge: the interface, its place in rc.conf and the file are gone" sh -c "'$W' enable $T >/dev/null && '$W' remove $T --purge >/dev/null && ! ifconfig $T >/dev/null 2>&1 && [ -z \"\$(sysrc -n wireguard_interfaces)\" ] && [ ! -e $D/$T.conf ]"
check "no route monitor is left behind" sh -c "! pgrep -f 'route -n monitor' >/dev/null"

echo
echo "$pass passed, $fail failed"
[ $fail = 0 ]
