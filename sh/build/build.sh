#!/usr/bin/env bash

(
    set -euo pipefail

    output_dir=""
    platform=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --out-dir)
                if [[ -z "${2:-}" ]]; then
                    printf 'Give --out-dir a destination folder.\n' >&2
                    exit 2
                fi
                output_dir="$2"
                shift 2
                ;;
            linux/amd64|linux/arm64)
                platform="$1"
                shift
                ;;
            *)
                printf 'Usage: bash sh/build/build.sh [linux/amd64|linux/arm64] [--out-dir FOLDER]\n' >&2
                exit 2
                ;;
        esac
    done

    platform="${platform:-$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}')}"
    case "$platform" in
        linux/amd64|linux/arm64) ;;
        *)
            printf 'Choose linux/amd64 or linux/arm64 as the test platform.\n' >&2
            exit 1
            ;;
    esac

    script_dir="$(dirname "${BASH_SOURCE[0]}")"
    repo="$(git -C "$script_dir" rev-parse --show-toplevel)"
    commit="$(git -C "$repo" rev-parse HEAD)"
    if [[ -n "$output_dir" ]]; then
        mkdir -p -- "$output_dir"
        output_dir="$(cd -- "$output_dir" && pwd -P)"
        if [[ -n "$(ls -A "$output_dir")" ]]; then
            printf 'Choose a new or empty test bundle folder. %s already contains files.\n' "$output_dir" >&2
            exit 1
        fi
    fi

    build_dir="$(mktemp -d "${TMPDIR:-/tmp}/semagentic-wheel-test.XXXXXX")"
    build_id="${build_dir##*.}"
    source_dir="$build_dir/source"
    bundle_dir="$build_dir/semagentic-test-$build_id"
    wheel_dir="$bundle_dir/dist"
    if [[ -n "$output_dir" ]]; then
        bundle_dir="$output_dir/.semagentic-build"
        wheel_dir="$bundle_dir"
        mkdir "$bundle_dir"
        trap 'rm -rf -- "$bundle_dir"' EXIT
    else
        mkdir "$bundle_dir"
    fi
    mkdir "$source_dir"
    git -C "$repo" archive "$commit" | tar -x -C "$source_dir"
    printf 'Building commit %s for %s\n' "$commit" "$platform"

    runtime_image="semagentic/runtime:wheel-test-$build_id"
    proxy_image="semagentic/proxy:wheel-test-$build_id"
    docker buildx build --platform "$platform" --load --tag "$runtime_image" "$source_dir"
    docker buildx build --platform "$platform" --load --tag "$proxy_image" \
        --file "$source_dir/Dockerfile.proxy" "$source_dir"
    printf '{"runtime":"%s","proxy":"%s"}\n' "$runtime_image" "$proxy_image" \
        > "$source_dir/semagentic/images.json"
    uv build --python 3.12 --wheel --out-dir "$wheel_dir" "$source_dir"

    docker image save --output "$bundle_dir/images.tar" "$runtime_image" "$proxy_image"
    printf '%s\n' "$runtime_image" "$proxy_image" > "$bundle_dir/image-tags.txt"
    printf '%s\n' "$platform" > "$bundle_dir/platform.txt"
    printf '%s\n' "$commit" > "$bundle_dir/commit.txt"
    cp "$script_dir/install_start.sh" "$bundle_dir/install_start.sh"
    if [[ -n "$output_dir" ]]; then
        mv "$bundle_dir"/* "$output_dir/"
    fi
    printf 'Test bundle: %s\n' "${output_dir:-$bundle_dir}"
)
