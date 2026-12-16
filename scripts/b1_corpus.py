"""Generate an exact, unordered surface-form index from two audited Goethe B1 PDFs."""

from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import argparse
import json
import re
import subprocess
import sys
import unicodedata
import xml.etree.ElementTree as ET


BASE = "https://www.goethe.de/pro/relaunch/prf/materialien/B1/"
DESTINATION = Path(__file__).resolve().parents[1] / "deutsch_studio" / "b1_counts.json"
_NS = "{http://www.w3.org/1999/xhtml}"
_BAD_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_LETTER = r"[^\W\d_]"
_FORM = re.compile(r"(?<!\w)[^\W_]+(?:[-’‘'][^\W_]+)*(?!\w)")
_WRAP = re.compile(rf"({_LETTER}{{2,}})-\s*\n\s*({_LETTER}+)")
_LINK = re.compile(r"(?i:(?:https?://|www\.))\S+|\S+@\S+|\b[\w-]+(?:\.[\w-]+)*\.\s*(?:at|ch|com|de|net|org)\b")
_LIGATURES = str.maketrans(dict(zip("ﬀﬁﬂﬃﬄﬅﬆ", ("ff", "fi", "fl", "ffi", "ffl", "st", "st"))))
# These are orthographic hyphens at wraps. Other audited hyphens are discretionary.
_KEEP_HYPHEN = {
    ("Bio", "Gasanlage"), ("HGB", "Versicherung"),
}
# Large first letters sometimes occupy a separate PDF text run.
_DROP_CAP = {(0, 11, 7): ("M", "it"), (1, 10, 8): ("D", "ie"), (1, 11, 7): ("I", "n")}


@dataclass(frozen=True)
class Piece:
    block: int
    skip: int = 0
    side: int = 0  # For a single overlapping two-column block. -1 left, +1 right.
    left_edge: float = 0  # Exclude printed speaker labels before this x coordinate.


@dataclass(frozen=True)
class Source:
    title: str
    filename: str
    checksum: str
    page_count: int
    reading: dict
    listening: dict


SOURCES = (
    Source("Goethe-Zertifikat B1 Modellsatz Erwachsene", "b1_modellsatz_erwachsene.pdf",
           "9eed7caad7c61a8ab5fb6fb1e129275ab4965002f2c4ec1e3276f8082b0b0f42", 52,
           {
               8: ((10,), (11,), (12,), (14,)),
               10: ((8,), (10, 9)),
               11: ((10,), (7, 9, 8)),
               12: ((8,), (11,), (13,), (15,), (17,), (19,), (21,), (23,), (29,), (31,)),
               13: ((7,), (8,), (9, 15), (14,), (16,), (18, 17), (20, 22)),
               14: ((37, 39), (40, 41), (42, 43), (44, 50), (45, 46), (48,), (51, 52)),
               15: ((29,), (31,)),
           },
           {
               34: tuple((Piece(block, skip),) for block, skip in ((9, 3), (12, 3), (8, 2), (10, 2), (13, 2))),
               35: ((9,),),
               36: ((17, 27),),
               37: ((Piece(8, left_edge=89), Piece(11, left_edge=358)),),
           }),
    Source("Goethe-Zertifikat B1 Übungssatz Erwachsene", "B1_Uebungssatz_Erwachsene.pdf",
           "db5644128ddf3c5d4926f2b50883db73f2aae7a9f8050e02271fe46d2d527cc0", 49,
           {
               8: ((9,), (10,), (11,), (12,)),
               10: ((11,), (Piece(8, side=-1), 10, 13, Piece(8, side=1), 9, 12)),
               11: ((10,), (7, 9, 8)),
               12: ((8,), (12,), (14,), (16,), (18,), (20,), (22,), (24,), (26, 28, 32), (29, 30, 31, 36, 37)),
               13: ((7, 8, 11, 12), (6, 10, 13), (14, 16), (19, 20, 22), (17, 24, 28, 30),
                    (23, 25, 27, 29), (31, 34, 37, 38)),
               14: ((37,), (38, 42), (39, 40), (43,), (44, 48), (45,), (46, 49)),
               15: ((29,), (30,), (31,), (32,), (33,)),
           },
           {
               35: tuple((Piece(block, skip),) for block, skip in ((9, 3), (11, 3), (8, 2), (10, 3), (12, 3))),
               36: ((8, 9, 10, 11, 12, 13),),
               37: ((Piece(8, left_edge=117), Piece(9, left_edge=336)),),
               38: ((Piece(8, left_edge=78), Piece(10, left_edge=343)),),
           }),
)


