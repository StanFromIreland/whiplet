"""Open Python documents from Files and text files or folders in the iOS picker."""

import toga_iOS.app as toga_app
from rubicon.objc import (
    NSObject,
    ObjCClass,
    ObjCProtocol,
    objc_const,
    objc_id,
    objc_method,
    objc_property,
    send_super,
)
from rubicon.objc.runtime import load_library

from .ios_access import FileSelection, foreground

# The app and Toga iOS both maintain one window. UIKit can supply URL contexts
# before startup finishes or later when it reactivates the existing scene.
_receiver = None
_pending = []


def _open_contexts(contexts):
    for context in contexts.allObjects:
        item = context.URL, not context.options.openInPlace
        if _receiver is None:
            _pending.append(item)
        else:
            _receiver.receive(*item)


class WhipletSceneDelegate(toga_app.PythonSceneDelegate):
    @objc_method
    def scene_willConnectToSession_options_(self, scene, session, options) -> None:
        send_super(
            __class__,
            self,
            "scene:willConnectToSession:options:",
            scene,
            session,
            options,
            restype=None,
            argtypes=[objc_id, objc_id, objc_id],
        )
        _open_contexts(options.URLContexts)

    @objc_method
    def scene_openURLContexts_(self, scene, contexts) -> None:
        _open_contexts(contexts)

    @objc_method
    def sceneDidEnterBackground_(self, scene) -> None:
        foreground(False)
        send_super(
            __class__, self, "sceneDidEnterBackground:", scene, restype=None, argtypes=[objc_id]
        )

    @objc_method
    def sceneWillEnterForeground_(self, scene) -> None:
        foreground(True)
        send_super(
            __class__,
            self,
            "sceneWillEnterForeground:",
            scene,
            restype=None,
            argtypes=[objc_id],
        )


def install_scene_delegate() -> None:
    """Toga iOS 0.6.0 looks up this class when configuring each connecting scene."""
    toga_app.PythonSceneDelegate = WhipletSceneDelegate


def picker_types(folder: bool):
    """Choose one folder, or a Python script or other text document."""
    framework = load_library("UniformTypeIdentifiers")
    symbols = ("UTTypeFolder",) if folder else ("UTTypePythonScript", "UTTypeText")
    return [objc_const(framework, symbol) for symbol in symbols]


class WhipletPickerDelegate(NSObject, protocols=[ObjCProtocol("UIDocumentPickerDelegate")]):
    owner = objc_property(object, weak=True)

    @objc_method
    def documentPicker_didPickDocumentsAtURLs_(self, picker, urls) -> None:
        if urls:
            self.owner.receive(urls[0], folder=self.owner.folder)
        else:
            self.owner.cancelled()

    @objc_method
    def documentPickerWasCancelled_(self, picker) -> None:
        self.owner.cancelled()


class IOSFiles:
    """UIKit callbacks run on the main thread. The controller queues the actual I/O."""

    def __init__(self, presenter, opened, cancelled, failed):
        global _receiver
        self.presenter = presenter
        self.opened = opened
        self.cancelled = cancelled
        self.failed = failed
        self.folder = False
        # The picker only holds a weak reference to its delegate.
        self.delegate = WhipletPickerDelegate.alloc().init()
        self.delegate.owner = self
        _receiver = self
        for item in _pending:
            self.receive(*item)
        _pending.clear()

    def receive(self, url, copy_only=False, *, folder=False):
        try:
            selection = FileSelection(url, folder=folder, copy_only=copy_only)
            try:
                self.opened(selection)
            except Exception:
                selection.close()
                raise
        except Exception as exc:
            self.failed(str(exc) or "Could not open this item in Files.")

    def pick(self, folder=False):
        if self.presenter.presentedViewController is not None:
            raise RuntimeError("Dismiss the current window before opening Files.")
        picker = (
            ObjCClass("UIDocumentPickerViewController")
            .alloc()
            .initForOpeningContentTypes(picker_types(folder), asCopy=False)
        )
        self.folder = folder
        picker.allowsMultipleSelection = False
        picker.delegate = self.delegate
        self.presenter.presentViewController(picker, animated=True, completion=None)
