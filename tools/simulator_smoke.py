"""Verify a Briefcase Debug build and launch it on a disposable iOS simulator."""

import argparse
import json
import plistlib
import re
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

if __spec__ is None:  # Running python tools/simulator_smoke.py from the Makefile.
    from ios_bundle import check_bundle
else:
    from .ios_bundle import check_bundle

ROOT = Path(__file__).resolve().parents[1]
APP = Path("build/whiplet/ios/xcode/build/Debug-iphonesimulator/Whiplet.app")
FAMILIES = {"iphone": "iPhone", "ipad": "iPad"}


def version(label: str) -> tuple[int, ...]:
    # Xcode mixes two- and three-component versions in the same inventory.
    return (*map(int, label.split(".")), 0, 0)[:3]


def target(inventory: dict, family: str = "iphone") -> tuple[str, str]:
    """Choose a supported device type on the latest installed iOS 17+ runtime."""
    prefix = f"com.apple.CoreSimulator.SimDeviceType.{FAMILIES[family]}"
    runtimes = [
        runtime
        for runtime in inventory["runtimes"]
        if runtime["isAvailable"]
        and runtime["identifier"].startswith("com.apple.CoreSimulator.SimRuntime.iOS-")
    ]
    for runtime in sorted(runtimes, key=lambda r: version(r["version"]), reverse=True):
        release = version(runtime["version"])
        if release[0] < 17:
            continue
        models = runtime.get("supportedDeviceTypes")
        if models is None:
            # Some simctl versions only report compatibility on the device types.
            models = [
                model
                for model in inventory.get("devicetypes", [])
                if model.get("minRuntimeVersionString")
                and version(model["minRuntimeVersionString"])
                <= release
                <= version(model.get("maxRuntimeVersionString") or "65535")
            ]
        identifiers = (
            model["identifier"] if isinstance(model, dict) else model
            for model in models
            if not isinstance(model, dict) or model.get("isAvailable", True)
        )
        matches = sorted(i for i in identifiers if i.startswith(prefix))
        if matches:
            return matches[0], runtime["identifier"]
    raise RuntimeError(
        f"Install an iOS 17 or newer simulator runtime with {FAMILIES[family]} support in Xcode."
    )


def simctl(*args: str, timeout: int = 60) -> str:
    return subprocess.run(
        ["xcrun", "simctl", *args],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
        timeout=timeout,
    ).stdout.strip()


def await_start(data: Path, timeout: float = 60) -> None:
    # On a fresh install the first WebView request records an empty workspace.
    settings = data / "Library/Application Support/Config/settings.json"
    documents = data / "Documents"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with suppress(FileNotFoundError, json.JSONDecodeError):
            state = json.loads(settings.read_text(encoding="utf-8"))
            if (
                isinstance(state, dict)
                and "last" in state
                and state["last"] is None
                and isinstance(state.get("settings"), dict)
                and documents.is_dir()
                and not any(documents.glob("*.py"))
            ):
                return
        time.sleep(0.25)
    raise TimeoutError(
        "Whiplet did not open an empty workspace. Check the Python and WebKit startup logs."
    )


def save_screenshot(device: str, image: Path, *, timeout: int = 60) -> None:
    """Only replace an earlier screenshot after simctl has produced a new one."""
    with TemporaryDirectory(dir=image.parent) as temp:
        capture = Path(temp) / image.name
        simctl("io", device, "screenshot", str(capture), timeout=timeout)
        if not capture.is_file() or not capture.stat().st_size:
            raise RuntimeError(f"simctl did not produce a screenshot for {image}.")
        capture.replace(image)


def save_archive(app: Path, output: Path) -> None:
    """Zip the app bundle for a hosted simulator, replacing an earlier archive when complete."""
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        archive = Path(temp).absolute() / "app.zip"
        # Like the IPA, keep execution bits and store symlinks as links.
        subprocess.run(
            ["zip", "-qry", str(archive), app.name], cwd=app.parent, check=True, timeout=300
        )
        archive.replace(output)


