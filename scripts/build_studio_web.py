"""Copy the framework-free Studio source into installed service resources."""

import argparse
from pathlib import Path
import shutil


def build(*, check=False):
    root = Path(__file__).resolve().parents[1]
    source = root / "studio-web"
    destination = root / "src/agent_harness/studio/static"
    expected = {p.relative_to(source): p.read_bytes() for p in source.rglob("*")
                if p.is_file() and (p.name in {"index.html", "styles.css"} or p.relative_to(source).parts[0] == "src")}
    actual = {p.relative_to(destination) for p in destination.rglob("*") if p.is_file()}
    stale = [str(path) for path, data in expected.items() if not (destination / path).is_file() or (destination / path).read_bytes() != data]
    if check:
        if stale or actual - expected.keys():
            raise ValueError("Studio web resources are stale: " + ", ".join(stale))
    else:
        for path in actual - expected.keys():
            (destination / path).unlink()
        for path, data in expected.items():
            (destination / path).parent.mkdir(parents=True, exist_ok=True)
            (destination / path).write_bytes(data)
    return len(expected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    print(f"{'Checked' if args.check else 'Built'} {build(check=args.check)} Studio web resources")
