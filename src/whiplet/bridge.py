"""One local WebView, one Python controller. No HTTP listener or runtime downloads."""

import asyncio
import base64
import hashlib
import json
from collections.abc import Awaitable, Callable
from pathlib import Path

from .controller import Controller

ASSETS = Path(__file__).parent / "assets"


def page() -> str:
    """Load all code from the signed bundle. Only the exact editor script can run."""
    script = (ASSETS / "editor.js").read_text(encoding="utf-8")
    styles = "\n".join(
        (ASSETS / file).read_text(encoding="utf-8") for file in ("editor.css", "style.css")
    )
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    return (
        (ASSETS / "index.html")
        .read_text(encoding="utf-8")
        .replace("{{digest}}", digest)
        .replace("{{style}}", styles)
        .replace("{{script}}", script)
    )


class Bridge:
    """Serial request/response transport over Toga's evaluate_javascript.

    WebKit messages only wake the loop. The UI keeps requests until acknowledged,
    so a cancelled JavaScript evaluation doesn't silently drop pending saves.
    """

    def __init__(self, controller: Controller):
        self.controller = controller
        self.visible = asyncio.Event()
        self.visible.set()
        self.wake = asyncio.Event()
        self.wake.set()
        self.outgoing = {"replies": [], "events": []}
        self.event_batch = 0

    async def tick(self, evaluate: Callable[[str], Awaitable[str]]) -> bool:
        payload = json.dumps(self.outgoing, separators=(",", ":"), allow_nan=False)
        incoming = await evaluate(f"window.whiplet && window.whiplet.exchange({payload})")
        if not incoming:
            return False
        try:
            requests = json.loads(incoming)
        except (ValueError, TypeError):
            return False
        if not isinstance(requests, list):
            return False
        # A file provider may have to download an iCloud item. Keep the
        # exchange serial, but never block UIKit during file coordination.
        if requests and self.controller.pick is not None:
            self.outgoing = await asyncio.to_thread(self.controller.respond, requests)
        else:
            self.outgoing = self.controller.respond(requests)
        if self.outgoing["events"]:
            # Evaluation can finish in WebKit but lose its return value during
            # suspension. A retry must not echo the same output a second time.
            self.event_batch += 1
            self.outgoing["batch"] = self.event_batch
        return bool(requests or self.outgoing["events"])

    async def serve(self, evaluate, *, idle_seconds=1.0):
        while True:
            await self.visible.wait()
            self.wake.clear()
            try:
                if await self.tick(evaluate):
                    continue  # Deliver queued replies without another timer.
            except RuntimeError:
                # The view may be between lifecycle states. Keep unacknowledged
                # replies until WebKit can accept them again.
                await asyncio.sleep(0.25)
                continue
            timeout = 0.025 if self.controller.kernel.busy else idle_seconds
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=timeout)
            except TimeoutError:
                pass
