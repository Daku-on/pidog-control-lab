#!/bin/zsh
# たこぱい専用。1回の実行で傾きを補正した写真を1枚だけ保存する。
set -eu
umask 077
cd "${0:A:h}"
stamp=$(date +%Y%m%d-%H%M%S)
photo="tacopai-level-$stamp.jpg"
tmp=$(mktemp .tacopai-photo.XXXXXXXX)
trap 'unlink "$tmp" 2>/dev/null || true' EXIT
echo "たこぱいのUSBカメラで1枚撮影します。"
[[ "${PIDOG_SSH_HOST:-}" =~ '^[A-Za-z0-9][A-Za-z0-9_.-]*$' ]] || { echo 'PIDOG_SSH_HOST を指定してください。' >&2; exit 1; }
[[ "${PIDOG_VIDEO_DEVICE:-}" =~ '^/dev/(video[0-9]+|v4l/by-id/[A-Za-z0-9][A-Za-z0-9_.:-]*)$' ]] || { echo 'PIDOG_VIDEO_DEVICE を指定してください。' >&2; exit 1; }
/usr/bin/ssh -T -o StrictHostKeyChecking=yes \
  -o BatchMode=yes -o ConnectTimeout=6 -o ServerAliveInterval=5 \
  -o ServerAliveCountMax=2 "$PIDOG_SSH_HOST" "bash -s -- '$PIDOG_VIDEO_DEVICE'" >"$tmp" <<'REMOTE'
set -euo pipefail
camera="$1"
test -c "$camera" || { echo "外付けカメラが見つかりません。" >&2; exit 1; }
# 起動直後の露出が落ち着くまで待つ。Macに送るのは1フレームだけ。
timeout 14s ffmpeg -nostdin -v error -f v4l2 -input_format mjpeg \
  -video_size 1920x1080 -framerate 30 -i "$camera" -ss 1.8 \
  -frames:v 1 -c:v copy -f mjpeg pipe:1
REMOTE
test -s "$tmp"
if [[ "${1:-}" == "--compare" ]]; then
    cp -n "$tmp" "tacopai-original-$stamp.jpg"
fi
# Macで撮影ごとに部屋の縦線・横線を測る。推定できないときは無補正で保存。
/usr/bin/swift "$PWD/TacopaiLevel.swift" "$tmp" "$photo"
info=$(/usr/bin/sips -g pixelWidth -g pixelHeight "$photo")
[[ "$info" == *"pixelWidth: 1920"* && "$info" == *"pixelHeight: 1080"* ]] || exit 1
echo "保存しました  $PWD/$photo"
