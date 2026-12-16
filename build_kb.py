#!/usr/bin/env python3
"""
Single Source of Truth build & validation script for
116 年警特三等《刑法與刑事訴訟法》互動式備考資料庫.

Usage:
    python3 build_kb.py --validate
    python3 build_kb.py --build-sqlite
    python3 build_kb.py --sync-html
    python3 build_kb.py --all
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
JSON_PATH = ROOT / "criminal_law_kb.json"
SQLITE_PATH = ROOT / "criminal_law_kb.sqlite"
HTML_PATH = ROOT / "index.html"


def load_kb(path: Path = JSON_PATH) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"KB JSON not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def validate_kb(kb: dict[str, Any]) -> list[str]:
    """Validate JSON schema, ID uniqueness, cross-references, bidirectional symmetry, tables, quizzes, and meta.counts."""
    errors: list[str] = []

    required_top = ["meta", "cards", "rulings", "exams", "flashcards", "quizzes", "tables", "mock_essays"]
    for key in required_top:
        if key not in kb:
            errors.append(f"Missing top-level key: {key}")
    if errors:
        return errors

    # 1. Meta & counts check
    meta = kb["meta"]
    for mk in ["title", "version", "law_cutoff", "generated_at", "sources", "counts"]:
        if mk not in meta or not meta[mk]:
            errors.append(f"meta.{mk} is missing or empty")

    counts = meta.get("counts", {})
    for col in ["cards", "rulings", "exams", "flashcards", "quizzes", "tables", "mock_essays"]:
        actual = len(kb[col])
        recorded = counts.get(col)
        if recorded != actual:
            errors.append(f"meta.counts.{col} mismatch: recorded={recorded}, actual={actual}")

    # 2. ID uniqueness & required fields
    id_sets: dict[str, set[str]] = {}
    schemas: dict[str, tuple[list[str], list[str]]] = {
        # (non-empty str fields, list fields)
        "cards": (
            ["id", "subject", "chapter", "title", "priority", "source", "summary", "practice", "doctrine", "exam_tip"],
            ["articles", "tags", "citations", "related_exams", "related_cards"],
        ),
        "rulings": (
            ["id", "title", "category", "subject", "topic", "holding", "exam_tip"],
            ["related_cards"],
        ),
        "exams": (
            ["id", "year", "source", "subject", "title", "summary", "analysis"],
            ["related_cards"],
        ),
        "flashcards": (
            ["id", "tag", "q", "a", "card"],
            [],
        ),
        "quizzes": (
            ["id", "topic", "question", "explanation", "card"],
            ["options"],
        ),
        "tables": (
            ["id", "title", "subtitle"],
            ["headers", "rows"],
        ),
        "mock_essays": (
            ["id", "subject", "title", "question", "model_answer"],
            ["tags", "checklist", "related_cards"],
        ),
    }

    for col, (str_fields, list_fields) in schemas.items():
        seen: set[str] = set()
        for idx, item in enumerate(kb[col]):
            item_id = item.get("id")
            if not isinstance(item_id, str) or not item_id.strip():
                errors.append(f"{col}[{idx}] missing valid id")
                continue
            if item_id in seen:
                errors.append(f"Duplicate id in {col}: {item_id}")
            seen.add(item_id)

            for sf in str_fields:
                val = item.get(sf)
                if not isinstance(val, str) or not val.strip():
                    errors.append(f"{col}[{item_id}].{sf} must be a non-empty string")
            for lf in list_fields:
                val = item.get(lf)
                if not isinstance(val, list):
                    errors.append(f"{col}[{item_id}].{lf} must be a list")
        id_sets[col] = seen

    card_ids = id_sets["cards"]
    exam_ids = id_sets["exams"]

    # 3. Reference integrity, duplicate & self-link checks
    for c in kb["cards"]:
        cid = c["id"]
        if len(c["citations"]) == 0:
            errors.append(f"cards[{cid}].citations is empty")
        if len(c["related_cards"]) != len(set(c["related_cards"])):
            errors.append(f"cards[{cid}].related_cards contains duplicates")
        if len(c["related_exams"]) != len(set(c["related_exams"])):
            errors.append(f"cards[{cid}].related_exams contains duplicates")
        for ref in c["related_cards"]:
            if ref == cid:
                errors.append(f"cards[{cid}].related_cards self-references {cid}")
            elif ref not in card_ids:
                errors.append(f"cards[{cid}].related_cards dangling ref: {ref}")
        for ref in c["related_exams"]:
            if ref not in exam_ids:
                errors.append(f"cards[{cid}].related_exams dangling ref: {ref}")
        if "comparisons" in c:
            comps = c["comparisons"]
            if not isinstance(comps, list) or not comps:
                errors.append(f"cards[{cid}].comparisons must be a non-empty list")
            else:
                for idx, cp in enumerate(comps):
                    if not isinstance(cp, dict):
                        errors.append(f"cards[{cid}].comparisons[{idx}] must be an object")
                        continue
                    ctype = cp.get("type")
                    if ctype not in ("clash", "practice_only", "doctrine_only"):
                        errors.append(f"cards[{cid}].comparisons[{idx}].type invalid: {ctype}")
                    if not isinstance(cp.get("issue"), str) or not cp["issue"].strip():
                        errors.append(f"cards[{cid}].comparisons[{idx}].issue missing")
                    pr = cp.get("practice", "")
                    dc = cp.get("doctrine", "")
                    if not isinstance(pr, str) or not isinstance(dc, str):
                        errors.append(f"cards[{cid}].comparisons[{idx}] practice/doctrine must be str")
                    elif ctype == "clash" and (not pr.strip() or not dc.strip()):
                        errors.append(f"cards[{cid}].comparisons[{idx}] clash requires both practice & doctrine")
                    elif ctype == "practice_only" and (not pr.strip() or dc.strip()):
                        errors.append(f"cards[{cid}].comparisons[{idx}] practice_only mismatch")
                    elif ctype == "doctrine_only" and (pr.strip() or not dc.strip()):
                        errors.append(f"cards[{cid}].comparisons[{idx}] doctrine_only mismatch")

    for r in kb["rulings"]:
        rid = r["id"]
        if len(r["related_cards"]) != len(set(r["related_cards"])):
            errors.append(f"rulings[{rid}].related_cards contains duplicates")
        for ref in r["related_cards"]:
            if ref not in card_ids:
                errors.append(f"rulings[{rid}].related_cards dangling ref: {ref}")

    for e in kb["exams"]:
        eid = e["id"]
        if len(e["related_cards"]) != len(set(e["related_cards"])):
            errors.append(f"exams[{eid}].related_cards contains duplicates")
        for ref in e["related_cards"]:
            if ref not in card_ids:
                errors.append(f"exams[{eid}].related_cards dangling ref: {ref}")
        if "checklist" in e or "points" in e or "prompt" in e:
            pts = e.get("points")
            if not isinstance(pts, int) or pts <= 0:
                errors.append(f"exams[{eid}].points must be a positive int")
            if not isinstance(e.get("prompt"), str) or not e["prompt"].strip():
                errors.append(f"exams[{eid}].prompt must be a non-empty string")
            cl = e.get("checklist", [])
            if not isinstance(cl, list) or not cl:
                errors.append(f"exams[{eid}].checklist is empty")
            else:
                wsum = 0
                for cidx, ci in enumerate(cl):
                    if not isinstance(ci, dict) or not isinstance(ci.get("point"), str) or not ci["point"].strip():
                        errors.append(f"exams[{eid}].checklist[{cidx}] missing valid point")
                    w = ci.get("weight")
                    if not isinstance(w, int) or w <= 0:
                        errors.append(f"exams[{eid}].checklist[{cidx}] invalid weight: {w}")
                    else:
                        wsum += w
                if isinstance(pts, int) and wsum != pts:
                    errors.append(f"exams[{eid}].checklist weight sum={wsum} != points={pts}")

    for fc in kb["flashcards"]:
        if fc["card"] not in card_ids:
            errors.append(f"flashcards[{fc['id']}].card dangling ref: {fc['card']}")

    for q in kb["quizzes"]:
        qid = q["id"]
        if q["card"] not in card_ids:
            errors.append(f"quizzes[{qid}].card dangling ref: {q['card']}")
        opts = q.get("options", [])
        ans = q.get("answer")
        if len(opts) < 2:
            errors.append(f"quizzes[{qid}].options must have at least 2 options")
        if not isinstance(ans, int) or isinstance(ans, bool) or not (0 <= ans < len(opts)):
            errors.append(f"quizzes[{qid}].answer out of range: {ans} (len={len(opts)})")

    for me in kb["mock_essays"]:
        mid = me["id"]
        pts = me.get("points")
        if not isinstance(pts, int) or pts <= 0:
            errors.append(f"mock_essays[{mid}].points must be a positive int")
        if len(me["related_cards"]) == 0:
            errors.append(f"mock_essays[{mid}].related_cards is empty")
        if len(me["related_cards"]) != len(set(me["related_cards"])):
            errors.append(f"mock_essays[{mid}].related_cards contains duplicates")
        for ref in me["related_cards"]:
            if ref not in card_ids:
                errors.append(f"mock_essays[{mid}].related_cards dangling ref: {ref}")
        cl = me.get("checklist", [])
        if not cl:
            errors.append(f"mock_essays[{mid}].checklist is empty")
        else:
            wsum = 0
            for cidx, ci in enumerate(cl):
                if not isinstance(ci, dict) or not isinstance(ci.get("point"), str) or not ci["point"].strip():
                    errors.append(f"mock_essays[{mid}].checklist[{cidx}] missing valid point")
                w = ci.get("weight")
                if not isinstance(w, int) or w <= 0:
                    errors.append(f"mock_essays[{mid}].checklist[{cidx}] invalid weight: {w}")
                else:
                    wsum += w
            if isinstance(pts, int) and wsum != pts:
                errors.append(f"mock_essays[{mid}].checklist weight sum={wsum} != points={pts}")

    # 4. Bidirectional symmetry: cards.related_exams <-> exams.related_cards
    card_exam_pairs = {(c["id"], eid) for c in kb["cards"] for eid in c["related_exams"]}
    exam_card_pairs = {(cid, e["id"]) for e in kb["exams"] for cid in e["related_cards"]}
    only_in_cards = sorted(card_exam_pairs - exam_card_pairs)
    only_in_exams = sorted(exam_card_pairs - card_exam_pairs)
    for cid, eid in only_in_cards:
        errors.append(f"Asymmetry: cards[{cid}].related_exams has {eid}, but exams[{eid}].related_cards lacks {cid}")
    for cid, eid in only_in_exams:
        errors.append(f"Asymmetry: exams[{eid}].related_cards has {cid}, but cards[{cid}].related_exams lacks {eid}")

    # 5. Table column count consistency
    for t in kb["tables"]:
        tid = t["id"]
        ncols = len(t["headers"])
        if ncols == 0:
            errors.append(f"tables[{tid}].headers is empty")
        if len(t["rows"]) == 0:
            errors.append(f"tables[{tid}].rows is empty")
        for ridx, row in enumerate(t["rows"]):
            if not isinstance(row, list) or len(row) != ncols:
                errors.append(f"tables[{tid}].rows[{ridx}] col mismatch: expected {ncols}, got {len(row) if isinstance(row, list) else type(row).__name__}")

    return errors


def build_sqlite(kb: dict[str, Any], db_path: Path = SQLITE_PATH) -> None:
    """Rebuild SQLite database from criminal_law_kb.json with full FTS5 trigram indexes (including tables)."""
    tmp_path = db_path.with_suffix(".sqlite.tmp")
    if tmp_path.exists():
        tmp_path.unlink()

    conn = sqlite3.connect(str(tmp_path))
    try:
        cur = conn.cursor()
        cur.executescript(
            """
            PRAGMA journal_mode = OFF;
            PRAGMA synchronous = OFF;

            CREATE TABLE meta (
                key TEXT PRIMARY KEY,
                value TEXT
            );

            CREATE TABLE cards (
                id TEXT PRIMARY KEY,
                subject TEXT NOT NULL,
                chapter TEXT NOT NULL,
                title TEXT NOT NULL,
                articles TEXT,
                tags TEXT,
                priority TEXT,
                source TEXT,
                summary TEXT,
                practice TEXT,
                doctrine TEXT,
                exam_tip TEXT,
                citations TEXT,
                related_exams TEXT,
                related_cards TEXT,
                comparisons TEXT
            );

            CREATE TABLE rulings (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                category TEXT,
                subject TEXT,
                topic TEXT,
                holding TEXT,
                exam_tip TEXT,
                related_cards TEXT
            );

            CREATE TABLE exams (
                id TEXT PRIMARY KEY,
                year TEXT,
                source TEXT,
                subject TEXT,
                title TEXT NOT NULL,
                summary TEXT,
                analysis TEXT,
                related_cards TEXT,
                points INTEGER,
                prompt TEXT,
                checklist TEXT
            );

            CREATE TABLE flashcards (
                id TEXT PRIMARY KEY,
                tag TEXT,
                question TEXT NOT NULL,
                answer TEXT NOT NULL,
                card_id TEXT
            );

            CREATE TABLE quizzes (
                id TEXT PRIMARY KEY,
                topic TEXT,
                question TEXT NOT NULL,
                options TEXT NOT NULL,
                answer_index INTEGER NOT NULL,
                explanation TEXT,
                card_id TEXT
            );

            CREATE TABLE tables (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                subtitle TEXT,
                headers TEXT NOT NULL,
                rows TEXT NOT NULL
            );

            CREATE TABLE mock_essays (
                id TEXT PRIMARY KEY,
                subject TEXT NOT NULL,
                points INTEGER NOT NULL,
                title TEXT NOT NULL,
                tags TEXT,
                question TEXT NOT NULL,
                checklist TEXT NOT NULL,
                model_answer TEXT NOT NULL,
                related_cards TEXT
            );

            CREATE VIRTUAL TABLE cards_fts USING fts5(
                id UNINDEXED,
                subject,
                chapter,
                title,
                articles,
                tags,
                summary,
                practice,
                doctrine,
                exam_tip,
                citations,
                tokenize='trigram'
            );

            CREATE VIRTUAL TABLE exams_fts USING fts5(
                id UNINDEXED,
                year,
                source,
                subject,
                title,
                summary,
                analysis,
                tokenize='trigram'
            );

            CREATE VIRTUAL TABLE tables_fts USING fts5(
                id UNINDEXED,
                title,
                subtitle,
                headers,
                rows_text,
                tokenize='trigram'
            );

            CREATE VIRTUAL TABLE mock_essays_fts USING fts5(
                id UNINDEXED,
                subject,
                title,
                tags,
                question,
                model_answer,
                tokenize='trigram'
            );
            """
        )

        # Insert meta
        for k, v in kb["meta"].items():
            val_str = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
            cur.execute("INSERT INTO meta (key, value) VALUES (?, ?)", (k, val_str))

        # Insert cards & cards_fts
        for c in kb["cards"]:
            cur.execute(
                """
                INSERT INTO cards (
                    id, subject, chapter, title, articles, tags, priority, source,
                    summary, practice, doctrine, exam_tip, citations, related_exams, related_cards, comparisons
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    c["id"],
                    c["subject"],
                    c["chapter"],
                    c["title"],
                    json.dumps(c["articles"], ensure_ascii=False),
                    json.dumps(c["tags"], ensure_ascii=False),
                    c["priority"],
                    c["source"],
                    c["summary"],
                    c["practice"],
                    c["doctrine"],
                    c["exam_tip"],
                    json.dumps(c["citations"], ensure_ascii=False),
                    json.dumps(c["related_exams"], ensure_ascii=False),
                    json.dumps(c["related_cards"], ensure_ascii=False),
                    json.dumps(c["comparisons"], ensure_ascii=False) if "comparisons" in c else None,
                ),
            )
            cur.execute(
                """
                INSERT INTO cards_fts (
                    id, subject, chapter, title, articles, tags,
                    summary, practice, doctrine, exam_tip, citations
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    c["id"],
                    c["subject"],
                    c["chapter"],
                    c["title"],
                    " ".join(c["articles"]),
                    " ".join(c["tags"]),
                    c["summary"],
                    c["practice"],
                    c["doctrine"],
                    c["exam_tip"],
                    " ".join(c["citations"]),
                ),
            )

        # Insert rulings
        for r in kb["rulings"]:
            cur.execute(
                """
                INSERT INTO rulings (id, title, category, subject, topic, holding, exam_tip, related_cards)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    r["id"],
                    r["title"],
                    r["category"],
                    r["subject"],
                    r["topic"],
                    r["holding"],
                    r["exam_tip"],
                    json.dumps(r["related_cards"], ensure_ascii=False),
                ),
            )

        # Insert exams & exams_fts
        for e in kb["exams"]:
            cur.execute(
                """
                INSERT INTO exams (id, year, source, subject, title, summary, analysis, related_cards, points, prompt, checklist)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    e["id"],
                    e["year"],
                    e["source"],
                    e["subject"],
                    e["title"],
                    e["summary"],
                    e["analysis"],
                    json.dumps(e["related_cards"], ensure_ascii=False),
                    e.get("points"),
                    e.get("prompt"),
                    json.dumps(e["checklist"], ensure_ascii=False) if "checklist" in e else None,
                ),
            )
            cur.execute(
                """
                INSERT INTO exams_fts (id, year, source, subject, title, summary, analysis)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    e["id"],
                    e["year"],
                    e["source"],
                    e["subject"],
                    e["title"],
                    e["summary"],
                    e["analysis"],
                ),
            )

        # Insert flashcards
        for fc in kb["flashcards"]:
            cur.execute(
                """
                INSERT INTO flashcards (id, tag, question, answer, card_id)
                VALUES (?, ?, ?, ?, ?)
                """,
                (fc["id"], fc["tag"], fc["q"], fc["a"], fc["card"]),
            )

        # Insert quizzes
        for q in kb["quizzes"]:
            cur.execute(
                """
                INSERT INTO quizzes (id, topic, question, options, answer_index, explanation, card_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    q["id"],
                    q["topic"],
                    q["question"],
                    json.dumps(q["options"], ensure_ascii=False),
                    q["answer"],
                    q["explanation"],
                    q["card"],
                ),
            )

        # Insert tables & tables_fts
        for t in kb["tables"]:
            cur.execute(
                """
                INSERT INTO tables (id, title, subtitle, headers, rows)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    t["id"],
                    t["title"],
                    t["subtitle"],
                    json.dumps(t["headers"], ensure_ascii=False),
                    json.dumps(t["rows"], ensure_ascii=False),
                ),
            )
            rows_text = "\n".join(" ".join(str(cell) for cell in row) for row in t["rows"])
            cur.execute(
                """
                INSERT INTO tables_fts (id, title, subtitle, headers, rows_text)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    t["id"],
                    t["title"],
                    t["subtitle"],
                    " ".join(t["headers"]),
                    rows_text,
                ),
            )

        # Insert mock_essays & mock_essays_fts
        for me in kb["mock_essays"]:
            cur.execute(
                """
                INSERT INTO mock_essays (id, subject, points, title, tags, question, checklist, model_answer, related_cards)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    me["id"],
                    me["subject"],
                    me["points"],
                    me["title"],
                    json.dumps(me["tags"], ensure_ascii=False),
                    me["question"],
                    json.dumps(me["checklist"], ensure_ascii=False),
                    me["model_answer"],
                    json.dumps(me["related_cards"], ensure_ascii=False),
                ),
            )
            cur.execute(
                """
                INSERT INTO mock_essays_fts (id, subject, title, tags, question, model_answer)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    me["id"],
                    me["subject"],
                    me["title"],
                    " ".join(me["tags"]),
                    me["question"],
                    me["model_answer"],
                ),
            )

        conn.commit()
        cur.execute("PRAGMA journal_mode = DELETE;")
        cur.execute("VACUUM;")
    finally:
        conn.close()

    tmp_path.replace(db_path)


def sync_html(kb: dict[str, Any], html_path: Path = HTML_PATH) -> None:
    """Safely replace the single `const KB = ...;` line in index.html without modifying any other line."""
    if not html_path.exists():
        raise FileNotFoundError(f"HTML file not found: {html_path}")

    html = html_path.read_text(encoding="utf-8")
    pattern = re.compile(r"^const KB = .*;$", re.MULTILINE)
    matches = list(pattern.finditer(html))
    if len(matches) != 1:
        raise RuntimeError(
            f"Expected exactly 1 `const KB = ...;` line in {html_path}, found {len(matches)}."
        )

    serialized = json.dumps(kb, ensure_ascii=False, separators=(", ", ": "))
    # Prevent accidental closing </script> inside inline script tag
    serialized = serialized.replace("</script>", "<\\/script>")
    replacement = f"const KB = {serialized};"

    start, end = matches[0].span()
    new_html = html[:start] + replacement + html[end:]
    html_path.write_text(new_html, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate and build 116 Criminal Law KB artifacts.")
    parser.add_argument("--validate", action="store_true", help="Validate criminal_law_kb.json integrity")
    parser.add_argument("--build-sqlite", action="store_true", help="Rebuild criminal_law_kb.sqlite from JSON")
    parser.add_argument("--sync-html", action="store_true", help="Sync embedded const KB in index.html from JSON")
    parser.add_argument("--all", action="store_true", help="Run --validate, --build-sqlite, and --sync-html")
    args = parser.parse_args()

    if not any([args.validate, args.build_sqlite, args.sync_html, args.all]):
        parser.print_help()
        return 1

    run_validate = args.validate or args.all
    run_sqlite = args.build_sqlite or args.all
    run_html = args.sync_html or args.all

    kb = load_kb()

    if run_validate:
        errors = validate_kb(kb)
        if errors:
            print(f"[FAIL] Validation failed with {len(errors)} error(s):", file=sys.stderr)
            for err in errors:
                print(f"  - {err}", file=sys.stderr)
            return 1
        counts = kb["meta"]["counts"]
        sym_pairs = sum(len(c["related_exams"]) for c in kb["cards"])
        print(
            f"[OK] Validation passed! version={kb['meta']['version']}, "
            f"cards={counts['cards']}, rulings={counts['rulings']}, exams={counts['exams']}, "
            f"flashcards={counts['flashcards']}, quizzes={counts['quizzes']}, tables={counts['tables']}, "
            f"mock_essays={counts['mock_essays']}, "
            f"card<->exam symmetric links={sym_pairs}, 0 broken links."
        )

    if run_sqlite:
        build_sqlite(kb)
        conn = sqlite3.connect(str(SQLITE_PATH))
        try:
            tbl_counts = {
                t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ["cards", "rulings", "exams", "flashcards", "quizzes", "tables", "mock_essays", "cards_fts", "exams_fts", "tables_fts", "mock_essays_fts"]
            }
            ver = conn.execute("SELECT value FROM meta WHERE key='version'").fetchone()[0]
        finally:
            conn.close()
        print(f"[OK] Rebuilt {SQLITE_PATH.name} (version={ver}): {tbl_counts}")

    if run_html:
        sync_html(kb)
        print(f"[OK] Synced const KB into {HTML_PATH.name} (version={kb['meta']['version']}).")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
