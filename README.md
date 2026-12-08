# DASH-ABR Computer Networks Project

An MPEG-DASH adaptive bitrate lab with a client, two Linux routers, and a video server. It compares Throughput, BOLA, and Dynamic adaptation across three controlled bandwidth profiles. The project records playback telemetry and packet captures, runs a 45-playback experiment matrix, and generates graphs and a technical report.

## Public demo

The public demonstration video is available separately. The code repository intentionally excludes the test video, encoded media segments, packet captures, TLS key logs, and experiment outputs.

## Requirements

- Ubuntu 22.04 or 24.04, either native or in WSL 2 on Windows
- Administrator access inside Ubuntu for isolated network namespaces and traffic shaping
- Internet access for the first setup, which installs dependencies and downloads dash.js
- Your own **licensed 3–5 minute video** at `media/source.mp4` before launching

The source video is required to run the project; it is not distributed in this repository. The first launcher run installs FFmpeg, Nginx, Python dependencies, Chrome, and networking utilities as described in `Start-Linux.sh`.

## Run

1. Place a video you have permission to use at `media/source.mp4`.
2. On Ubuntu, run `bash Start-Linux.sh`; on Windows with Ubuntu WSL 2, run `Start-Windows.cmd`.
3. Open `http://localhost:8080/` when the launcher prints the player URL.
4. Select an ABR strategy and bandwidth profile, then start an experiment.
5. Run `bash Run-All-Linux.sh` or `Run-All-Windows.cmd` for the 45-playback HTTP/1.1 experiment matrix.

See [the original project instructions](README.txt) for the full architecture, outputs, and troubleshooting. Those instructions describe the original ZIP, which included a test video. This public repository does not include that video or the encoded segments.

## Results and provenance

The original project was demonstrated in a separate working copy. That demonstration required compatibility and playback completion fixes in the working copy. This repository contains the original source code; the original ZIP remains untouched. The historical validation note in `docs/VALIDATION.txt` describes the state at packaging time, before the later demonstration.

No license is asserted for the source code. Contact the project owner before reuse beyond viewing and evaluation.
