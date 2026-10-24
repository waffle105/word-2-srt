"""Build estimated SRT from reviewed segments; extract DOCX; clean cue endings."""

import argparse
import json
import math
import re
import unicodedata
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET


PAIRS = {"”": "“", "’": "‘", "》": "《", "〉": "〈", "」": "「",
         "』": "『", "）": "（", ")": "(", "]": "[", "】": "【", "｝": "｛", "}": "{"}
STAMP = r"\d{2,}:\d{2}:\d{2},\d{3}"
TIMING = re.compile(rf"^({STAMP}) --> ({STAMP})$")


def read_text(path):
    return Path(path).read_text(encoding="utf-8-sig")


def write_text(path, text):
    Path(path).write_bytes(text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8-sig"))


def strip_end(text):
    text = text.rstrip()
    while text and unicodedata.category(text[-1]).startswith("P"):
        last = text[-1]
        # Preserve paired typography while stripping sentence punctuation after it.
        if last in PAIRS and PAIRS[last] in text[:-1]:
            break
        if last in ('"', "'") and text.count(last) % 2 == 0:
            break
        text = text[:-1].rstrip()
    return text


def timestamp(ms):
    seconds, millis = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def milliseconds(value):
    hours, minutes, tail = value.split(":")
    seconds, millis = tail.split(",")
    if int(minutes) >= 60 or int(seconds) >= 60:
        raise ValueError(f"Invalid timestamp: {value}")
    return ((int(hours) * 60 + int(minutes)) * 60 + int(seconds)) * 1000 + int(millis)


def parse_srt(text):
    blocks = re.split(r"\n[ \t]*\n", text.replace("\r\n", "\n").strip())
    cues = []
    previous_end = 0
    for expected, block in enumerate(blocks, 1):
        lines = block.splitlines()
        if len(lines) < 3 or lines[0] != str(expected):
            raise ValueError(f"Invalid or missing cue {expected}")
        match = TIMING.fullmatch(lines[1])
        if not match:
            raise ValueError(f"Invalid timing in cue {expected}")
        start, end = map(milliseconds, match.groups())
        if start < previous_end or end <= start or not "".join(lines[2:]).strip():
            raise ValueError(f"Empty, overlapping, or invalid cue {expected}")
        previous_end = end
        cues.append((lines[0], lines[1], lines[2:]))
    return cues


def serialize(cues):
    return "\n\n".join("\n".join([number, timing, *lines]) for number, timing, lines in cues) + "\n\n"


def report(path, cues):
    print(json.dumps({"path": str(Path(path).resolve()), "cues": len(cues),
                      "end": cues[-1][1].split(" --> ")[1]}, ensure_ascii=False))


def extract(args):
    path = Path(args.input)
    if path.suffix.lower() == ".docx":
        with zipfile.ZipFile(path) as archive:
            root = ET.fromstring(archive.read("word/document.xml"))
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        body = root.find("w:body", ns)
        if body is None:
            raise ValueError("DOCX has no document body")
        paragraphs = []
        for paragraph in body.iter(f"{{{ns['w']}}}p"):
            parts = []
            for node in paragraph.iter():
                if node.tag == f"{{{ns['w']}}}t":
                    parts.append(node.text or "")
                elif node.tag in (f"{{{ns['w']}}}tab", f"{{{ns['w']}}}br"):
                    parts.append(" ")
            if "".join(parts).strip():
                paragraphs.append("".join(parts))
        result = "\n".join(paragraphs)
    elif path.suffix.lower() in (".txt", ".md"):
        result = read_text(path)
    else:
        raise ValueError("Use DOCX or UTF-8 text; legacy DOC needs conversion first")
    if not result.strip():
        raise ValueError("No narration text extracted")
    write_text(args.output, result + "\n")
    print(json.dumps({"path": str(Path(args.output).resolve()), "characters": len(result)}, ensure_ascii=False))


def build(args):
    if not math.isfinite(args.cps) or args.cps <= 0 or args.gap_ms < 0:
        raise ValueError("cps must be positive and finite; gap-ms must be nonnegative")
    segments = [line.strip() for line in read_text(args.input).splitlines() if line.strip()]
    if not segments:
        raise ValueError("No segments supplied")
    if args.source:
        compact = lambda value: re.sub(r"\s+", "", value)
        if compact(read_text(args.source)) != compact("".join(segments)):
            raise ValueError("Segments differ from source: review missing/changed text before building")
    cues = []
    cursor = 0
    for number, segment in enumerate(segments, 1):
        spoken_count = sum(char.isalnum() for char in segment)
        tail = segment.rstrip('”’》〉」』）)]】｝}"\'')
        pause = 450 if tail.endswith(tuple("。？！.!?")) else 300 if tail.endswith(tuple("：；:;")) else 200 if tail.endswith(tuple("，、,")) else 80
        duration = max(1500, round((spoken_count / args.cps * 1000 + pause) / 10) * 10)
        rendered = segment if args.keep_end_punctuation else strip_end(segment)
        if not rendered or not spoken_count:
            raise ValueError(f"Cue {number} has no spoken text")
        cues.append((str(number), f"{timestamp(cursor)} --> {timestamp(cursor + duration)}", [rendered]))
        cursor += duration + args.gap_ms
    result = serialize(cues)
    parse_srt(result)
    write_text(args.output, result)
    report(args.output, parse_srt(read_text(args.output)))


def clean(args):
    cues = parse_srt(read_text(args.input))
    updated = []
    for number, timing, lines in cues:
        lines = list(lines)
        lines[-1] = strip_end(lines[-1])
        if not lines[-1]:
            raise ValueError(f"Cleaning cue {number} would leave an empty final line")
        updated.append((number, timing, lines))
    result = serialize(updated)
    parse_srt(result)
    output = args.output or args.input
    write_text(output, result)
    checked = parse_srt(read_text(output))
    if [(c[0], c[1]) for c in checked] != [(c[0], c[1]) for c in cues]:
        raise ValueError("Cue numbering or timing changed")
    report(output, checked)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("extract", help="Read DOCX body or UTF-8 text")
    command.add_argument("input")
    command.add_argument("--output", required=True)
    command.set_defaults(run=extract)
    command = commands.add_parser("build", help="Build estimated SRT from one reviewed segment per line")
    command.add_argument("input")
    command.add_argument("--source", help="Original narration, for lossless segmentation verification")
    command.add_argument("--output", required=True)
    command.add_argument("--cps", type=float, default=4.2)
    command.add_argument("--gap-ms", type=int, default=100)
    command.add_argument("--keep-end-punctuation", action="store_true")
    command.set_defaults(run=build)
    command = commands.add_parser("clean", help="Remove cue-final punctuation and preserve timings")
    command.add_argument("input")
    command.add_argument("--output")
    command.set_defaults(run=clean)
    args = parser.parse_args()
    try:
        args.run(args)
    except (ValueError, OSError, zipfile.BadZipFile, KeyError, ET.ParseError) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