def _glyphs(text):
    return unicodedata.normalize("NFC", text.translate(_LIGATURES)).replace("\u00ad", "")


def _line(words, drop_cap):
    content = []
    right = None
    for word in words:
        value = _glyphs(word.text or "")
        if not value:
            continue
        left = float(word.attrib["xMin"])
        if content and (content[-1], value) == drop_cap:
            content[-1] += value
        elif right is not None and -0.5 <= left - right <= 0.5:
            content[-1] += value
        else:
            content.append(value)
        right = float(word.attrib["xMax"])
    return " ".join(content)


def _region(blocks, region, source_index, page):
    for piece in region:
        if isinstance(piece, int):
            piece = Piece(piece)
        block = blocks[piece.block - 1]
        cap = _DROP_CAP.get((source_index, page, piece.block))
        for line in block.findall(f"{_NS}line")[piece.skip:]:
            words = []
            for word in line.findall(f"{_NS}word"):
                x = float(word.attrib["xMin"])
                if x < piece.left_edge or piece.side == -1 and x >= 305 or piece.side == 1 and x < 305:
                    continue
                words.append(word)
            if words:
                yield _line(words, cap)


def _unpack_wrap(match):
    left, right = match.groups()
    hyphen = "-" if (left, right) in _KEEP_HYPHEN else ""
    return f"{left}{hyphen}{right}"


def forms(lines):
    """Count NFC surface forms without preserving token order in the result."""
    text = "\n".join(_glyphs(line) for line in lines)
    text = _WRAP.sub(_unpack_wrap, text)
    text = _LINK.sub(" ", text)
    return Counter(form for form in _FORM.findall(text)
                   if len(form) > 1 and not any(char.isdigit() for char in form))


def _extract(pdf, source, source_index):
    checksum = sha256(pdf.read_bytes()).hexdigest()
    if checksum != source.checksum:
        raise ValueError(f"{pdf.name} 的 SHA-256 与已核对的官方版本不符")
    extracted = subprocess.run(
        ["pdftotext", "-bbox-layout", "-enc", "UTF-8", str(pdf), "-"],
        capture_output=True, check=True, text=True, encoding="utf-8",
    ).stdout
    pages = ET.fromstring(_BAD_XML.sub("", extracted)).findall(f".//{_NS}page")
    if len(pages) != source.page_count:
        raise ValueError(f"{pdf.name} 的 PDF 页数与已核对的版本不符")
    counts = Counter()
    subtotals = {}
    for section, selections in (("reading", source.reading), ("listening", source.listening)):
        section_count = Counter()
        for page, regions in selections.items():
            blocks = pages[page - 1].findall(f".//{_NS}block")
            for region in regions:
                section_count.update(forms(_region(blocks, region, source_index, page)))
        counts.update(section_count)
        subtotals[f"{section}_tokens"] = section_count.total()
    info = {
        "title": source.title,
        "url": BASE + source.filename,
        "sha256": source.checksum,
        "pdf_pages": source.page_count,
        "reading_pages": list(source.reading),
        "listening_pages": list(source.listening),
        **subtotals,
        "tokens": counts.total(),
        "distinct_forms": len(counts),
    }
    return info, counts


def build(first, second):
    extracted = [_extract(path, source, index)
                 for index, (path, source) in enumerate(zip((first, second), SOURCES))]
    all_forms = sorted(set().union(*(counts for _, counts in extracted)))
    return {
        "sources": [info for info, _ in extracted],
        "counts": {form: [counts[form] for _, counts in extracted] for form in all_forms},
    }


def serialize(result):
    source_metadata = json.dumps(result["sources"], ensure_ascii=False, indent=2)
    records = ",\n".join(
        f"    {json.dumps(word, ensure_ascii=False)}: {json.dumps(counts)}"
        for word, counts in result["counts"].items()
    )
    return '{\n  "sources": ' + source_metadata.replace("\n", "\n  ") + ',\n  "counts": {\n' + records + "\n  }\n}\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("modell", type=Path, help="官方成人 Modellsatz PDF")
    parser.add_argument("uebung", type=Path, help="官方成人 Übungssatz PDF")
    parser.add_argument("--output", type=Path, default=DESTINATION)
    parser.add_argument("--check", action="store_true", help="核对已有 JSON，保持文件原样")
    args = parser.parse_args(argv)
    try:
        result = serialize(build(args.modell, args.uebung))
        if args.check:
            if args.output.read_text(encoding="utf-8") != result:
                raise ValueError("词形计数文件与重新提取的结果不符")
        else:
            args.output.write_text(result, encoding="utf-8")
    except (OSError, ValueError, subprocess.SubprocessError, ET.ParseError, IndexError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
