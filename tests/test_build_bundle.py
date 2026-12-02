import json
import os
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest


BUILD_SCRIPT = Path(__file__).resolve().parents[1] / "sh/build/build.sh"

FAKE_BUILD_TOOL = """\
import hashlib
import json
import os
import sys
from pathlib import Path
from zipfile import ZipFile

args = sys.argv[1:]
state = Path(os.environ["SEMAGENTIC_BUILD_TEST_STATE"])
tool = Path(sys.argv[0]).name
if tool == "uv" and args[0] == "build":
    assert "--wheel" in args
    wheel_dir = Path(args[args.index("--out-dir") + 1])
    wheel_dir.mkdir()
    with ZipFile(wheel_dir / "semagentic-0.0.0-py3-none-any.whl", "w") as wheel:
        wheel.write(Path(args[-1]) / "semagentic/images.json", "semagentic/images.json")
        if not os.environ.get("SEMAGENTIC_BUILD_TEST_OMIT_NOTICES"):
            for name in ("LICENSE", "NOTICE.md"):
                wheel.writestr(f"semagentic-0.0.0.dist-info/licenses/{name}", name)
    with (state / "wheel-builds").open("a") as log:
        print("built", file=log)
elif tool == "uv" and args == ["tool", "dir", "--bin"]:
    print(os.environ["UV_TOOL_BIN_DIR"])
elif tool == "uv" and args[0] == "run":
    os.execv(sys.executable, [sys.executable, *args[args.index("python") + 1:]])
elif tool == "uv":
    assert args[:4] == ["tool", "install", "--python", "3.12"]
    assert Path(args[4]).is_file()
    Path(os.environ["UV_TOOL_DIR"]).mkdir()
    bin_dir = Path(os.environ["UV_TOOL_BIN_DIR"])
    bin_dir.mkdir()
    executable = bin_dir / "semagentic"
    executable.write_text("#!/usr/bin/env bash\\nexit 99\\n")
    executable.chmod(0o755)
elif args[0] == "version":
    print("linux/arm64")
elif args[:2] == ["buildx", "inspect"]:
    builders = state / "builders"
    sys.exit(0 if builders.exists() and args[2] in builders.read_text().split() else 1)
elif args[:2] == ["buildx", "create"]:
    assert args[args.index("--driver") + 1] == "docker-container"
    with (state / "builders").open("a") as log:
        print(args[args.index("--name") + 1], file=log)
elif args[:2] == ["buildx", "build"] and "--output" in args:
    assert args[args.index("--builder") + 1] in (state / "builders").read_text().split()
    platform = args[args.index("--platform") + 1]
    output = args[args.index("--output") + 1]
    if output.startswith("type=local,dest="):
        image = next(arg for arg in args if arg.startswith("IMAGE=")).removeprefix("IMAGE=")
        with (state / "read-packages").open("a") as log:
            print(image, platform, file=log)
        for name in platform.split(","):
            status = Path(output.removeprefix("type=local,dest=")) / name.replace("/", "_") / "status"
            status.parent.mkdir(parents=True)
            status.write_text(os.environ["SEMAGENTIC_BUILD_TEST_DPKG_STATUS"])
    else:
        assert output.startswith("type=registry,")
        tag = args[args.index("--tag") + 1]
        pushed = {"platforms": platform, "dockerfile": (Path(args[-1]) / "Dockerfile").read_text()}
        (state / ("pushed-" + tag.replace("/", "-"))).write_text(json.dumps(pushed))
elif args[:2] == ["buildx", "build"]:
    assert args[args.index("--builder") + 1] in (state / "builders").read_text().split()
    platform = args[args.index("--platform") + 1]
    tag = args[args.index("--tag") + 1]
    digest = "sha256:" + hashlib.sha256(f"{tag} {platform}".encode()).hexdigest()
    if "--push" in args:
        pushed = {"platforms": platform, "digest": digest}
        (state / ("pushed-" + tag.replace("/", "-"))).write_text(json.dumps(pushed))
    else:
        assert "--load" in args
        (state / tag.replace("/", "-")).write_text(platform)
    metadata = {"containerimage.digest": digest}
    Path(args[args.index("--metadata-file") + 1]).write_text(json.dumps(metadata))
elif args[:2] == ["image", "save"]:
    output_index = args.index("--output") + 1
    images = {tag: (state / tag.replace("/", "-")).read_text()
              for tag in args[output_index + 1:]}
    Path(args[output_index]).write_text(json.dumps(images))
elif args[:2] == ["image", "load"]:
    (state / "loaded-images").write_bytes(Path(args[3]).read_bytes())
elif args[:2] == ["image", "inspect"]:
    images = json.loads((state / "loaded-images").read_text())
    assert set(args[2:]) == set(images)
else:
    raise AssertionError(args)
"""


