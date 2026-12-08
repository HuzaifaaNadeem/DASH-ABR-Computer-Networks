#!/usr/bin/env bash
set -Eeuo pipefail

# Linux network-namespace topology and traffic-control harness for the DASH project.
#
# Topology:
#   client(10.0.1.10/24) -- R1(10.0.1.1,10.0.2.1/30)
#       -- R2(10.0.2.2/30,10.0.3.1) -- server(10.0.3.10/24)
#
# Commands:
#   sudo ./setup_topology.sh create
#   sudo ./setup_topology.sh show
#   sudo ./setup_topology.sh profile-a [run_id]
#   sudo ./setup_topology.sh profile-b [run_id]
#   sudo ./setup_topology.sh profile-c [run_id] [duration_seconds]
#   sudo ./setup_topology.sh clear-shaping
#   sudo ./setup_topology.sh stage [project_dir] [dash_output_dir]
#   sudo ./setup_topology.sh shell-client
#   sudo ./setup_topology.sh shell-server
#   sudo ./setup_topology.sh destroy
#
# Environment overrides:
#   NETEM_DELAY=0ms      fixed one-way delay applied on each transit egress
#   NETEM_LOSS=0%        fixed loss applied on each transit egress
#   TRACE_FILE=./logs/network_profile.csv

CLIENT_NS=dashclient
R1_NS=dashr1
R2_NS=dashr2
SERVER_NS=dashserver

CLIENT_IF=c0
R1_LAN_IF=r1lan
R1_WAN_IF=r1wan
R2_WAN_IF=r2wan
R2_LAN_IF=r2lan
SERVER_IF=s0

NETEM_DELAY="${NETEM_DELAY:-0ms}"
NETEM_LOSS="${NETEM_LOSS:-0%}"
TRACE_FILE="${TRACE_FILE:-$(pwd)/logs/network_profile.csv}"

require_root() {
    if [[ "$EUID" -ne 0 ]]; then
        echo "Error: this script must be run with sudo/root." >&2
        exit 1
    fi
}

require_tools() {
    for tool in ip tc sysctl python3; do
        if ! command -v "$tool" >/dev/null 2>&1; then
            echo "Error: required command '$tool' was not found." >&2
            exit 127
        fi
    done
}

ns_exists() {
    ip netns list | awk '{print $1}' | grep -qx "$1"
}

cleanup_existing() {
    for ns in "$CLIENT_NS" "$R1_NS" "$R2_NS" "$SERVER_NS"; do
        if ns_exists "$ns"; then
            ip netns del "$ns"
        fi
    done
}

create_topology() {
    cleanup_existing

    ip netns add "$CLIENT_NS"
    ip netns add "$R1_NS"
    ip netns add "$R2_NS"
    ip netns add "$SERVER_NS"

    # Three point-to-point veth pairs, one for each subnet/link.
    ip link add c-veth type veth peer name r1-lan-veth
    ip link add r1-wan-veth type veth peer name r2-wan-veth
    ip link add r2-lan-veth type veth peer name s-veth

    ip link set c-veth netns "$CLIENT_NS"
    ip link set r1-lan-veth netns "$R1_NS"
    ip link set r1-wan-veth netns "$R1_NS"
    ip link set r2-wan-veth netns "$R2_NS"
    ip link set r2-lan-veth netns "$R2_NS"
    ip link set s-veth netns "$SERVER_NS"

    ip -n "$CLIENT_NS" link set c-veth name "$CLIENT_IF"
    ip -n "$R1_NS" link set r1-lan-veth name "$R1_LAN_IF"
    ip -n "$R1_NS" link set r1-wan-veth name "$R1_WAN_IF"
    ip -n "$R2_NS" link set r2-wan-veth name "$R2_WAN_IF"
    ip -n "$R2_NS" link set r2-lan-veth name "$R2_LAN_IF"
    ip -n "$SERVER_NS" link set s-veth name "$SERVER_IF"

    for ns in "$CLIENT_NS" "$R1_NS" "$R2_NS" "$SERVER_NS"; do
        ip -n "$ns" link set lo up
    done

    ip -n "$CLIENT_NS" addr add 10.0.1.10/24 dev "$CLIENT_IF"
    ip -n "$R1_NS" addr add 10.0.1.1/24 dev "$R1_LAN_IF"
    ip -n "$R1_NS" addr add 10.0.2.1/30 dev "$R1_WAN_IF"
    ip -n "$R2_NS" addr add 10.0.2.2/30 dev "$R2_WAN_IF"
    ip -n "$R2_NS" addr add 10.0.3.1/24 dev "$R2_LAN_IF"
    ip -n "$SERVER_NS" addr add 10.0.3.10/24 dev "$SERVER_IF"

    ip -n "$CLIENT_NS" link set "$CLIENT_IF" up
    ip -n "$R1_NS" link set "$R1_LAN_IF" up
    ip -n "$R1_NS" link set "$R1_WAN_IF" up
    ip -n "$R2_NS" link set "$R2_WAN_IF" up
    ip -n "$R2_NS" link set "$R2_LAN_IF" up
    ip -n "$SERVER_NS" link set "$SERVER_IF" up

    ip -n "$CLIENT_NS" route add default via 10.0.1.1 dev "$CLIENT_IF"
    ip -n "$SERVER_NS" route add default via 10.0.3.1 dev "$SERVER_IF"

    ip -n "$R1_NS" route add 10.0.3.0/24 via 10.0.2.2
    ip -n "$R2_NS" route add 10.0.1.0/24 via 10.0.2.1

    # R1 and R2 are routed namespaces; forwarding is explicitly enabled.
    ip netns exec "$R1_NS" sysctl -qw net.ipv4.ip_forward=1
    ip netns exec "$R2_NS" sysctl -qw net.ipv4.ip_forward=1
    ip netns exec "$R1_NS" sysctl -qw net.ipv4.conf.all.rp_filter=0
    ip netns exec "$R2_NS" sysctl -qw net.ipv4.conf.all.rp_filter=0

    echo "Topology created. Connectivity check:"
    ip netns exec "$CLIENT_NS" ping -c 2 -W 1 10.0.3.10 || {
        echo "Error: client could not reach the video server." >&2
        exit 1
    }
}

