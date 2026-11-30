"""Fill in molecules for drugs whose brand was added or resolved after ingest.

    python -m tools.reresolve_drugs --dry-run
    python -m tools.reresolve_drugs --db data/health.db

`generic` is a normalized drug-table lookup (like `observations.analyte`), while
`status` (`ok` vs `review`) independently gates whether a medication is trusted.
Resolving `generic` across both `ok` and `review` rows fills missing molecules
for discharge/uncorroborated rows without ever granting trust (`status` stays
untouched), and only ever fills `NULL`s: an existing non-NULL `generic` that
disagrees with `data/drugs.json` is surfaced as a conflict for human review,
never silently overwritten.
"""

from __future__ import annotations

import argparse

from src import db
from src.drugs import load_drugs, lookup


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dry-run", action="store_true", help="show what would change")
    p.add_argument("--db", default=db.DB_PATH, help="path to health.db")
    args = p.parse_args()

    con = db.connect(args.db)
    table = load_drugs()

    rows = con.execute("""SELECT id, subject, drug, generic, status FROM medication_events
           ORDER BY subject, drug""").fetchall()

    filled, conflicts = [], []
    for r in rows:
        d = lookup(r["drug"], table)
        if not d or not d.confirmed or not d.generic:
            continue
        found = " + ".join(d.generic)

        if not r["generic"]:
            filled.append((r["id"], r["subject"], r["drug"], r["status"], found))
        elif r["generic"] != found:
            conflicts.append((r["id"], r["subject"], r["drug"], r["status"], r["generic"], found))

    for _id, subject, drug, status, found in filled:
        print(f"  {_id:>4}  [{status:<6}] {subject[:16]:<16} {drug[:24]:<24} -> {found}")

    if conflicts:
        print(
            f"\n  {len(conflicts)} row(s) already carry a DIFFERENT molecule than the table."
            "\n  Not touched. One of the two is wrong and a human has to say which:"
        )
        for _id, subject, drug, status, was, now in conflicts:
            print(
                f"  {_id:>4}  [{status:<6}] {subject[:16]:<16} {drug[:24]:<24} "
                f"has {was!r}, table says {now!r}"
            )

    if args.dry_run:
        print(f"\n  --dry-run: {len(filled)} row(s) would be filled. Nothing written.")
        return

    for _id, _, _, _, found in filled:
        con.execute("UPDATE medication_events SET generic = ? WHERE id = ?", (found, _id))
    con.commit()
    print(f"\n  filled {len(filled)} row(s)")


if __name__ == "__main__":
    main()
