"""Persist small, validated settings outside the shared Documents directory."""

import json
from pathlib import Path
from tempfile import NamedTemporaryFile

DEFAULTS = {"theme": "system", "font": 16, "wrap": True, "suggest": True}


def validate(settings: dict) -> dict:
    if (
        not isinstance(settings, dict)
        or settings.keys() != DEFAULTS.keys()
        or settings["theme"] not in ("system", "light", "dark")
        or type(settings["font"]) is not int
        or not 12 <= settings["font"] <= 24
        or type(settings["wrap"]) is not bool
        or type(settings["suggest"]) is not bool
    ):
        raise ValueError("Invalid editor preferences.")
    return settings.copy()


class Preferences:
    def __init__(self, directory: Path):
        directory = directory.absolute()
        self.path = directory / "settings.json"
        self.last = None
        self.settings = DEFAULTS.copy()
        try:
            directory.mkdir(parents=True, exist_ok=True)
            if not self.path.is_file():
                return
            state = json.loads(self.path.read_text("utf-8"))
            self.settings = validate(state["settings"])
            if isinstance(state.get("last"), str):
                self.last = state["last"]
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def write(self, name: str | None, settings: dict) -> None:
        settings = validate(settings)
        content = json.dumps({"last": name, "settings": settings})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.path.parent, delete_on_close=False) as handle:
            temp = Path(handle.name)
            handle.write(content.encode())
            handle.close()
            temp.replace(self.path)
        self.settings = settings
        self.last = name
