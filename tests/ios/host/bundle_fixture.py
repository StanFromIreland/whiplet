"""Stub the files common to Whiplet's device and simulator products."""

import plistlib
from pathlib import Path

from tools.ios_bundle import ASSETS


def write_bundle(root: Path, app: Path) -> dict:
    for folder in (app / "app/whiplet/assets", root / "src/whiplet/assets"):
        folder.mkdir(parents=True)
        for name in ASSETS:
            (folder / name).write_bytes(b"fixture")
    (root / "resources").mkdir()
    for folder in (app, root / "resources"):
        (folder / "PrivacyInfo.xcprivacy").write_bytes(plistlib.dumps({"version": 1}))
    info = {
        "CFBundleIdentifier": "org.custom.whiplet",
        "MainModule": "whiplet",
        "UIFileSharingEnabled": True,
        "LSSupportsOpeningDocumentsInPlace": True,
        "CFBundleDocumentTypes": [
            {"CFBundleTypeRole": "Viewer", "LSItemContentTypes": ["public.text"]},
            {"CFBundleTypeRole": "Editor", "LSItemContentTypes": ["public.python-script"]},
        ],
        "UIDeviceFamily": [1, 2],
        "UILaunchStoryboardName": "Launch Screen",
        "UISupportedInterfaceOrientations~ipad": [
            "UIInterfaceOrientationPortrait",
            "UIInterfaceOrientationPortraitUpsideDown",
            "UIInterfaceOrientationLandscapeLeft",
            "UIInterfaceOrientationLandscapeRight",
        ],
    }
    (app / "Info.plist").write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_BINARY))
    return info
