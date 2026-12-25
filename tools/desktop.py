"""Run Whiplet in a private Playwright window for development. No web server."""

import argparse
import asyncio
import hashlib
import os
import tempfile
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from pathlib import Path

from playwright.async_api import Page, async_playwright

from whiplet.bridge import Bridge, page
from whiplet.controller import Controller


def _project(folder: Path) -> Path:
    directory = folder.expanduser().resolve(strict=True)
    if not directory.is_dir():
        raise NotADirectoryError(f"Expected a folder, got {directory}")
    return directory


@asynccontextmanager
async def window(
    root: Path,
    *,
    folder: Path | None = None,
    engine: str = "webkit",
    headless: bool = True,
    width: int = 1024,
    height: int = 840,
    executable: str | None = None,
    touch: bool = False,
    configure: Callable[[Controller], None] | None = None,
) -> AsyncIterator[Page]:
    """Open the development library or edit an existing project directly."""
    async with AsyncExitStack() as stack:
        scripts, config = root / "Documents", root / "Config"
        if folder is not None:
            scripts = _project(folder)
            # Keep each project's last-open path independent of the demo library.
            key = hashlib.sha256(os.fsencode(scripts)).hexdigest()
            config = (root / "Projects" / key).resolve()
            if config.is_relative_to(scripts):
                # In particular, --folder . must not create .dev in the project.
                if Path(tempfile.gettempdir()).resolve().is_relative_to(scripts):
                    raise ValueError("Choose a --root outside the project folder.")
                config = Path(
                    stack.enter_context(tempfile.TemporaryDirectory(prefix="whiplet-"))
                )

        pw = await stack.enter_async_context(async_playwright())
        browser = await getattr(pw, engine).launch(
            headless=headless, executable_path=executable
        )
        stack.push_async_callback(browser.close)
        tab = await browser.new_page(
            viewport=dict(width=width, height=height),
            has_touch=touch,
            is_mobile=touch,
            service_workers="block",
        )
        await tab.context.route("**/*", lambda route: route.abort())
        await tab.set_content(page())
        controller = Controller(scripts, config, project=folder is not None)
        stack.callback(controller.close)
        if configure:
            configure(controller)
        bridge = Bridge(controller)

        async def evaluate(expression):
            if tab.url != "about:blank":
                raise ValueError("Unexpected navigation")
            return await tab.evaluate(expression)

        # The desktop harness has no WKScriptMessageHandler. Poll while idle.
        task = asyncio.create_task(bridge.serve(evaluate, idle_seconds=0.035))
        try:
            yield tab
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                if not tab.is_closed():
                    await task


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=["webkit", "chromium"], default="webkit")
    parser.add_argument("--executable", help="Path to a local browser executable")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(".dev"),
        help="Development data directory (default .dev)",
    )
    parser.add_argument(
        "--folder",
        type=Path,
        help="Edit an existing folder in place. Changes autosave to the originals.",
    )
    opts = parser.parse_args()
    try:
        async with window(
            opts.root,
            folder=opts.folder,
            headless=False,
            engine=opts.engine,
            executable=opts.executable,
        ) as tab:
            await tab.wait_for_event("close", timeout=0)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    asyncio.run(main())
