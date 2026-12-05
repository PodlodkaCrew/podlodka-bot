"""Export the public catalog fields needed by a separately deployed bot."""

import argparse
import json
import os
import tempfile
from pathlib import Path


def export(source: Path, destination: Path) -> int:
    if source.resolve() == destination.resolve():
        raise ValueError("Choose a separate output file for the bot catalog.")
    archive = json.loads(source.read_text(encoding="utf-8"))
    episodes = {
        number: {
            "number": row["number"],
            "title": row["title"],
            "url": row.get("url"),
            "notebook_sources": [{"id": ref["id"]} for ref in row["notebook_sources"]],
        }
        for number, row in archive["episodes"].items()
        if row.get("notebook_sources")
    }
    if not episodes:
        raise ValueError("The catalog has no indexed episodes.")
    projection = {"notebook": {"url": archive["notebook"]["url"]}, "episodes": episodes}
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, mode="w", encoding="utf-8", delete=False) as fp:
        temp = Path(fp.name)
        try:
            json.dump(projection, fp, ensure_ascii=False)
            fp.write("\n")
            fp.flush()
            os.fchmod(fp.fileno(), 0o644)
            temp.replace(destination)
        finally:
            temp.unlink(missing_ok=True)
    return len(episodes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    print(f"Exported {export(args.source, args.destination)} indexed episodes.")
