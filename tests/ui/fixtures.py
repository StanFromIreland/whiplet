"""Temporary documents for browser tests that start with an open script."""

from pathlib import Path


def create_scripts(directory: Path):
    directory.mkdir()
    (directory / "birds.py").write_text(
        """# Counts
sightings = {
    "Swift": 7,
    "Robin": 16,
}

total = sum(sightings.values())

print(total, "birds in all")
""",
        encoding="utf-8",
    )
    (directory / "guess.py").touch()
    (directory / "waves.py").touch()
