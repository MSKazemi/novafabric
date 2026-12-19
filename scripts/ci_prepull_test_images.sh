#!/usr/bin/env bash
# Pull the images the live-Docker tests run, once, before pytest, with bounded retries.
#
#   scripts/ci_prepull_test_images.sh [manifest]     # default: tests/docker-images.txt
#
# On 2026-12-18 four pull requests each lost a unit shard to a Docker fault on the runner
# (`docker run` exiting 125, `docker info` timing out) that the log did not explain. Six
# shards pulled the same images at once, on first use. This pulls them up front and prints
# docker's own stderr when a pull fails.
#
# It never fails the job: a pull that still fails is a warning, and the tests pull again
# lazily (tests/_docker_image.py) and skip on a registry rate limit. Bounds, all tunable:
#   NOVA_PREPULL_ATTEMPTS  tries per image (default 3)
#   NOVA_PREPULL_TIMEOUT   seconds per try (default 120)
#   NOVA_PREPULL_PAUSE     seconds before try N+1 is N times this (default 5)
#   NOVA_PREPULL_PARALLEL  images pulled at once (default 4)
# A rate-limited pull is not retried: every try counts against the limit.
set -uo pipefail

manifest="${1:-$(dirname "$0")/../tests/docker-images.txt}"
attempts="${NOVA_PREPULL_ATTEMPTS:-3}"
limit="${NOVA_PREPULL_TIMEOUT:-120}"
pause="${NOVA_PREPULL_PAUSE:-5}"
parallel="${NOVA_PREPULL_PARALLEL:-4}"

for n in "$attempts" "$limit" "$pause" "$parallel"; do
  case "$n" in *[!0-9]* | '') echo "ci_prepull_test_images: '$n' is not a number" >&2; exit 2 ;; esac
done
[ "$attempts" -ge 1 ] && [ "$parallel" -ge 1 ] || { echo "ci_prepull_test_images: attempts and parallel must be >= 1" >&2; exit 2; }
[ -r "$manifest" ] || { echo "ci_prepull_test_images: cannot read $manifest" >&2; exit 2; }

logdir="$(mktemp -d)"
trap 'rm -rf "$logdir"' EXIT

pull_one() {  # pull_one <image> <log>; always returns 0
  local image="$1" log="$2" attempt=1 out rc
  if docker image inspect "$image" > /dev/null 2>&1; then
    echo "present   $image" > "$log"
    return 0
  fi
  while :; do
    out="$(timeout "$limit" docker pull --quiet "$image" 2>&1)"
    rc=$?
    if [ "$rc" -eq 0 ]; then
      echo "pulled    $image (attempt $attempt)" > "$log"
      return 0
    fi
    if [ "$rc" -eq 124 ]; then out="timed out after ${limit}s${out:+: $out}"; fi
    case "$(printf '%s' "$out" | tr '[:upper:]' '[:lower:]')" in
      *toomanyrequests* | *"rate limit"*)
        printf '::warning::docker pull %s: registry rate limit, not retried\n%s\n' "$image" "$out" > "$log"
        return 0 ;;
    esac
    if [ "$attempt" -ge "$attempts" ]; then
      printf '::warning::docker pull %s failed after %s attempts (exit %s); the tests pull it again\n%s\n' \
        "$image" "$attempt" "$rc" "$out" > "$log"
      return 0
    fi
    sleep $((pause * attempt))
    attempt=$((attempt + 1))
  done
}

if ! docker info > /dev/null 2>&1; then
  echo "::warning::ci_prepull_test_images: no Docker daemon answered; nothing pre-pulled"
  exit 0
fi

images=()
while IFS= read -r line; do
  line="${line%%#*}"
  line="${line//[[:space:]]/}"
  [ -n "$line" ] && images+=("$line")
done < "$manifest"

i=0
for image in "${images[@]}"; do
  while [ "$(jobs -rp | wc -l)" -ge "$parallel" ]; do wait -n; done
  pull_one "$image" "$logdir/$i.log" &
  i=$((i + 1))
done
wait
cat "$logdir"/*.log 2> /dev/null
echo "ci_prepull_test_images: ${#images[@]} image(s) in $manifest"
exit 0
