#!/bin/sh
# Three machines joined in a triangle by 'wgtraf link', tested over the tunnels, and taken apart again.
#
#   tests/wgtraf-mesh.sh HOST-A HOST-B HOST-C
#
# Run it on a Unix machine that reaches all three as root over SSH ('ssh HOST', so ~/.ssh/config says
# how); 'local' is the machine it is run on. Each needs the same wgtraf as this one, wg and wg-quick.
# The three may be different systems: that is what it is for. It makes
#
#   wgl1  HOST-A - HOST-B   NET.0/30   with a preshared key
#   wgl2  HOST-B - HOST-C   NET.4/30
#   wgl3  HOST-C - HOST-A   NET.8/30
#
# and removes them at the end, also when it is stopped half way. In the environment:
#   WGTRAF        the wgtraf to run here (default: the one beside this script's directory)
#   NET           the first three bytes of the links' networks (default 10.90.0)
#   ENDPOINT_A, ENDPOINT_B, ENDPOINT_C
#                 the address at which the others reach each machine (default: the host's name
#                 without its login name; needed for 'local' and for a name only ~/.ssh/config knows)
#   KEEP=1        leave the tunnels in place at the end
# Each machine's firewall has to let the links' UDP ports in from the other two, or at least let
# out what it sends: each end calls the other, so one open side is enough for a pair.

