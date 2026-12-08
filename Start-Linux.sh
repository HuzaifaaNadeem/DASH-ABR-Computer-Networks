#!/usr/bin/env bash
set -Eeuo pipefail
source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
project_dir="$HOME/dash-abr-final"
mkdir -p "$project_dir"
if [[ "$source_dir" != "$project_dir" ]]; then
    # Copy source and media without replacing measurements or an encoded package.
    cp "$source_dir"/*.py "$source_dir"/*.sh "$source_dir"/*.js \
       "$source_dir"/*.html "$source_dir"/*.conf "$source_dir"/*.txt "$project_dir/"
    mkdir -p "$project_dir/media" "$project_dir/docs"
    cp -u "$source_dir/media/source.mp4" "$project_dir/media/source.mp4"
    cp -r "$source_dir/docs/." "$project_dir/docs/"
fi
cd "$project_dir"
printf '\nDASH ABR Project 25\n'
mode="${1:-1}"
case "$mode" in 1|2|3) ;; *) echo 'Choose 1, 2, or 3.'; exit 2;; esac
if [[ ! -f .setup-complete ]]; then
    sudo apt-get update
    sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y \
        ffmpeg nginx python3-venv curl iproute2 iputils-ping traceroute tcpdump tshark \
        socat openssl iperf3
    python3 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt
    sudo .venv/bin/python -m playwright install-deps chromium
    sudo .venv/bin/python -m playwright install chrome
    mkdir -p site/vendor
    curl -fL --retry 3 --remove-on-error \
        https://cdn.dashjs.org/v5.2.1/modern/umd/dash.all.min.js \
        -o site/vendor/dash.all.min.js
    touch .setup-complete
fi
cp index.html app.js site/
if [[ ! -f dash_output/.complete ]]; then
    duration="$(ffprobe -v error -show_entries format=duration -of csv=p=0 media/source.mp4)"
    echo "Source duration: $duration seconds. The brief specifies 180-300 seconds."
    .venv/bin/python -c 'import sys; d=float(sys.argv[1]); assert 180 <= d <= 300, "Source must be 3-5 minutes. Replace media/source.mp4 with a suitable video."' "$duration"
    bash encode_dash.sh media/source.mp4 dash_output 2
    touch dash_output/.complete
fi
echo 'Open http://localhost:8080/ after the launcher prints Player. Keep this terminal open.'
options=()
[[ "$mode" == 2 ]] && options+=(--batch)
[[ "$mode" == 3 ]] && options+=(--batch --https)
if [[ "$mode" == 1 && -n "${DISPLAY:-}" ]] && ! grep -qi microsoft /proc/version && command -v xdg-open >/dev/null; then
    (
        for attempt in {1..900}; do
            if curl -fsS http://127.0.0.1:8080/telemetry/health >/dev/null 2>&1; then
                xdg-open http://localhost:8080/ >/dev/null 2>&1
                exit
            fi
            sleep 2
        done
    ) &
    browser_wait_pid=$!
    trap 'kill "$browser_wait_pid" 2>/dev/null || true' EXIT
fi
sudo .venv/bin/python lab.py "${options[@]}"
echo "Saved results are in $project_dir/results"
read -r -p 'Press Enter to close.' _
