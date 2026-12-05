"""Build a read-only ingredient vocabulary snapshot from FoodSafetyKorea C002."""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import csv
from datetime import datetime, timezone
from functools import lru_cache
import gzip
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unicodedata


if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.ocr.ingredient_names import split_materials

_PLAIN_NAME = re.compile(r"[가-힣A-Za-z0-9]+(?:[ +·.ㆍ/\-][가-힣A-Za-z0-9]+)*")
_NAME_LETTER = re.compile(r"[가-힣a-z]")
_KEEP = re.compile(r"[^가-힣a-z0-9]")
_FUZZY_NAME = re.compile(r"[가-힣]{4,32}")
_QUALIFIER = re.compile(
    r"(?:(?:원산지)?\s*[:：]\s*)?"
    r"(?:[0-9]+(?:[.,][0-9]+)?\s*(?:%|ppm|mg|kg|g|mL)"
    r"|(?:국내|국|외국|수입|미국|중국|일본|호주|뉴질랜드|캐나다|유럽|베트남|태국"
    r"|필리핀|인도네시아|말레이시아|브라질|칠레|스페인|이탈리아|프랑스|독일"
    r"|인도|러시아|튀르키예|터키|아르헨티나)산)",
    re.IGNORECASE,
)
_SUFFIX = re.compile(r"(?P<head>[^()\[\]{}]+?)\s*(?:\((?P<par>[^()]+)\)|\[(?P<br>[^\[\]]+)\]|\{(?P<brace>[^{}]+)\})")


class HashingReader:
    """Hash compressed source bytes as the gzip stream reads them."""

    def __init__(self, stream: io.BufferedReader) -> None:
        self.stream = stream
        self.length = 0
        self.hash = sha256()

    def read(self, size: int = -1) -> bytes:
        data = self.stream.read(size)
        self.hash.update(data)
        self.length += len(data)
        return data


@lru_cache(maxsize=65536)
def lexical_term(text: str) -> tuple[str, str] | None:
    """Recognize a plain name or a name with an explicit terminal qualifier."""
    normalized = unicodedata.normalize("NFKC", text)
    display = text
    if not _PLAIN_NAME.fullmatch(normalized):
        suffix = _SUFFIX.fullmatch(normalized)
        if suffix is None:
            return None
        qualifier = suffix["par"] or suffix["br"] or suffix["brace"]
        head = suffix["head"].rstrip()
        if not _QUALIFIER.fullmatch(qualifier.strip()) or not _PLAIN_NAME.fullmatch(head):
            return None
        # Strip the suffix in the original display form as well. Do not use
        # normalized indices, since NFKC may expand an individual character.
        display = re.split(r"[([{（［｛]", text, maxsplit=1)[0].rstrip()
        normalized = head
    key = _KEEP.sub("", normalized.casefold())
    if not key or len(key) > 64 or not _NAME_LETTER.search(key):
        return None
    return key, display


def read_vocabulary(source: Path) -> tuple[dict, Counter[str], dict, dict]:
    counts: Counter[str] = Counter()
    forms: dict[str, Counter[str]] = {}
    evidence: dict[tuple[str, str], tuple[str, str]] = {}
    statistics: Counter[str] = Counter()
    seen_reports: set[str] = set()
    initial = source.stat()
    with source.open("rb") as compressed:
        reader = HashingReader(compressed)
        with gzip.GzipFile(fileobj=reader, mode="rb") as decoded:
            with io.TextIOWrapper(decoded, encoding="utf-8-sig", newline="") as text:
                rows = csv.DictReader(text, strict=True)
                required = {"PRDLST_REPORT_NO", "RAWMTRL_NM"}
                if not required <= set(rows.fieldnames or ()):
                    raise ValueError(f"C002 CSV must contain {sorted(required)}")
                for row in rows:
                    statistics["source_rows"] += 1
                    if None in row or any(row[name] is None for name in required):
                        statistics["skipped_rows_malformed_columns"] += 1
                        continue
                    report = row["PRDLST_REPORT_NO"].strip()
                    if not report:
                        statistics["skipped_rows_missing_report_number"] += 1
                        continue
                    if report in seen_reports:
                        raise ValueError(f"Duplicate product identifier in C002 source: {report}")
                    seen_reports.add(report)
                    material_text = row["RAWMTRL_NM"]
                    if not material_text.strip():
                        statistics["skipped_rows_empty_materials"] += 1
                        continue
                    entries = split_materials(material_text)
                    if entries is None:
                        statistics["skipped_rows_unbalanced_delimiters"] += 1
                        continue
                    product_terms: dict[str, tuple[str, str]] = {}
                    for entry in entries:
                        original = entry.strip()
                        parsed = lexical_term(original)
                        if parsed is None:
                            statistics["excluded_nonlexical_entries"] += 1
                            continue
                        key, display = parsed
                        product_terms.setdefault(key, (display, original))
                    if not product_terms:
                        statistics["rows_without_usable_terms"] += 1
                        continue
                    statistics["rows_with_usable_terms"] += 1
                    for key, (display, original) in product_terms.items():
                        counts[key] += 1
                        aliases = forms.get(key)
                        if aliases is None:
                            forms[key] = aliases = Counter()
                        aliases[display] += 1
                        evidence.setdefault((key, display), (report, original))
    latest = source.stat()
    if (latest.st_size, latest.st_mtime_ns) != (initial.st_size, initial.st_mtime_ns):
        raise RuntimeError("C002 source changed during extraction")
    if reader.length != initial.st_size:
        raise RuntimeError("The compressed source was not read completely")
    source_metadata = {
        "path": str(source.resolve()),
        "sha256": reader.hash.hexdigest(),
        "size_bytes": initial.st_size,
        "modified_utc": datetime.fromtimestamp(initial.st_mtime, timezone.utc).isoformat(),
        "encoding": "utf-8-sig",
    }
    return source_metadata, counts, forms, {"statistics": dict(statistics), "evidence": evidence}