[ $# = 3 ] || { sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
A=$1 B=$2 C=$3
HERE=$(cd "$(dirname "$0")/.." && pwd)
W=${WGTRAF:-$HERE/wgtraf}
NET=${NET:-10.90.0}
PASS=0 FAIL=0

ok()   { PASS=$((PASS + 1)); echo "ok    $1"; }
bad()  { FAIL=$((FAIL + 1)); echo "FAIL  $1"; [ -z "$2" ] || echo "$2" | sed 's/^/        /'; }
note() { echo "      $1"; }
on()   { h=$1; shift; if [ "$h" = local ]; then sh -c "$*"; else ssh -o BatchMode=yes -o ConnectTimeout=15 "$h" "$*"; fi < /dev/null; }
reach() { eval "e=\${ENDPOINT_$1:-}"; if [ -n "$e" ]; then echo "$e"; else echo "${2##*@}"; fi; }
addr() { echo "$NET.$1"; }
field() { python3 -c 'import json, sys
d = json.load(sys.stdin)
for t in d["tunnels"]:
    host, _, name = t["name"].rpartition(":")
    if name in ("wgl1", "wgl2", "wgl3"):
        for p in t["peers"]:
            print(host or "-", name, p["name"], p["state"], int(bool(p["latest_handshake"])), int(p["preshared_key"]), p["rx"], p["tx"])'; }
status() { "$W" status --host "$A,$B,$C" --json --seconds 0 2> /dev/null | field; }
avg()  { sed -n 's/.*= *[0-9.]*\/\([0-9.]*\)\/.*/\1/p' | tail -1; }

EA=$(reach A "$A") EB=$(reach B "$B") EC=$(reach C "$C")
for e in "$EA" "$EB" "$EC"; do
    [ "$e" != local ] || { echo "say at what address the others reach 'local': ENDPOINT_A, _B or _C"; exit 2; }
done

apart() {
    for pair in "$A wgl1" "$B wgl1" "$B wgl2" "$C wgl2" "$C wgl3" "$A wgl3"; do
        set -- $pair
        on "$1" "wgtraf remove $2 --purge" > /dev/null 2>&1
    done
}
trap 'echo; echo "stopped: taking the three links apart"; apart; exit 130' INT TERM HUP

echo "== the three machines"
MINE=$("$W" --version 2>&1)
for h in "$A" "$B" "$C"; do
    sys=$(on "$h" "uname -sr" 2>&1 | tail -1)
    ver=$(on "$h" "wgtraf --version" 2>&1 | tail -1)
    if [ "$ver" = "$MINE" ]; then ok "$h: $sys, $ver"; else bad "$h: its wgtraf is not this one ($MINE)" "$sys: $ver"; fi
    had=$(on "$h" "wgtraf list" 2>&1 | grep -c '^wgl[123] ')
    [ "$had" = 0 ] || { echo "$h already has a tunnel called wgl1, wgl2 or wgl3: nothing was touched"; exit 1; }
done
[ $FAIL = 0 ] || { echo "$PASS passed, $FAIL failed"; exit 1; }

echo "== three links"
link() {    # NAME HOST-1 HOST-2 ENDPOINT-1 ENDPOINT-2 FOURTH-BYTE [--psk]
    said=$("$W" link "$2" "$3" --network "$(addr "$6")/30" --name "$1" --endpoint-a "$4" --endpoint-b "$5" $7 --up 2>&1)
    if [ $? = 0 ]; then ok "link $1: $2 $(addr $(($6 + 1))) - $3 $(addr $(($6 + 2)))${7:+, with a preshared key}"
    else bad "link $1: $2 - $3" "$said"; fi
}
link wgl1 "$A" "$B" "$EA" "$EB" 0 --psk
link wgl2 "$B" "$C" "$EB" "$EC" 4
link wgl3 "$C" "$A" "$EC" "$EA" 8

echo "== handshakes"
n=0
while :; do
    S=$(status)
    up=$(echo "$S" | awk '$4 == "up" && $5 == 1' | grep -c .)
    [ "$up" = 6 ] && break
    n=$((n + 1)); [ $n -lt 20 ] || break
    sleep 2
done
if [ "$up" = 6 ]; then ok "all six ends have shaken hands, seen from here by 'status --host' over SSH"
else bad "only $up of six ends have shaken hands" "$S"; fi
psk=$(echo "$S" | awk '{ print $2 ":" $6 }' | sort | tr '\n' ' ')
if [ "$psk" = "wgl1:1 wgl1:1 wgl2:0 wgl2:0 wgl3:0 wgl3:0 " ]; then ok "wgl1 has a preshared key at both ends, and only wgl1"
else bad "the preshared key is not where it was asked for" "$psk"; fi

echo "== through the tunnels"
ping6() {
    for way in "$A $(addr 2) wgl1 $B" "$B $(addr 1) wgl1 $A" "$B $(addr 6) wgl2 $C" "$C $(addr 5) wgl2 $B" \
               "$C $(addr 10) wgl3 $A" "$A $(addr 9) wgl3 $C"; do
        set -- $way
        out=$(on "$1" "ping -c 5 $2" 2>&1)
        if echo "$out" | grep -q '[ ,]0\(\.0\)\{0,1\}% packet loss'; then ok "$3: $1 pings $4 at $2, $(echo "$out" | avg) ms"
        else bad "$3: $1 cannot ping $4 at $2" "$(echo "$out" | tail -3)"; fi
    done
}
ping6
for h in "$A" "$B" "$C"; do
    out=$(on "$h" "wgtraf check" 2>&1)
    if [ $? = 0 ] && echo "$out" | grep -q '^0 errors, 0 warnings'; then ok "$h: 'wgtraf check' finds nothing wrong in its files"
    else bad "$h: 'wgtraf check' complains" "$out"; fi
done
S=$(status)
dry=$(echo "$S" | awk '$7 == 0 || $8 == 0' | grep -c .)
if [ "$dry" = 0 ]; then ok "every end has counted bytes in and bytes out"; else bad "an end has counted nothing" "$S"; fi

echo "== one end suspends its peer, the other end sees it"
PEER=$(on "$B" "wgtraf status --interface wgl1 --json --seconds 0" 2> /dev/null | field | awk '{ print $3 }')
out=$(on "$B" "wgtraf suspend wgl1 '$PEER'" 2>&1)
if [ $? = 0 ]; then ok "$B: $out"; else bad "$B: suspend wgl1 $PEER" "$out"; fi
if on "$A" "ping -c 2 $(addr 2)" 2>&1 | grep -q '[ ,]0\(\.0\)\{0,1\}% packet loss'; then bad "wgl1 still carries packets while suspended"
else ok "wgl1 carries nothing while $B has $PEER suspended"; fi
if on "$C" "ping -c 2 $(addr 5)" 2>&1 | grep -q '[ ,]0\(\.0\)\{0,1\}% packet loss'; then ok "wgl2, on the same machine, is not touched by it"
else bad "wgl2 stopped as well"; fi
out=$(on "$B" "wgtraf resume wgl1 '$PEER'" 2>&1)
if [ $? = 0 ]; then ok "$B: $out"; else bad "$B: resume wgl1 $PEER" "$out"; fi
sleep 1
if on "$A" "ping -c 3 $(addr 2)" 2>&1 | grep -q '[ ,]0\(\.0\)\{0,1\}% packet loss'; then ok "wgl1 carries packets again"
else bad "wgl1 did not come back after resume"; fi

echo "== how fast (where iperf3 is at both ends of a link; not a check)"
speed() {    # NAME CLIENT SERVER SERVER'S-ADDRESS
    if on "$2" "command -v iperf3" > /dev/null 2>&1 && on "$3" "command -v iperf3" > /dev/null 2>&1; then
        for way in "" -R; do
            on "$3" "iperf3 -s -1 -D -B $4 > /dev/null 2>&1"
            sleep 1
            got=$(on "$2" "iperf3 -c $4 -t 5 $way" 2>&1 | awk '/receiver/ { print $(NF-2), $(NF-1) }' | tail -1)
            if [ -z "$way" ]; then note "$1: ${got:-not measured} from $2 to $3"
            else note "$1: ${got:-not measured} from $3 to $2"; fi
        done
    else note "$1: no iperf3 at both of $2 and $3"; fi
}
speed wgl1 "$A" "$B" "$(addr 2)"
speed wgl2 "$C" "$B" "$(addr 5)"
speed wgl3 "$A" "$C" "$(addr 9)"

echo "== the whole of it in one table"
"$W" status --host "$A,$B,$C" --seconds 1 2>&1 | grep -E '^Tunnel|wgl[123]|^$' | sed 's/^/      /'
out=$("$W" top --host "$A,$B,$C" --seconds 1 --sort total 2>&1)
if [ $? = 0 ] && [ "$(echo "$out" | grep -c 'wgl[123]')" = 6 ]; then ok "'top --host' lists the six ends by what they have carried"
else bad "'top --host' did not list the six ends" "$out"; fi

if [ -n "$KEEP" ]; then
    echo "== left in place (KEEP): wgl1, wgl2, wgl3"
else
    echo "== taken apart"
    apart
    left=$("$W" status --host "$A,$B,$C" --json --seconds 0 2> /dev/null | field | grep -c .)
    files=0
    for h in "$A" "$B" "$C"; do files=$((files + $(on "$h" "wgtraf list" 2>&1 | grep -c '^wgl[123] '))); done
    if [ "$left" = 0 ] && [ "$files" = 0 ]; then ok "no link is running and no file of one is left, on any of the three"
    else bad "something was left behind: $left running, $files files"; fi
fi

echo
echo "$PASS passed, $FAIL failed"
[ $FAIL = 0 ]
