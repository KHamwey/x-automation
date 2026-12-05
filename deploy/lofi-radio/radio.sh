#!/usr/bin/env bash
# Shuffle the audio in the media folder over a looping scene and send it to
# YouTube live. Run this on a home PC. GitHub Actions cannot hold a stream.
# The stream key stays in the environment. This script does not print it.
set -euo pipefail

MEDIA="${LOFI_RADIO_DIR:-/media}"
KEY="${YOUTUBE_STREAM_KEY:-}"
if [[ -z "$KEY" ]]; then
  echo "YOUTUBE_STREAM_KEY is missing. Put it in .env on this PC. Do not commit it." >&2
  exit 1
fi
if [[ ! -d "$MEDIA" ]]; then
  echo "Media folder $MEDIA does not exist." >&2
  exit 1
fi

if [[ -f "$MEDIA/scene.mp4" ]]; then
  scene=(-stream_loop -1 -i "$MEDIA/scene.mp4")
elif [[ -f "$MEDIA/scene.png" || -f "$MEDIA/scene.jpg" ]]; then
  still="$MEDIA/scene.png"
  [[ -f "$MEDIA/scene.jpg" && ! -f "$MEDIA/scene.png" ]] && still="$MEDIA/scene.jpg"
  scene=(-loop 1 -framerate 30 -i "$still")
else
  scene=(-f lavfi -i "color=c=0x241c18:s=1280x720:r=30")
fi

run_once() {
  mapfile -d '' songs < <(find "$MEDIA" -type f \( -iname '*.mp3' -o -iname '*.wav' -o -iname '*.m4a' -o -iname '*.flac' -o -iname '*.ogg' \) -print0 | shuf -z)
  if [[ ${#songs[@]} -eq 0 ]]; then
    echo "No audio files in $MEDIA." >&2
    return 1
  fi
  list="$(mktemp)"
  total="0"
  for song in "${songs[@]}"; do
    escaped=${song//\'/\'\\\'\'}
    printf "file '%s'\n" "$escaped" >> "$list"
    dur="$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$song" 2>/dev/null || echo 0)"
    total="$(awk -v a="$total" -v b="${dur:-0}" 'BEGIN { printf "%.3f", a + b }')"
  done
  awk -v t="$total" 'BEGIN { if (t+0 <= 0) exit 1 }' || {
    echo "Could not read the length of the audio in $MEDIA." >&2
    rm -f "$list"
    return 1
  }
  echo "Streaming ${#songs[@]} tracks (${total}s). The stream key is not logged."
  status=0
  ffmpeg -hide_banner -loglevel warning \
    -re "${scene[@]}" \
    -re -f concat -safe 0 -i "$list" \
    -t "$total" \
    -map 0:v:0 -map 1:a:0 \
    -c:v libx264 -preset veryfast -pix_fmt yuv420p \
    -b:v 2500k -maxrate 2500k -bufsize 5000k \
    -c:a aac -b:a 160k -ar 44100 \
    -g 60 -r 30 \
    -f flv "rtmp://a.rtmp.youtube.com/live2/${KEY}" || status=$?
  rm -f "$list"
  return "$status"
}

while true; do
  if ! run_once; then
    echo "Stream stopped. Restarting in 10 seconds." >&2
    sleep 10
  fi
done