def deletion_signatures(key: str) -> set[str]:
    if _FUZZY_NAME.fullmatch(key) is None:
        return set()
    return {key[:index] + key[index + 1:] for index in range(len(key))}


def build(source: Path, output: Path) -> dict:
    """Create a verified snapshot in a new directory and return its manifest."""
    output = output.resolve()
    if output.exists():
        raise FileExistsError(f"Vocabulary output already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    metadata, counts, forms, extras = read_vocabulary(source)
    representative = extras["evidence"]
    with TemporaryDirectory(prefix=".c002-vocabulary-", dir=output.parent) as staging_parent:
        staging = Path(staging_parent) / "snapshot"
        staging.mkdir()
        db_path = staging / "ingredients.sqlite3"
        with closing(sqlite3.connect(db_path)) as conn:
            conn.executescript(
                """
                PRAGMA user_version = 1;
                PRAGMA foreign_keys = ON;
                CREATE TABLE terms (
                    term_key TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    product_count INTEGER NOT NULL CHECK (product_count > 0)
                ) WITHOUT ROWID;
                CREATE TABLE term_variants (
                    signature TEXT NOT NULL,
                    term_key TEXT NOT NULL REFERENCES terms(term_key),
                    PRIMARY KEY (signature, term_key)
                ) WITHOUT ROWID;
                CREATE TABLE term_examples (
                    term_key TEXT PRIMARY KEY REFERENCES terms(term_key),
                    report_number TEXT NOT NULL,
                    raw_ingredient_entry TEXT NOT NULL
                ) WITHOUT ROWID;
                """
            )
            keys = sorted(counts)
            names = {key: min(forms[key], key=lambda name: (-forms[key][name], name)) for key in keys}
            conn.executemany("INSERT INTO terms VALUES (?, ?, ?)",
                             ((key, names[key], counts[key]) for key in keys))
            conn.executemany("INSERT INTO term_examples VALUES (?, ?, ?)",
                             ((key, *representative[key, names[key]]) for key in keys))
            signatures = sorted((signature, key) for key in keys for signature in deletion_signatures(key))
            conn.executemany("INSERT INTO term_variants VALUES (?, ?)", signatures)
            conn.commit()
            if conn.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise RuntimeError("Vocabulary SQLite integrity check failed")
            if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise RuntimeError("Vocabulary contains an orphaned signature or example")
            if conn.execute("SELECT count(*) FROM terms").fetchone() != (len(counts),):
                raise RuntimeError("Term count changed during snapshot build")
        manifest = {
            "schema_version": 1,
            "source": metadata,
            "generated_utc": datetime.now(timezone.utc).isoformat(),
            "extraction": {
                "term_key": "NFKC; casefold; keep only Korean syllables and ASCII letters and digits",
                "boundaries": "Top-level commas with strictly balanced parentheses, square brackets, and braces",
                "qualifiers": "Strip only one unambiguous terminal origin or numeric quantity qualifier",
                "product_frequency": "Count a term once per source product report number",
                "term_signatures": "One-syllable deletion signatures for Hangul-only keys of length 4-32",
            },
            "statistics": {**extras["statistics"], "terms": len(counts), "term_variants": len(signatures)},
            "database": {"file": "ingredients.sqlite3", "bytes": db_path.stat().st_size, "integrity_check": "ok"},
        }
        with (staging / "manifest.json").open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(manifest, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        staging.rename(output)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Gzip-compressed C002 CSV (C002.csv.gz)")
    parser.add_argument("output", type=Path, help="A new destination directory for the snapshot")
    args = parser.parse_args()
    manifest = build(args.source, args.output)
    print(json.dumps(manifest["statistics"], ensure_ascii=False))


if __name__ == "__main__":
    main()
