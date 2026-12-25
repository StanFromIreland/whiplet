"""Validate the common resources and metadata of a built Whiplet app."""

import plistlib
from pathlib import Path

if not __package__:  # Imported by a script run from tools/.
    from privacy import check_ipad
else:
    from .privacy import check_ipad

ASSETS = (
    "index.html",
    "style.css",
    "editor.js",
    "editor.css",
    "LICENSE.txt",
    "editor-licenses.txt",
    "native-licenses.txt",
)


def check_bundle(root: Path, app: Path, *, test: bool = False) -> dict:
    if not app.is_dir():
        raise RuntimeError(f"Missing iOS app at {app}.")
    info = plistlib.loads((app / "Info.plist").read_bytes())
    expected_module = "tests.whiplet" if test else "whiplet"
    if info.get("MainModule") != expected_module or not all(
        info.get(key) is True
        for key in ("UIFileSharingEnabled", "LSSupportsOpeningDocumentsInPlace")
    ):
        raise RuntimeError("Check MainModule and the Files integration in Info.plist.")
    suites = app / "app/tests"
    if not test and suites.exists():
        raise RuntimeError("The normal app contains a test package.")
    if test and ((suites / "ui").exists() or (suites / "ios/host").exists()):
        raise RuntimeError("Host-only tests in the iOS app. Check Briefcase cleanup_paths.")
    types = info.get("CFBundleDocumentTypes")
    if not isinstance(types, list) or not any(
        isinstance(entry, dict)
        and entry.get("CFBundleTypeRole") == "Editor"
        and isinstance(entry.get("LSItemContentTypes"), list)
        and "public.python-script" in entry["LSItemContentTypes"]
        for entry in types
    ):
        raise RuntimeError(
            "Regenerate the iOS project with an Editor entry for public.python-script."
        )
    if not {1, 2}.issubset(info.get("UIDeviceFamily", [])):
        raise RuntimeError("The Xcode target must support both iPhone and iPad.")
    check_ipad(info)
    manifest = "PrivacyInfo.xcprivacy"
    installed = app / manifest
    if not installed.is_file() or plistlib.loads(installed.read_bytes()) != plistlib.loads(
        (root / "resources" / manifest).read_bytes()
    ):
        raise RuntimeError("Run python tools/privacy.py and rebuild the iOS app.")
    for name in ASSETS:
        asset = Path("whiplet/assets") / name
        content = (app / "app" / asset).read_bytes()
        if not content or content != (root / "src" / asset).read_bytes():
            raise RuntimeError(f"Stale or empty asset {name}. Update and rebuild the iOS app.")
    bundle = info.get("CFBundleIdentifier")
    if not isinstance(bundle, str) or not bundle:
        raise RuntimeError("The iOS build needs a CFBundleIdentifier.")
    return info