def save_failure(device: str, folder: Path) -> None:
    """Collect diagnostics from this simulator only, without host logs or environment dumps."""
    with suppress(OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        save_screenshot(device, folder / "failure.png", timeout=15)
    with suppress(OSError, ValueError, subprocess.SubprocessError):
        logs = simctl(
            "spawn",
            device,
            "log",
            "show",
            "--style",
            "compact",
            "--info",
            "--last",
            "2m",
            "--predicate",
            'process == "Whiplet"',
            timeout=20,
        )
        # Retain only recent startup messages and omit potentially sensitive lines.
        sensitive = re.compile(
            r"password|secret|token|authorization|cookie|api[_-]?key|://", re.I
        )
        lines = [line[:500] for line in logs.splitlines()[-150:] if not sensitive.search(line)]
        (folder / "whiplet.log").write_text("\n".join(lines) + "\n", encoding="utf-8")


@contextmanager
def temporary_simulator(family: str, diagnostics: Path | None) -> Iterator[str]:
    """Own only the device created here, including when a check or its diagnostics fail."""
    inventory = json.loads(simctl("list", "-j"))
    model, runtime = target(inventory, family)
    existing = {d["udid"].upper() for group in inventory["devices"].values() for d in group}
    name = f"Whiplet Smoke {uuid4().hex[:8]}"
    # Only ever operate on a fresh, explicit UUID. Never pass 'booted' or 'all'.
    device = str(UUID(simctl("create", name, model, runtime))).upper()
    if device in existing:
        raise RuntimeError("Unexpected existing simulator identifier. Leaving it untouched.")
    succeeded = False
    try:
        print(f"[boot] Starting {model} on {runtime} ({device})", flush=True)
        simctl("bootstatus", device, "-b", timeout=240)
        yield device
        succeeded = True
    except Exception:
        if diagnostics is not None:
            save_failure(device, diagnostics)
        raise
    finally:
        with suppress(OSError):
            print(f"[cleanup] Removing temporary simulator {device}", flush=True)
        # A failed boot may leave the device shut down already.
        with suppress(OSError, subprocess.SubprocessError):
            simctl("shutdown", device)
        try:
            simctl("delete", device)
        except (OSError, subprocess.SubprocessError):
            if succeeded:
                raise
            print(f"Also failed to remove temporary simulator {device}.", file=sys.stderr)


def briefcase(root: Path, device: str, *args: str, timeout: int) -> None:
    """Stream Briefcase's build and test output directly to the calling console."""
    subprocess.run(
        [sys.executable, "-m", "briefcase", *args, "--device", device, "--no-input"],
        cwd=root,
        check=True,
        timeout=timeout,
    )


def smoke(
    root: Path,
    *,
    family: str = "iphone",
    screenshot: bool = False,
    diagnostics: Path | None = None,
    archive: Path | None = None,
    build: bool = False,
    test: bool = False,
    timeout: int = 900,
) -> None:
    if test and not build:
        raise ValueError("--test requires --build.")
    if timeout <= 0:
        raise ValueError("--timeout must be positive.")
    if diagnostics is not None:
        diagnostics = diagnostics.absolute()
        diagnostics.mkdir(parents=True, exist_ok=True)
    # Fail before creating a simulator when checking a prebuilt bundle.
    bundle = None if build else check_bundle(root, root / APP)["CFBundleIdentifier"]
    with temporary_simulator(family, diagnostics) as device:
        if bundle is None:
            print("[build] Building the normal Whiplet app", flush=True)
            briefcase(root, device, "build", "iOS", timeout=timeout)
            bundle = check_bundle(root, root / APP)["CFBundleIdentifier"]

        print("[smoke] Installing Whiplet and checking first launch", flush=True)
        simctl("install", device, str(root / APP), timeout=300)
        simctl("launch", device, bundle)
        data = Path(simctl("get_app_container", device, bundle, "data"))
        if not data.is_absolute():
            raise RuntimeError("simctl returned no data container.")
        await_start(data)
        print("[smoke] The editor opened an empty workspace", flush=True)
        images = []
        if diagnostics is not None:
            images.append(diagnostics / "smoke.png")
        if screenshot or (build and diagnostics is None):
            images.append(root / "build/simulator-smoke.png")
        if images:
            time.sleep(1)  # Let WebKit render the first response.
        for image in images:
            save_screenshot(device, image)
            print(f"[smoke] Saved {image}", flush=True)

        # Test mode overwrites this build, so archive the app that just launched.
        if archive is not None:
            save_archive(root / APP, archive)
            print(f"[smoke] Saved {archive}", flush=True)

        # Test mode rebuilds and replaces the normal app on this simulator.
        if test:
            print("[test] Running the embedded Python tests", flush=True)
            briefcase(root, device, "run", "iOS", "--test", timeout=timeout)
            check_bundle(root, root / APP, test=True)
            print("[test] Embedded tests passed", flush=True)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--family", choices=FAMILIES, default="iphone", help="Device family (default: iphone)"
    )
    parser.add_argument(
        "--build",
        action="store_true",
        help="After make project, build for this simulator and capture the first launch.",
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="After the smoke check, replace the app with its test build. Requires --build.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=900,
        metavar="SECONDS",
        help="Time limit for each Briefcase command (default: 900).",
    )
    parser.add_argument(
        "--screenshot", action="store_true", help="Save build/simulator-smoke.png"
    )
    parser.add_argument(
        "--diagnostics",
        type=Path,
        metavar="PATH",
        help="Save smoke.png after launch. On failure also try to save failure.png and whiplet.log.",
    )
    parser.add_argument(
        "--archive",
        type=Path,
        metavar="PATH",
        help="After the smoke check, zip the normal simulator app for a service like Appetize.",
    )
    args = parser.parse_args(argv)
    try:
        smoke(ROOT, **vars(args))
    except (
        OSError,
        KeyError,
        ValueError,
        RuntimeError,
        plistlib.InvalidFileException,
        subprocess.SubprocessError,
    ) as exc:
        raise SystemExit(f"Simulator check failed. {exc}") from exc


if __name__ == "__main__":
    main()
