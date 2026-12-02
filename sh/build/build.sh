#!/usr/bin/env bash

# Builds the Semagentic wheel and its runtime and proxy images from the current
# commit. It makes either of two things:
#
# - A test bundle, by default. The images are loaded into this machine's Docker
#   and saved to images.tar, beside the wheel and setup.sh, so another machine
#   can install them without a registry.
# - A release, with --release TAG. The images are pushed to GHCR for both
#   platforms, with a third image that holds the Debian source they require,
#   and only the wheel is written, for the release workflow to upload to PyPI.
#
# Both run the same steps on the same exported source. They differ only in
# where the images go and in how images.json names them.

(
    set -euo pipefail

    output_dir=""
    platform=""
    explicit_all_platforms=false
    release_tag=""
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
            --release)
                if [[ -z "${2:-}" ]]; then
                    printf 'Give --release a version tag, such as v0.2.0.\n' >&2
                    exit 2
                fi
                release_tag="$2"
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
                printf '       bash sh/build/build.sh --release TAG --out-dir FOLDER\n' >&2
                exit 2
                ;;
        esac
    done

    if [[ -n "$platform" && "$explicit_all_platforms" == true ]]; then
        printf 'Use --all-platforms or choose one test platform.\n' >&2
        exit 2
    fi
    if [[ -n "$release_tag" && -n "$platform" ]]; then
        printf 'A release builds both platforms. Leave out the platform.\n' >&2
        exit 2
    fi
    if [[ -n "$release_tag" && -z "$output_dir" ]]; then
        printf 'Give --out-dir a folder for the release wheel.\n' >&2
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
            printf 'Choose a new or empty output folder. %s already contains files.\n' "$output_dir" >&2
            exit 1
        fi
    fi

    # Docker's default builder fails with "exec format error" on a platform
    # the host kernel cannot run. A docker-container builder runs BuildKit
    # with its own QEMU emulators, so it builds both platforms on any host.
    builder=semagentic-cross
    if ! docker buildx inspect "$builder" >/dev/null 2>&1; then
        docker buildx create --name "$builder" --driver docker-container --bootstrap
    fi

    build_dir="$(mktemp -d "${TMPDIR:-/tmp}/semagentic-wheel-test.XXXXXX")"
    build_id="${build_dir##*.}"
    source_dir="$build_dir/source"
    mkdir "$source_dir"
    git -C "$repo" archive "$commit" | tar -x -C "$source_dir"

    if [[ -n "$release_tag" ]]; then
        runtime_image="ghcr.io/semagentic/runtime:$release_tag"
        proxy_image="ghcr.io/semagentic/proxy:$release_tag"
    else
        runtime_image="semagentic/runtime:wheel-test-$build_id"
        proxy_image="semagentic/proxy:wheel-test-$build_id"
    fi

    # Builds both images for the given platforms. The remaining arguments say
    # where the images go: --load into this machine's Docker, or --push.
    build_images() {
        local platforms="$1"
        shift
        docker buildx build --builder "$builder" --platform "$platforms" "$@" \
            --metadata-file "$build_dir/runtime.json" --tag "$runtime_image" "$source_dir"
        docker buildx build --builder "$builder" --platform "$platforms" "$@" \
            --metadata-file "$build_dir/proxy.json" --tag "$proxy_image" \
            --file "$source_dir/Dockerfile.proxy" "$source_dir"
    }

    # Python through uv, which the wheel build already needs.
    run_python() {
        uv run --no-project --python 3.12 python "$@"
    }

    if [[ -n "$release_tag" ]]; then
        release_platforms="$(IFS=,; printf '%s' "${platforms[*]}")"
        printf 'Building commit %s for %s\n' "$commit" "${platforms[*]}"
        build_images "$release_platforms" --push
        # The digest buildx records for the pushed image. It names the index
        # that lists both platforms.
        digest_script='import json, sys; print(json.load(open(sys.argv[1]))["containerimage.digest"])'
        runtime_ref="$runtime_image@$(run_python -c "$digest_script" "$build_dir/runtime.json")"
        proxy_ref="$proxy_image@$(run_python -c "$digest_script" "$build_dir/proxy.json")"

        # Some Debian packages in the images are under licenses that require
        # their source to be offered from where the images are published.
        # debian-packages.txt names them. Copy each pushed image's dpkg database
        # out for every platform, without running the image, then push the
        # source of those packages beside the images. The fixed timestamps
        # keep a package's layer the same in every release that ships it.
        mkdir "$build_dir/empty"
        for ref in "$runtime_ref" "$proxy_ref"; do
            image_name="${ref##*/}"
            printf 'ARG IMAGE\nFROM ${IMAGE} AS image\nFROM scratch\nCOPY --from=image /var/lib/dpkg/status /status\n' \
                | docker buildx build --builder "$builder" --platform "$release_platforms" \
                    --build-arg "IMAGE=$ref" --output "type=local,dest=$build_dir/packages/${image_name%%:*}" \
                    --file - "$build_dir/empty"
        done
        run_python "$script_dir/debian_source.py" "$script_dir/debian-packages.txt" \
            "$build_dir/debian-source" "$build_dir/packages/"*/*/status
        docker buildx build --builder "$builder" --platform "$release_platforms" \
            --build-arg SOURCE_DATE_EPOCH=0 --output type=registry,rewrite-timestamp=true \
            --tag "ghcr.io/semagentic/gpl-source:$release_tag" "$build_dir/debian-source"
    else
        bundle_root="$build_dir/semagentic-test-$build_id"
        if [[ -n "$output_dir" ]]; then
            bundle_root="$output_dir/.semagentic-build"
            trap 'rm -rf -- "$bundle_root"' EXIT
        fi
        mkdir "$bundle_root"
        bundle_dirs=()
        for platform in "${platforms[@]}"; do
            bundle_dir="$bundle_root"
            if [[ "${#platforms[@]}" -gt 1 ]]; then
                bundle_dir="$bundle_root/${platform/\//-}"
            fi
            mkdir -p "$bundle_dir"
            printf 'Building commit %s for %s\n' "$commit" "$platform"
            # Each archive uses the same tags. Save each platform's images
            # before loading the next platform under those tags.
            build_images "$platform" --load
            docker image save --output "$bundle_dir/images.tar" "$runtime_image" "$proxy_image"
            printf '%s\n' "$runtime_image" "$proxy_image" > "$bundle_dir/image-tags.txt"
            printf '%s\n' "$platform" > "$bundle_dir/platform.txt"
            printf '%s\n' "$commit" > "$bundle_dir/commit.txt"
            cp "$script_dir/setup.sh" "$bundle_dir/setup.sh"
            bundle_dirs+=("$bundle_dir")
        done
        runtime_ref="$runtime_image"
        proxy_ref="$proxy_image"
    fi

    # The wheel names the images it runs, so it is built after them. A pushed
    # image's digest exists only once the push is done.
    printf '{"runtime":"%s","proxy":"%s"}\n' "$runtime_ref" "$proxy_ref" \
        > "$source_dir/semagentic/images.json"
    uv build --python 3.12 --wheel --out-dir "$build_dir/wheel" "$source_dir"
    for wheel in "$build_dir/wheel/"*.whl; do
        run_python -c '
import sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as wheel:
    wheel.getinfo("semagentic/images.json")
    for name in ("LICENSE", "NOTICE.md"):
        if not any(path.endswith(".dist-info/licenses/" + name) for path in wheel.namelist()):
            raise SystemExit(f"Missing {name} from {sys.argv[1]}")
' "$wheel"
    done

    if [[ -n "$release_tag" ]]; then
        cp "$build_dir/wheel/"*.whl "$output_dir/"
        for wheel in "$output_dir/"*.whl; do
            printf 'Release wheel: %s\n' "$wheel"
        done
    else
        for bundle_dir in "${bundle_dirs[@]}"; do
            wheel_dir="$bundle_dir"
            if [[ -z "$output_dir" ]]; then
                wheel_dir="$bundle_dir/dist"
            fi
            mkdir -p "$wheel_dir"
            cp "$build_dir/wheel/"*.whl "$wheel_dir/"
        done
        if [[ -n "$output_dir" ]]; then
            mv "$bundle_root/"* "$output_dir/"
        fi
        for bundle_dir in "${bundle_dirs[@]}"; do
            printf 'Test bundle: %s\n' "${output_dir:-$bundle_root}${bundle_dir#"$bundle_root"}"
        done
    fi
)