@pytest.fixture
def build_env(tmp_path):
    tools = tmp_path / "bin"
    tools.mkdir()
    build_tool = tools / "build-tool"
    build_tool.write_text(f"#!{sys.executable}\n{FAKE_BUILD_TOOL}")
    build_tool.chmod(0o755)
    (tools / "docker").symlink_to(build_tool)
    (tools / "uv").symlink_to(build_tool)
    return {
        **os.environ,
        "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
        "SEMAGENTIC_BUILD_TEST_STATE": str(tmp_path),
        "SEMAGENTIC_BUILD_TEST_DPKG_STATUS": "Package: bash\nStatus: install ok installed\nVersion: 5.2.15-2\n",
        "TMPDIR": str(tmp_path),
        "UV_TOOL_DIR": str(tmp_path / "uv tools"),
        "UV_TOOL_BIN_DIR": str(tmp_path / "uv bin"),
    }


@pytest.mark.parametrize(
    ("platform_args", "use_out_dir", "expected_platforms"),
    [
        ([], False, ["linux/amd64", "linux/arm64"]),
        ([], True, ["linux/amd64", "linux/arm64"]),
        (["linux/amd64"], True, ["linux/amd64"]),
        (["linux/arm64"], False, ["linux/arm64"]),
        (["--all-platforms"], False, ["linux/amd64", "linux/arm64"]),
    ],
)
def test_build_bundles(tmp_path, build_env, platform_args, use_out_dir, expected_platforms):
    output_dir = tmp_path / "requested output"
    command = ["bash", str(BUILD_SCRIPT), *platform_args]
    if use_out_dir:
        command.extend(["--out-dir", str(output_dir)])
    result = subprocess.run(
        command,
        env=build_env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    bundles = [Path(line.removeprefix("Test bundle: "))
               for line in result.stdout.splitlines() if line.startswith("Test bundle: ")]
    assert len(bundles) == len(expected_platforms)
    assert (tmp_path / "wheel-builds").read_text().splitlines() == ["built"]

    wheels = []
    for bundle, platform in zip(bundles, expected_platforms):
        if len(expected_platforms) > 1:
            assert bundle.name == platform.replace("/", "-")
        if use_out_dir:
            assert (bundle.parent if len(expected_platforms) > 1 else bundle) == output_dir
        assert (bundle / "platform.txt").read_text().strip() == platform
        assert (bundle / "commit.txt").read_text().strip()
        assert os.access(bundle / "setup.sh", os.X_OK)

        wheel_dir = bundle if use_out_dir else bundle / "dist"
        (wheel,) = wheel_dir.glob("semagentic-*-py3-none-any.whl")
        wheels.append(wheel.read_bytes())
        with ZipFile(wheel) as archive:
            images = json.loads(archive.read("semagentic/images.json"))
        tags = (bundle / "image-tags.txt").read_text().splitlines()
        assert tags == [images["runtime"], images["proxy"]]
        assert json.loads((bundle / "images.tar").read_text()) == dict.fromkeys(tags, platform)

    assert all(wheel == wheels[0] for wheel in wheels)


def test_builds_create_their_builder_once(tmp_path, build_env):
    for output in ("first", "second"):
        subprocess.run(
            ["bash", str(BUILD_SCRIPT), "--out-dir", str(tmp_path / output)],
            env=build_env,
            check=True,
            capture_output=True,
            timeout=60,
        )
    assert len((tmp_path / "builders").read_text().splitlines()) == 1


def test_build_rejects_a_wheel_without_its_license_files(tmp_path, build_env):
    output_dir = tmp_path / "dist"
    result = subprocess.run(
        ["bash", str(BUILD_SCRIPT), "linux/arm64", "--out-dir", str(output_dir)],
        env={**build_env, "SEMAGENTIC_BUILD_TEST_OMIT_NOTICES": "1"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode != 0
    assert "Missing LICENSE" in result.stderr
    assert not list(output_dir.glob("*.whl"))


def test_release_pushes_both_platforms_and_names_them_by_digest(tmp_path, build_env):
    output_dir = tmp_path / "dist"
    subprocess.run(
        ["bash", str(BUILD_SCRIPT), "--release", "v0.0.0", "--out-dir", str(output_dir)],
        env=build_env,
        check=True,
        capture_output=True,
        timeout=60,
    )
    (wheel,) = output_dir.iterdir()
    with ZipFile(wheel) as archive:
        images = json.loads(archive.read("semagentic/images.json"))
    assert set(images) == {"runtime", "proxy"}
    for reference in images.values():
        tag, digest = reference.split("@")
        assert tag.endswith(":v0.0.0")
        pushed = json.loads((tmp_path / ("pushed-" + tag.replace("/", "-"))).read_text())
        assert pushed == {"platforms": "linux/amd64,linux/arm64", "digest": digest}
    read = (tmp_path / "read-packages").read_text().splitlines()
    assert sorted(read) == sorted(f"{reference} linux/amd64,linux/arm64" for reference in images.values())
    source = json.loads((tmp_path / "pushed-ghcr.io-semagentic-gpl-source:v0.0.0").read_text())
    assert source["platforms"] == "linux/amd64,linux/arm64"


def test_release_stops_on_a_debian_package_nobody_reviewed(tmp_path, build_env):
    output_dir = tmp_path / "dist"
    status = "Package: unreviewed\nStatus: install ok installed\nVersion: 1.0-1\n"
    result = subprocess.run(
        ["bash", str(BUILD_SCRIPT), "--release", "v0.0.0", "--out-dir", str(output_dir)],
        env={**build_env, "SEMAGENTIC_BUILD_TEST_DPKG_STATUS": status},
        capture_output=True,
        timeout=60,
    )
    assert result.returncode != 0
    assert not (tmp_path / "pushed-ghcr.io-semagentic-gpl-source:v0.0.0").exists()
    assert not list(output_dir.glob("*.whl"))


@pytest.mark.parametrize("extra_args", [["linux/amd64", "--out-dir", "dist"], []])
def test_release_refuses_one_platform_or_no_out_dir(tmp_path, build_env, extra_args):
    result = subprocess.run(
        ["bash", str(BUILD_SCRIPT), "--release", "v0.0.0", *extra_args],
        cwd=tmp_path,
        env=build_env,
        capture_output=True,
        timeout=60,
    )
    assert result.returncode == 2
    assert not (tmp_path / "builders").exists()


def test_setup_installs_without_running_semagentic(tmp_path, build_env):
    bundle = tmp_path / "test bundle"
    subprocess.run(
        ["bash", str(BUILD_SCRIPT), "linux/arm64", "--out-dir", str(bundle)],
        env=build_env,
        check=True,
        capture_output=True,
        timeout=60,
    )
    result = subprocess.run(
        ["./setup.sh"], cwd=bundle, env=build_env, capture_output=True, text=True, timeout=60,
    )
    executable = Path(build_env["UV_TOOL_BIN_DIR"]) / "semagentic"
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"Semagentic installed at {executable}"
    assert os.access(executable, os.X_OK)
    assert Path(build_env["UV_TOOL_DIR"]).is_dir()
    assert not (bundle / "bin").exists()
    assert not (bundle / "tools").exists()
    assert not (bundle / "project").exists()
