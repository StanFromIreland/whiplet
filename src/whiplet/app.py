"""The iOS application. Keep platform-specific code out of the interpreter."""

from pathlib import Path

import toga
from rubicon.objc import NSObject, ObjCClass, ObjCProtocol, objc_method, objc_property
from toga_iOS.libs import NSURL  # Also loads WebKit before looking up its protocol.

from .bridge import Bridge, page
from .controller import Controller
from .ios_bookmarks import FolderBookmarks
from .ios_files import IOSFiles, install_scene_delegate


class WhipletWakeup(NSObject, protocols=[ObjCProtocol("WKScriptMessageHandler")]):
    bridge = objc_property(object, weak=True)

    @objc_method
    def userContentController_didReceiveScriptMessage_(self, controller, message) -> None:
        if self.bridge is not None:
            self.bridge.wake.set()


class Whiplet(toga.App):
    def startup(self):
        self.main_window = toga.Window(
            title=self.formal_name,
            on_show=self.resume,
            on_hide=self.pause,
            on_lose_focus=self.flush,
        )
        # Controller commands run off the main thread. Present both system
        # sheets on the app's event loop, including after an iCloud download.
        self.bridge = Bridge(
            Controller(
                self.paths.data,
                self.paths.config,
                share=lambda path: self.loop.call_soon_threadsafe(self.share, path),
                bookmarks=FolderBookmarks(self.paths.config),
                pick=lambda folder: self.loop.call_soon_threadsafe(self.pick, folder),
            )
        )
        self.ios_files = IOSFiles(
            self.main_window._impl.native.rootViewController,
            self.opened,
            self.finished,
            self.finished,
        )
        self.web = toga.WebView(
            content=page(),
            on_navigation_starting=lambda widget, url, **kwargs: False,
            flex=1,
        )
        # These two native integrations are isolated here and pinned to toga-iOS.
        native = self.web._impl.native
        native.inspectable = False
        self.listener = WhipletWakeup.alloc().init()
        self.listener.bridge = self.bridge
        native.configuration.userContentController.addScriptMessageHandler(
            self.listener, name="whiplet"
        )
        self.main_window.content = self.web
        self.main_window.show()

    async def on_running(self):
        await self.bridge.serve(self.web.evaluate_javascript)

    def pick(self, folder):
        try:
            self.ios_files.pick(folder=folder)
        except (OSError, RuntimeError, ValueError) as exc:
            self.finished(str(exc))

    def opened(self, selection):
        self.bridge.controller.offer(selection)
        self.bridge.wake.set()

    def finished(self, error=None):
        self.bridge.controller.picker_finished(error)
        self.bridge.wake.set()

    def on_exit(self):
        self.bridge.controller.close()
        return True

    def resume(self, window, **kwargs):
        self.bridge.visible.set()
        self.bridge.wake.set()

    async def flush(self, window, **kwargs):
        # Best effort before iOS suspends the app. Debounced saves run independently.
        try:
            await self.web.evaluate_javascript("window.whiplet && window.whiplet.save()")
        except RuntimeError:
            pass  # The WebView is already suspended.

    def pause(self, window, **kwargs):
        self.bridge.visible.clear()

    def share(self, path: Path):
        """Present the system share sheet. iPad requires a popover anchor."""
        url = NSURL.fileURLWithPath(str(path))
        activity = (
            ObjCClass("UIActivityViewController")
            .alloc()
            .initWithActivityItems([url], applicationActivities=None)
        )
        presenter = self.main_window._impl.native.rootViewController
        popover = activity.popoverPresentationController
        if popover is not None:
            popover.sourceView = presenter.view
            popover.sourceRect = presenter.view.bounds
            popover.permittedArrowDirections = 0
        presenter.presentViewController(activity, animated=True, completion=None)


def main():
    install_scene_delegate()
    return Whiplet(app_name="whiplet")