rate_to_kbps() {
    local rate="$1"
    python3 - "$rate" <<'PY'
import re, sys
s=sys.argv[1].strip().lower()
m=re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)(kbit|mbit)", s)
if not m:
    raise SystemExit(2)
value=float(m.group(1))
print(int(round(value * (1000 if m.group(2)=="mbit" else 1))))
PY
}

log_transition() {
    local run_id="$1" profile="$2" rate="$3"
    [[ -z "$run_id" ]] && return 0
    mkdir -p "$(dirname "$TRACE_FILE")"
    if [[ ! -s "$TRACE_FILE" ]]; then
        echo "timestamp_utc,epoch_s,run_id,profile,capacity_kbps" > "$TRACE_FILE"
    fi
    local ts epoch kbps
    ts="$(date -u +'%Y-%m-%dT%H:%M:%S.%3NZ')"
    epoch="$(date +%s.%N)"
    kbps="$(rate_to_kbps "$rate")"
    printf '%s,%s,%s,%s,%s\n' "$ts" "$epoch" "$run_id" "$profile" "$kbps" >> "$TRACE_FILE"
}

ensure_topology() {
    for ns in "$CLIENT_NS" "$R1_NS" "$R2_NS" "$SERVER_NS"; do
        if ! ns_exists "$ns"; then
            echo "Error: namespace '$ns' is missing. Run '$0 create' first." >&2
            exit 1
        fi
    done
}

configure_transit_dev() {
    local ns="$1" dev="$2" rate="$3"

    # HTB enforces the bandwidth ceiling; netem is attached underneath so optional
    # delay/loss can be introduced without changing the bandwidth profile logic.
    ip netns exec "$ns" tc qdisc replace dev "$dev" root handle 1: htb default 10
    ip netns exec "$ns" tc class replace dev "$dev" parent 1: classid 1:10 \
        htb rate "$rate" ceil "$rate" burst 64k cburst 64k
    ip netns exec "$ns" tc qdisc replace dev "$dev" parent 1:10 handle 10: \
        netem delay "$NETEM_DELAY" loss "$NETEM_LOSS" limit 10000
}

apply_rate() {
    local rate="$1" profile="${2:-}" run_id="${3:-}"
    ensure_topology

    # Shape both transit egress directions. Video data is principally constrained on
    # R2->R1, while applying the same cap to R1->R2 keeps the link symmetric.
    configure_transit_dev "$R1_NS" "$R1_WAN_IF" "$rate"
    configure_transit_dev "$R2_NS" "$R2_WAN_IF" "$rate"
    log_transition "$run_id" "$profile" "$rate"
    echo "[$(date -u +'%H:%M:%S UTC')] transit bandwidth = $rate"
}

clear_shaping() {
    ensure_topology
    ip netns exec "$R1_NS" tc qdisc del dev "$R1_WAN_IF" root 2>/dev/null || true
    ip netns exec "$R2_NS" tc qdisc del dev "$R2_WAN_IF" root 2>/dev/null || true
    echo "Traffic shaping removed."
}

profile_a() {
    local run_id="${1:-}"
    apply_rate 5mbit A "$run_id"
    echo "Profile A active: stable 5 Mbps."
}

profile_b() {
    local run_id="${1:-}"
    echo "Profile B: 10 Mbps for 30s -> 1 Mbps for 30s -> 6 Mbps thereafter."
    apply_rate 10mbit B "$run_id"
    sleep 30
    apply_rate 1mbit B "$run_id"
    sleep 30
    apply_rate 6mbit B "$run_id"
    echo "Profile B final state (6 Mbps) remains active."
}

