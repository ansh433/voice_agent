#!/usr/bin/env python3
"""Measure spoken reply lengths from a Langfuse CSV export."""

import argparse
import csv
import json
import re
from pathlib import Path
from statistics import mean
from typing import Any

WORD_PATTERN = re.compile(r"\b[\w\u0900-\u097f]+(?:['\u2019][\w\u0900-\u097f]+)?\b", re.UNICODE)
PARENTHETICAL_PATTERN = re.compile(r"\([^()\n]*\)")


def _text_values(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [text for item in value for text in _text_values(item)]
    if isinstance(value, dict):
        if value.get("type") == "text" and isinstance(value.get("content"), str):
            return [value["content"]]
        return [text for item in value.values() for text in _text_values(item)]
    return []


def _reply_text(output: str) -> str:
    try:
        parsed = json.loads(output)
    except json.JSONDecodeError:
        return output
    return " ".join(_text_values(parsed))


def _word_count(text: str) -> int:
    return len(WORD_PATTERN.findall(text))


def measure_export(path: Path) -> dict[str, object]:
    counts: list[int] = []
    parenthetical_count = 0
    with path.open(newline="", encoding="utf-8") as source:
        for row in csv.DictReader(source):
            if row.get("name") != "llm_node":
                continue
            text = _reply_text(row.get("output", ""))
            if not text:
                continue
            counts.append(_word_count(text))
            parenthetical_count += len(PARENTHETICAL_PATTERN.findall(text))

    return {
        "source": str(path),
        "reply_count": len(counts),
        "words_per_reply": counts,
        "total_words": sum(counts),
        "average_words_per_reply": round(mean(counts), 2) if counts else 0,
        "max_words_per_reply": max(counts, default=0),
        "parenthetical_count": parenthetical_count,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("export", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = measure_export(args.export)
    rendered = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output is None:
        print(rendered, end="")
    else:
        args.output.write_text(rendered, encoding="utf-8")


if __name__ == "__main__":
    main()
