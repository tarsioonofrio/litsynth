#!/usr/bin/env bash
# Runs litsynth in a container, with the current project folder mounted at the same path as on this machine.
#   container/litsynth.sh build          builds (or rebuilds, after git pull) the image
#   container/litsynth.sh [arguments]    runs litsynth in the current folder
#   container/litsynth.sh shell          opens a shell inside, with the same folders (to diagnose)
# Podman is preferred when both are installed. LITSYNTH_ENGINE (podman or docker), LITSYNTH_IMAGE and LITSYNTH_VOLUME change the defaults.
set -euo pipefail

repo=$(cd "$(dirname "$(readlink -f "$0" 2>/dev/null || echo "$0")")/.." && pwd)
image=${LITSYNTH_IMAGE:-litsynth}
volume=${LITSYNTH_VOLUME:-litsynth-home}
engine=${LITSYNTH_ENGINE:-}
if [ -z "$engine" ]; then
  if command -v podman >/dev/null 2>&1; then engine=podman
  elif command -v docker >/dev/null 2>&1; then engine=docker
  else echo "litsynth: install Docker or Podman first" >&2; exit 1
  fi
fi

if [ "${1:-}" = build ]; then
  shift
  commit=$(git -C "$repo" describe --tags --always --dirty 2>/dev/null || echo unknown)
  # Docker runs the container with the user created in the image, so it must be you. Podman maps you to the image's user at
  # run time, which also works with the very large user numbers of institutional accounts.
  ids=()
  if [ "$(basename "$engine")" = docker ]; then ids=(--build-arg "UID=$(id -u)" --build-arg "GID=$(id -g)"); fi
  exec "$engine" build -f "$repo/Dockerfile" -t "$image" ${ids[@]+"${ids[@]}"} --build-arg "BUILD=$commit" "$@" "$repo"
fi

here=$(pwd -P)
# the project is the nearest folder upwards that has its configuration; without one, the current folder
project=$here
dir=$here
while [ "$dir" != / ]; do
  if [ -f "$dir/litsynth.toml" ] || [ -f "$dir/lit-review.toml" ]; then project=$dir; break; fi
  dir=$(dirname "$dir")
done
if [ "$project" = / ] || [ "$project" = "$(cd "$HOME" && pwd -P)" ]; then
  echo "litsynth: go into a folder for your review first; your whole home folder is not mounted" >&2; exit 1
fi
if [ "$project" = "$repo" ]; then
  echo "litsynth: this is the folder of the code; create and enter a folder for your review" >&2; exit 1
fi

args=(run --rm -i --shm-size=1g --security-opt label=disable -v "$volume:/home/litsynth" -v "$project:$project" -w "$here")
if [ -t 0 ] && [ -t 1 ]; then args+=(-t); fi
case "$(basename "$engine")" in
  podman) args+=(--userns=keep-id:uid=1000,gid=1000) ;;  # Podman 4.3 or later
  docker) args+=(--add-host=host.docker.internal:host-gateway) ;;
esac
if [ "${1:-}" = shell ]; then shift; exec "$engine" "${args[@]}" --entrypoint bash "$image" "$@"; fi
exec "$engine" "${args[@]}" "$image" "$@"
