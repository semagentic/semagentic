#!/usr/bin/env bash

(
    set -euo pipefail

    output_dir=""
    platform=""
    explicit_all_platforms=false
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
            --all-platforms)
                explicit_all_platforms=true
                shift
                ;;
            linux/amd64|linux/arm64)
                platform="$1"
                shift
                ;;
            *)
                printf 'Usage: bash sh/build/build.sh [linux/amd64|linux/arm64|--all-platforms] [--out-dir FOLDER]\n' >&2
                exit 2
                ;;
        esac
    done

    if [[ -n "$platform" && "$explicit_all_platforms" == true ]]; then
        printf 'Use --all-platforms or choose one test platform.\n' >&2
        exit 2
    fi
    if [[ -n "$platform" ]]; then
        platforms=("$platform")
    else
        platforms=(linux/amd64 linux/arm64)
    fi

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
    bundle_root="$build_dir/semagentic-test-$build_id"
    if [[ -n "$output_dir" ]]; then
        bundle_root="$output_dir/.semagentic-build"
    fi
    mkdir "$bundle_root" "$source_dir"
    if [[ -n "$output_dir" ]]; then
        trap 'rm -rf -- "$bundle_root"' EXIT
    fi
    git -C "$repo" archive "$commit" | tar -x -C "$source_dir"

    runtime_image="semagentic/runtime:wheel-test-$build_id"
    proxy_image="semagentic/proxy:wheel-test-$build_id"
    printf '{"runtime":"%s","proxy":"%s"}\n' "$runtime_image" "$proxy_image" \
        > "$source_dir/semagentic/images.json"
    uv build --python 3.12 --wheel --out-dir "$build_dir/wheel" "$source_dir"

    bundle_dirs=()
    for platform in "${platforms[@]}"; do
        bundle_dir="$bundle_root"
        if [[ "${#platforms[@]}" -gt 1 ]]; then
            bundle_dir="$bundle_root/${platform/\//-}"
        fi
        wheel_dir="$bundle_dir"
        if [[ -z "$output_dir" ]]; then
            wheel_dir="$bundle_dir/dist"
        fi
        mkdir -p "$wheel_dir"
        cp "$build_dir/wheel/"*.whl "$wheel_dir/"

        printf 'Building commit %s for %s\n' "$commit" "$platform"
        # Each archive uses the tags in the wheel. Save each platform's images
        # before loading the next platform under the same tags.
        docker buildx build --platform "$platform" --load --tag "$runtime_image" "$source_dir"
        docker buildx build --platform "$platform" --load --tag "$proxy_image" \
            --file "$source_dir/Dockerfile.proxy" "$source_dir"
        docker image save --output "$bundle_dir/images.tar" "$runtime_image" "$proxy_image"
        printf '%s\n' "$runtime_image" "$proxy_image" > "$bundle_dir/image-tags.txt"
        printf '%s\n' "$platform" > "$bundle_dir/platform.txt"
        printf '%s\n' "$commit" > "$bundle_dir/commit.txt"
        cp "$script_dir/install_start.sh" "$bundle_dir/install_start.sh"
        bundle_dirs+=("$bundle_dir")
    done

    if [[ -n "$output_dir" ]]; then
        mv "$bundle_root/"* "$output_dir/"
    fi
    for bundle_dir in "${bundle_dirs[@]}"; do
        printf 'Test bundle: %s\n' "${output_dir:-$bundle_root}${bundle_dir#"$bundle_root"}"
    done
)
