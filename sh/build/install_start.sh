#!/usr/bin/env bash

(
    set -euo pipefail

    bundle_dir="${1:-$(dirname "${BASH_SOURCE[0]}")}"
    if [[ ! -f "$bundle_dir/images.tar" || ! -s "$bundle_dir/platform.txt" ||
          ! -s "$bundle_dir/image-tags.txt" ]]; then
        printf 'Expected a complete test bundle in %s. Copy the folder printed by build.sh.\n' "$bundle_dir" >&2
        exit 1
    fi

    wheels=("$bundle_dir"/semagentic-*-py3-none-any.whl)
    if [[ ! -f "${wheels[0]:-}" ]]; then
        wheels=("$bundle_dir"/dist/semagentic-*-py3-none-any.whl)
    fi
    if [[ "${#wheels[@]}" -ne 1 || ! -f "${wheels[0]:-}" ]]; then
        printf 'Expected exactly one Semagentic test wheel in the bundle at %s.\n' "$bundle_dir" >&2
        exit 1
    fi

    bundle_platform="$(cat "$bundle_dir/platform.txt")"
    docker_platform="$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}')"
    if [[ "$bundle_platform" != "$docker_platform" ]]; then
        printf 'This bundle is for %s. Build a bundle for %s with build.sh %s.\n' \
            "$bundle_platform" "$docker_platform" "$docker_platform" >&2
        exit 1
    fi

    {
        IFS= read -r runtime_image
        IFS= read -r proxy_image
    } < "$bundle_dir/image-tags.txt"
    docker image load --input "$bundle_dir/images.tar"
    docker image inspect "$runtime_image" "$proxy_image" >/dev/null

    UV_TOOL_DIR="$bundle_dir/tools" UV_TOOL_BIN_DIR="$bundle_dir/bin" \
        uv tool install --python 3.12 "${wheels[0]}"
    "$bundle_dir/bin/semagentic" --help
    if [[ ! -e "$bundle_dir/project" ]]; then
        "$bundle_dir/bin/semagentic" init "$bundle_dir/project"
    fi
    "$bundle_dir/bin/semagentic" serve "$bundle_dir/project"
)
