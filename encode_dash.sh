#!/usr/bin/env bash
set -Eeuo pipefail

# Encode a single source video into a five-representation MPEG-DASH VOD ladder.
# Usage:
#   ./encode_dash.sh input.mp4 [output_dir] [segment_duration]
# Example:
#   ./encode_dash.sh source.mp4 dash_output 2

INPUT="${1:-}"
OUTPUT_DIR="${2:-dash_output}"
SEGMENT_DURATION="${3:-2}"

if [[ -z "$INPUT" ]]; then
    echo "Usage: $0 <input-video> [output-dir] [segment-duration: 2|4]" >&2
    exit 2
fi

if [[ ! -f "$INPUT" ]]; then
    echo "Error: input file not found: $INPUT" >&2
    exit 2
fi

if [[ "$SEGMENT_DURATION" != "2" && "$SEGMENT_DURATION" != "4" ]]; then
    echo "Error: segment duration must be 2 or 4 seconds." >&2
    exit 2
fi

for tool in ffmpeg ffprobe awk; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "Error: required command '$tool' was not found in PATH." >&2
        exit 127
    fi
done

mkdir -p "$OUTPUT_DIR"
rm -f "$OUTPUT_DIR"/*.mpd "$OUTPUT_DIR"/*.m4s "$OUTPUT_DIR"/*.mp4

FPS_RATIONAL="$({ ffprobe -v error -select_streams v:0 \
    -show_entries stream=avg_frame_rate -of default=noprint_wrappers=1:nokey=1 "$INPUT"; } | head -n1)"

if [[ -z "$FPS_RATIONAL" || "$FPS_RATIONAL" == "0/0" ]]; then
    FPS_RATIONAL="$({ ffprobe -v error -select_streams v:0 \
        -show_entries stream=r_frame_rate -of default=noprint_wrappers=1:nokey=1 "$INPUT"; } | head -n1)"
fi

GOP_SIZE="$(awk -v rate="$FPS_RATIONAL" -v seg="$SEGMENT_DURATION" 'BEGIN {
    split(rate, r, "/");
    fps = (r[2] == 0 || r[2] == "") ? r[1] : r[1] / r[2];
    gop = int((fps * seg) + 0.5);
    if (gop < 1) gop = 1;
    print gop;
}')"

HAS_AUDIO=0
if ffprobe -v error -select_streams a:0 -show_entries stream=index \
    -of csv=p=0 "$INPUT" | grep -q '[0-9]'; then
    HAS_AUDIO=1
fi

echo "Input:             $INPUT"
echo "Output directory:  $OUTPUT_DIR"
echo "Segment duration:  ${SEGMENT_DURATION}s"
echo "Video frame rate:  $FPS_RATIONAL"
echo "Closed GOP size:   $GOP_SIZE frames"
echo "Audio present:     $HAS_AUDIO"

# The five target representations are deliberately fixed for repeatable ABR experiments:
#   300 kbps, 750 kbps, 1500 kbps, 2500 kbps, 4000 kbps.
# Resolutions are conventional companions to those rates. All representations use the
# same frame rate and key-frame cadence so segment boundaries stay aligned.
FILTER_COMPLEX='[0:v:0]split=5[v0in][v1in][v2in][v3in][v4in];
[v0in]scale=320:180:force_original_aspect_ratio=decrease,pad=320:180:(ow-iw)/2:(oh-ih)/2,setsar=1[v0];
[v1in]scale=640:360:force_original_aspect_ratio=decrease,pad=640:360:(ow-iw)/2:(oh-ih)/2,setsar=1[v1];
[v2in]scale=960:540:force_original_aspect_ratio=decrease,pad=960:540:(ow-iw)/2:(oh-ih)/2,setsar=1[v2];
[v3in]scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1[v3];
[v4in]scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1[v4]'

FFMPEG_CMD=(
    ffmpeg -hide_banner -y -i "$INPUT"
    -filter_complex_threads 1 -filter_complex "$FILTER_COMPLEX"
    -map '[v0]' -map '[v1]' -map '[v2]' -map '[v3]' -map '[v4]'
)

if [[ "$HAS_AUDIO" -eq 1 ]]; then
    FFMPEG_CMD+=( -map 0:a:0 )
fi

FFMPEG_CMD+=(
    -threads:v 2 -c:v libx264 -preset medium -pix_fmt yuv420p -profile:v high
    -flags +cgop
    -g "$GOP_SIZE" -keyint_min "$GOP_SIZE" -sc_threshold 0
    -force_key_frames "expr:gte(t,n_forced*${SEGMENT_DURATION})"
    -x264-params "open-gop=0:scenecut=0:keyint=${GOP_SIZE}:min-keyint=${GOP_SIZE}"

    -b:v:0 300k  -maxrate:v:0 300k  -bufsize:v:0 600k
    -b:v:1 750k  -maxrate:v:1 750k  -bufsize:v:1 1500k
    -b:v:2 1500k -maxrate:v:2 1500k -bufsize:v:2 3000k
    -b:v:3 2500k -maxrate:v:3 2500k -bufsize:v:3 5000k
    -b:v:4 4000k -maxrate:v:4 4000k -bufsize:v:4 8000k
)

if [[ "$HAS_AUDIO" -eq 1 ]]; then
    FFMPEG_CMD+=( -c:a aac -b:a 128k -ac 2 -ar 48000 )
    ADAPTATION_SETS='id=0,streams=v id=1,streams=a'
else
    ADAPTATION_SETS='id=0,streams=v'
fi

FFMPEG_CMD+=(
    -f dash
    -dash_segment_type mp4
    -seg_duration "$SEGMENT_DURATION"
    -frag_duration "$SEGMENT_DURATION"
    -use_template 1
    -use_timeline 1
    -window_size 0
    -extra_window_size 0
    -adaptation_sets "$ADAPTATION_SETS"
    -init_seg_name 'init-$RepresentationID$.$ext$'
    -media_seg_name 'chunk-$RepresentationID$-$Number%05d$.$ext$'
    "$OUTPUT_DIR/stream.mpd"
)

"${FFMPEG_CMD[@]}"

if [[ ! -s "$OUTPUT_DIR/stream.mpd" ]]; then
    echo "Error: FFmpeg finished but stream.mpd was not created." >&2
    exit 1
fi

REP_COUNT="$(grep -o '<Representation' "$OUTPUT_DIR/stream.mpd" | wc -l | tr -d ' ')"
echo "DASH package created successfully: $OUTPUT_DIR/stream.mpd"
echo "Manifest Representation elements: $REP_COUNT"
echo "Expected: 5 video representations${HAS_AUDIO:+ plus audio if present}."
