"""Build a reproducible Anki add-on archive from the current checkout."""
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


def build(root):
    source = root / "deutsch_studio"
    manifest = source / "manifest.json"
    version = json.loads(manifest.read_text(encoding="utf-8"))["human_version"]
    output = root / "dist" / f"Deutsch-Studio-{version}.ankiaddon"
    output.parent.mkdir(exist_ok=True)
    files = sorted([*source.glob("*.py"), manifest, source / "b1_counts.json"])
    with ZipFile(output, "w") as archive:
        for file in files:
            archive.writestr(ZipInfo(file.name), file.read_bytes(), compress_type=ZIP_DEFLATED)
    with ZipFile(output) as archive:
        if archive.testzip() or set(archive.namelist()) != {file.name for file in files}:
            raise RuntimeError("Invalid Anki add-on archive")
    return output


if __name__ == "__main__":
    print(build(Path(__file__).resolve().parents[1]))