profile_c() {
    local run_id="${1:-}"
    local duration="${2:-0}"
    local start now elapsed rate
    start="$(date +%s)"
    echo "Profile C: alternate 800 kbps and 4 Mbps every 10 seconds. Ctrl-C to stop."

    while true; do
        for rate in 800kbit 4mbit; do
            apply_rate "$rate" C "$run_id"
            sleep 10
            if [[ "$duration" -gt 0 ]]; then
                now="$(date +%s)"
                elapsed=$((now - start))
                if [[ "$elapsed" -ge "$duration" ]]; then
                    echo "Profile C duration reached (${duration}s)."
                    return 0
                fi
            fi
        done
    done
}

stage_web_content() {
    local project_dir="${1:-$(pwd)}"
    local dash_dir="${2:-$project_dir/dash_output}"
    local web_root=/srv/www
    local dash_root=/srv/dash
    local tls_root=/srv/tls

    if [[ ! -f "$project_dir/index.html" || ! -f "$project_dir/app.js" ]]; then
        echo "Error: index.html/app.js not found in $project_dir" >&2
        exit 2
    fi
    if [[ ! -f "$dash_dir/stream.mpd" ]]; then
        echo "Error: DASH manifest not found at $dash_dir/stream.mpd" >&2
        exit 2
    fi

    mkdir -p "$web_root/vendor" "$dash_root" "$tls_root"
    cp -f "$project_dir/index.html" "$project_dir/app.js" "$web_root/"
    rm -rf "$dash_root"/*
    cp -a "$dash_dir"/. "$dash_root"/

    local dashjs="$web_root/vendor/dash.all.min.js"
    if [[ ! -s "$dashjs" ]]; then
        if ! command -v curl >/dev/null 2>&1; then
            echo "Error: curl is required to download pinned dash.js 5.2.1." >&2
            exit 127
        fi
        echo "Downloading dash.js 5.2.1 for offline namespace playback..."
        curl -fL --retry 3 --connect-timeout 10 \
            'https://cdn.dashjs.org/v5.2.1/modern/umd/dash.all.min.js' \
            -o "$dashjs"
    fi

    if [[ ! -s "$tls_root/server.crt" || ! -s "$tls_root/server.key" ]]; then
        if ! command -v openssl >/dev/null 2>&1; then
            echo "Error: openssl is required to generate the HTTP/2 lab certificate." >&2
            exit 127
        fi
        echo "Generating self-signed TLS certificate for 10.0.3.10..."
        openssl req -x509 -newkey rsa:2048 -sha256 -nodes -days 365 \
            -keyout "$tls_root/server.key" -out "$tls_root/server.crt" \
            -subj "/CN=10.0.3.10" \
            -addext "subjectAltName=IP:10.0.3.10,DNS:dash.local" >/dev/null 2>&1
        chmod 600 "$tls_root/server.key"
        chmod 644 "$tls_root/server.crt"
    fi

    chmod -R a+rX "$web_root" "$dash_root"
    echo "Web content staged in $web_root and DASH media staged in $dash_root."
    echo "TLS certificate staged in $tls_root for HTTPS/HTTP2 on port 8443."
}

show_topology() {
    ensure_topology
    for ns in "$CLIENT_NS" "$R1_NS" "$R2_NS" "$SERVER_NS"; do
        echo "===== $ns ====="
        ip -n "$ns" -br addr
        ip -n "$ns" route
        echo
    done
    echo "===== R1 shaping ====="
    ip netns exec "$R1_NS" tc -s qdisc show dev "$R1_WAN_IF" || true
    ip netns exec "$R1_NS" tc -s class show dev "$R1_WAN_IF" || true
    echo "===== R2 shaping ====="
    ip netns exec "$R2_NS" tc -s qdisc show dev "$R2_WAN_IF" || true
    ip netns exec "$R2_NS" tc -s class show dev "$R2_WAN_IF" || true
}

destroy_topology() {
    cleanup_existing
    echo "All DASH experiment namespaces were removed."
}

usage() {
    sed -n '1,24p' "$0"
}

require_root
require_tools

COMMAND="${1:-}"
case "$COMMAND" in
    create) create_topology ;;
    show) show_topology ;;
    profile-a) profile_a "${2:-}" ;;
    profile-b) profile_b "${2:-}" ;;
    profile-c) profile_c "${2:-}" "${3:-0}" ;;
    clear-shaping) clear_shaping ;;
    stage) stage_web_content "${2:-$(pwd)}" "${3:-${2:-$(pwd)}/dash_output}" ;;
    shell-client) ensure_topology; exec ip netns exec "$CLIENT_NS" bash ;;
    shell-server) ensure_topology; exec ip netns exec "$SERVER_NS" bash ;;
    destroy) destroy_topology ;;
    *) usage; exit 2 ;;
esac
