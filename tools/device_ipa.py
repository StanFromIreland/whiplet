"""Build an unsigned iPhone and iPad IPA on macOS after preparing the project."""

import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from .ios_bundle import check_bundle
from .privacy import PROJECT, ROOT

IPA = Path("dist/Whiplet-unsigned.ipa")
CTYPES = Path("Frameworks/_ctypes.framework/_ctypes")
MARKER = Path("python/lib/python3.15/lib-dynload/_ctypes.cpython-315-iphoneos.fwork")


def check_device(root: Path, app: Path) -> None:
    info = check_bundle(root, app)
    if (
        info.get("CFBundleSupportedPlatforms") != ["iPhoneOS"]
        or info.get("DTPlatformName") != "iphoneos"
    ):
        raise RuntimeError("Expected an iPhoneOS device build.")
    if (app / "embedded.mobileprovision").exists() or (app / "_CodeSignature").exists():
        raise RuntimeError("Refusing to upload an app signature or provisioning profile.")
    for name in (
        "app/whiplet/__main__.py",
        "app_packages/toga_iOS/app.py",
        "app_packages/rubicon/objc/__init__.py",
    ):
        if not (app / name).is_file():
            raise RuntimeError(f"Device build is missing {name}.")
    if (app / MARKER).read_text().strip() != str(CTYPES) or (
        app / CTYPES.with_suffix(".origin")
    ).read_text().strip() != str(MARKER):
        raise RuntimeError("Broken CPython extension mapping for _ctypes.")
    for binary in (info["CFBundleExecutable"], "Frameworks/Python.framework/Python", CTYPES):
        subprocess.run(["xcrun", "lipo", app / binary, "-verify_arch", "arm64"], check=True)


def build(root: Path) -> Path:
    output = root / IPA
    output.parent.mkdir(exist_ok=True)
    # Use a fresh products directory. Only the app belongs in Payload, never
    # Xcode's sibling debug symbols or unpacked framework slices.
    with TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp)
        subprocess.run(
            [
                "xcodebuild",
                "build",
                "-project",
                (root / PROJECT).parent,
                "-target",
                "Whiplet",
                "-configuration",
                "Release",
                "-sdk",
                "iphoneos",
                "-arch",
                "arm64",
                "CODE_SIGNING_ALLOWED=NO",
                "CODE_SIGNING_REQUIRED=NO",
                "CODE_SIGN_IDENTITY=",
                f"CONFIGURATION_BUILD_DIR={stage}",
            ],
            cwd=root,
            check=True,
        )
        app = stage / "Whiplet.app"
        check_device(root, app)
        payload = stage / "Payload"
        payload.mkdir()
        app.rename(payload / app.name)
        # macOS zip preserves execution bits and -y stores symlinks as links.
        subprocess.run(["zip", "-qry", output.name, "Payload"], cwd=stage, check=True)
        archive = stage / output.name
        with ZipFile(archive) as ipa:
            if (
                ipa.testzip() is not None
                or "Payload/Whiplet.app/Info.plist" not in ipa.namelist()
            ):
                raise RuntimeError("Invalid Whiplet IPA.")
        archive.replace(output)
    return output


if __name__ == "__main__":
    print(f"Built {build(ROOT)}. Sign the app and its frameworks before installing.")
