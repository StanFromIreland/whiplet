"""Prepare Briefcase's iOS target for iPad resizing, privacy and unsigned builds.

Run after creating or regenerating the Xcode project. The existing build phase
runs before signing. It reads the current manifest on every build, including
Archive, so editing the manifest itself doesn't require another patch.
"""

import plistlib
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.parsers.expat import ExpatError

ROOT = Path(__file__).resolve().parents[1]
PROJECT = Path("build/whiplet/ios/xcode/Whiplet.xcodeproj/project.pbxproj")
INFO = PROJECT.parents[1] / "Whiplet/Whiplet-Info.plist"
MANIFEST = Path("resources/PrivacyInfo.xcprivacy")
IPAD_ORIENTATIONS = {
    "UIInterfaceOrientationPortrait",
    "UIInterfaceOrientationPortraitUpsideDown",
    "UIInterfaceOrientationLandscapeLeft",
    "UIInterfaceOrientationLandscapeRight",
}

# The generated project is in build/whiplet/ios/xcode. Xcode stores the shell
# script on a single line with literal backslash escapes in its OpenStep plist.
_ANCHOR = r"\ninstall_python Support/Python.xcframework app app_packages\n"
# CPython calls codesign for each extension even when Xcode skips app signing.
# Use an ad hoc identity only for unsigned builds. A device installer must
# subsequently sign the entire app, including its frameworks, with one team.
_START = 'shellScript = "set -e'
_UNSIGNED = (
    r"\nif [ \"$CODE_SIGNING_ALLOWED\" = NO ]; then"
    r"\n    CODESIGNING_FOLDER_PATH=\"$TARGET_BUILD_DIR/$WRAPPER_NAME\""
    r"\n    EXPANDED_CODE_SIGN_IDENTITY=-"
    r"\nfi"
)
_COPY = (
    r"/bin/cp \"$PROJECT_DIR/../../../../resources/PrivacyInfo.xcprivacy\" "
    r"\"$CODESIGNING_FOLDER_PATH/PrivacyInfo.xcprivacy\"\n"
)


def check_ipad(info: dict) -> None:
    """Split View needs an adaptive launch screen and all four iPad orientations."""
    orientations = info.get("UISupportedInterfaceOrientations~ipad")
    if not isinstance(orientations, list) or not IPAD_ORIENTATIONS.issubset(orientations):
        raise ValueError("Whiplet needs all four iPad orientations in Info.plist.")
    if info.get("UILaunchStoryboardName") != "Launch Screen":
        raise ValueError("Expected the adaptive Launch Screen storyboard for iPad.")
    for key in ("UIRequiresFullScreen", "UIRequiresFullScreen~ipad"):
        if info.get(key, False) is not False:
            raise ValueError(f"{key} prevents iPad multitasking. Run python tools/privacy.py.")


def _ipad_info(path: Path) -> bytes | None:
    """Enable resizing and reconcile the launch module after a test run."""
    source = path.read_bytes()
    info = plistlib.loads(source)
    if not isinstance(info, dict) or info.get("MainModule") not in ("whiplet", "tests.whiplet"):
        raise ValueError("Unexpected Whiplet Info.plist. Review the template.")
    if source.count(b"<key>UIRequiresFullScreen</key>") > 1:
        raise ValueError("Duplicate UIRequiresFullScreen. Review the template and pyproject.")
    if not path.with_name("Launch Screen.storyboard").is_file():
        raise ValueError("Missing Launch Screen.storyboard. Review the template.")
    changed = info.get("UIRequiresFullScreen") is True
    if changed:
        del info["UIRequiresFullScreen"]
    # Briefcase update replaces app/ but leaves the previous MainModule until
    # briefcase build. The unsigned IPA path calls xcodebuild directly.
    sources = path.parent / "app"
    if (
        info["MainModule"] == "tests.whiplet"
        and (sources / "whiplet/__main__.py").is_file()
        and not (sources / "tests").exists()
    ):
        info["MainModule"] = "whiplet"
        changed = True
    check_ipad(info)
    return plistlib.dumps(info, sort_keys=False) if changed else None


def _manifest_phase(original: str) -> str:
    """Patch exactly one known build phase, leaving other customizations intact."""

    phases = [line.strip() for line in original.splitlines() if _ANCHOR in line]
    if (
        len(phases) != 1
        or not phases[0].startswith(_START + r"\n")
        or original.count(_ANCHOR) != 1
    ):
        raise ValueError("Expected one Briefcase Python install phase. Review the template.")

    phase = phases[0]
    mentions = original.count(MANIFEST.name)
    if not mentions and phase.endswith(_ANCHOR + '";'):
        updated = phase.replace(_ANCHOR, _ANCHOR + _COPY)
    elif mentions == 2 and phase.endswith(_ANCHOR + _COPY + '";'):
        updated = phase  # Also upgrade projects prepared before unsigned builds.
    else:
        raise ValueError(
            "Unexpected Xcode build phase or existing manifest. Review the project."
        )
    if not updated.startswith(_START + _UNSIGNED):
        updated = updated.replace(_START, _START + _UNSIGNED, 1)
    return original.replace(phase, updated)


def _replace(path: Path, content: bytes) -> None:
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as temp:
        temp.write(content)
        temp.close()
        Path(temp.name).replace(path)


def install(root: Path) -> bool:
    """Validate all inputs before changing either generated file."""
    project = root / PROJECT
    if not project.is_file():
        raise ValueError("Run briefcase create iOS before preparing the iOS project.")
    with (root / MANIFEST).open("rb") as stream:
        plistlib.load(stream)
    original = project.read_text(encoding="utf-8")
    patched = _manifest_phase(original)
    info = _ipad_info(root / INFO)
    if patched != original:
        _replace(project, patched.encode("utf-8"))
    if info is not None:
        _replace(root / INFO, info)
    return patched != original or info is not None


if __name__ == "__main__":
    try:
        changed = install(ROOT)
    except (OSError, ValueError, plistlib.InvalidFileException, ExpatError) as exc:
        raise SystemExit(f"iOS project preparation failed. {exc}") from exc
    print(
        "Privacy manifest and iPad settings installed."
        if changed
        else "iOS project already configured."
    )
