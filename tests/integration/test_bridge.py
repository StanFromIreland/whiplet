"""Model WebKit's asynchronous JavaScript boundary with a real controller."""

import asyncio
import json
import tempfile
import threading
import unittest
import unittest.mock
from pathlib import Path

from tests.integration.providers import DiskSelection
from whiplet.bridge import Bridge
from whiplet.controller import Controller


class Exchange:
    """Consume the exact serialized payload and return pending UI requests."""

    def __init__(self):
        self.packets = asyncio.Queue()
        self.pending = []

    def request(self, number, action, **data):
        self.pending.append({"id": number, "action": action, "data": data})

    async def evaluate(self, javascript):
        prefix = "window.whiplet && window.whiplet.exchange("
        if not javascript.startswith(prefix) or not javascript.endswith(")"):
            raise AssertionError(f"Unexpected JavaScript: {javascript!r}")
        packet = json.loads(javascript[len(prefix) : -1])
        self.packets.put_nowait(packet)
        requests, self.pending = self.pending, []
        return json.dumps(requests)

    async def receive(self):
        return await asyncio.wait_for(self.packets.get(), timeout=3)


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.app = Controller(root / "Documents", root / "config")
        self.addCleanup(self.app.close)
        self.bridge = Bridge(self.app)
        self.exchange = Exchange()

    def serve(self, evaluate=None, *, idle_seconds=60):
        task = asyncio.create_task(
            self.bridge.serve(evaluate or self.exchange.evaluate, idle_seconds=idle_seconds)
        )

        async def shutdown():
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        self.addAsyncCleanup(shutdown)

    async def test_cold_files_selection_is_delivered_once_and_read_off_main_thread(self):
        self.app.pick = lambda folder: None
        path = self.app.files.root.parent / "outside.py"
        path.write_bytes(b"print(49)")
        selection = DiskSelection(path)
        self.app.offer(selection)
        self.exchange.request(1, "start")
        await self.bridge.tick(self.exchange.evaluate)
        await self.exchange.receive()
        await self.bridge.tick(self.exchange.evaluate)
        first = await self.exchange.receive()
        self.assertTrue(first["replies"][0]["result"]["nativeFiles"])
        (event,) = first["events"]
        self.exchange.request(2, "attach", token=event["token"])
        await self.bridge.tick(self.exchange.evaluate)
        self.assertEqual((await self.exchange.receive())["events"], [])
        await self.bridge.tick(self.exchange.evaluate)
        last = await self.exchange.receive()
        self.assertEqual(last["replies"][0]["result"]["document"]["source"], "print(49)")
        self.assertEqual(last["events"], [])
        self.assertTrue(selection.accesses)
        for _, _, thread in selection.accesses:
            self.assertNotEqual(thread, threading.get_ident())

    async def test_tick_batches_commands_and_transports_source_verbatim(self):
        source = """# </script> '"); 🐦 \u2028\nprint("hello")\n"""
        self.exchange.request(7, "create", name="π.py", source=source)
        self.exchange.request(8, "open", name="../outside.py")
        self.exchange.request(9, "open", name="π.py")
        self.assertTrue(await self.bridge.tick(self.exchange.evaluate))
        self.assertEqual(await self.exchange.receive(), {"events": [], "replies": []})
        self.assertFalse(await self.bridge.tick(self.exchange.evaluate))
        packet = await self.exchange.receive()
        self.assertEqual(packet["events"], [])
        created, denied, opened = packet["replies"]
        self.assertEqual([created["id"], denied["id"], opened["id"]], [7, 8, 9])
        self.assertTrue(denied["error"])
        self.assertEqual(created["result"]["document"]["source"], source)
        self.assertEqual(created["result"], opened["result"])
        self.assertFalse(await self.bridge.tick(self.exchange.evaluate))
        self.assertEqual(await self.exchange.receive(), {"events": [], "replies": []})

    async def test_unready_view_retains_an_unacknowledged_save(self):
        doc = self.app.dispatch("create", {"name": "save.py"})["document"]
        self.exchange.request(1, "save", **{**doc, "source": "n = 8"})
        await self.bridge.tick(self.exchange.evaluate)
        await self.exchange.receive()

        async def unready(javascript):
            return None

        self.assertFalse(await self.bridge.tick(unready))
        self.assertFalse(await self.bridge.tick(self.exchange.evaluate))
        packet = await self.exchange.receive()
        saved = self.app.files.read(doc["name"])
        self.assertEqual(saved["source"], "n = 8")
        self.assertEqual(
            packet["replies"], [{"id": 1, "result": {"revision": saved["revision"]}}]
        )

    async def test_serve_pauses_when_hidden_and_wakes_immediately(self):
        self.bridge.visible.clear()
        self.serve()
        await asyncio.sleep(0)
        self.assertTrue(self.exchange.packets.empty())
        self.bridge.visible.set()
        self.assertEqual(await self.exchange.receive(), {"events": [], "replies": []})

        # A long idle interval ensures delivery depends on the explicit wake.
        self.exchange.request(11, "start")
        self.bridge.wake.set()
        await self.exchange.receive()
        reply = (await self.exchange.receive())["replies"][0]
        self.assertEqual(reply["id"], 11)
        self.assertEqual(reply["result"]["files"], [])
        self.assertIsNone(reply["result"]["document"])

    async def test_webkit_failure_retries_a_reply_without_repeating_the_command(self):
        self.exchange.request(4, "create", name="new.py", source="pass")
        attempts = 0

        async def flaky(javascript):
            nonlocal attempts
            attempts += 1
            if attempts == 2:
                raise RuntimeError("The view is changing lifecycle state")
            return await self.exchange.evaluate(javascript)

        self.serve(flaky)
        await self.exchange.receive()
        reply = (await self.exchange.receive())["replies"][0]
        self.assertEqual(reply["id"], 4)
        self.assertEqual(reply["result"]["document"]["name"], "new.py")
        self.assertEqual(len(list(self.app.files.root.glob("new*.py"))), 1)

    async def test_interactive_worker_events_cross_the_async_transport_once(self):
        self.exchange.request(1, "submit", source="print('Hello', input('Name? '))")
        self.serve(idle_seconds=0.1)
        replies, events = [], []
        async with asyncio.timeout(4):
            while not events or events[-1]["type"] != "done":
                packet = await self.exchange.receive()
                replies.extend(packet["replies"])
                events.extend(packet["events"])
                if any(event["type"] == "input" for event in packet["events"]):
                    self.exchange.request(2, "reply", text="Zoë")
                    self.bridge.wake.set()
        self.assertEqual(replies, [{"id": 1, "result": None}, {"id": 2, "result": None}])
        self.assertEqual(sum(event["type"] == "input" for event in events), 1)
        self.assertEqual(sum(event["type"] == "done" for event in events), 1)
        self.assertTrue(events[-1]["ok"], events)
        text = "".join(event["text"] for event in events if event["type"] == "stdout")
        self.assertEqual(text, "Name? Hello Zoë\n")
        self.assertFalse(self.app.kernel.busy)

    async def test_invalid_view_reply_cannot_acknowledge_events(self):
        packet = {"events": [{"type": "stdout", "text": "Hi"}], "replies": []}
        with unittest.mock.patch.object(self.app, "respond", return_value=packet):
            await self.bridge.tick(self.exchange.evaluate)
        await self.exchange.receive()
        self.assertEqual(self.bridge.outgoing["batch"], 1)
        for malformed in ("!", "null", "{}", 1):
            with self.subTest(malformed=malformed):

                async def invalid(javascript, result=malformed):
                    return result

                self.assertFalse(await self.bridge.tick(invalid))
                self.assertIs(self.bridge.outgoing, packet)
        await self.bridge.tick(self.exchange.evaluate)
        self.assertEqual(await self.exchange.receive(), packet)
        self.assertEqual(self.bridge.outgoing, {"events": [], "replies": []})
