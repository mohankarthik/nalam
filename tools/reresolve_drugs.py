"""Fill in molecules for trusted drugs whose brand was added to data/drugs.json later.

    python -m tools.reresolve_drugs --dry-run
    python -m tools.reresolve_drugs --db data/health.db

`generic` is written once, when a drug is confirmed -- so a brand confirmed in
data/drugs.json AFTER that leaves existing `ok` rows on generic=NULL. It only
ever fills a NULL (never silently overwriting conflicts), and leaves `review`
rows untouched so an uncorroborated OCR misread never acquires a molecule key
and merges into a trusted drug in `meds.current()`.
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
           WHERE status = 'ok' ORDER BY subject, drug""").fetchall()

    filled, conflicts = [], []
    for r in rows:
        d = lookup(r["drug"], table)
        if not d or not d.confirmed or not d.generic:
            continue
        found = " + ".join(d.generic)

        if not r["generic"]:
            filled.append((r["id"], r["subject"], r["drug"], found))
        elif r["generic"] != found:
            conflicts.append((r["id"], r["subject"], r["drug"], r["generic"], found))

    for _id, subject, drug, found in filled:
        print(f"  {_id:>4}  {subject[:16]:<16} {drug[:24]:<24} -> {found}")

    if conflicts:
        print(
            f"\n  {len(conflicts)} row(s) already carry a DIFFERENT molecule than the table."
            "\n  Not touched. One of the two is wrong and a human has to say which:"
        )
        for _id, subject, drug, was, now in conflicts:
            print(f"  {_id:>4}  {subject[:16]:<16} {drug[:24]:<24} has {was!r}, table says {now!r}")

    if args.dry_run:
        print(f"\n  --dry-run: {len(filled)} row(s) would be filled. Nothing written.")
        return

    for _id, _, _, found in filled:
        con.execute("UPDATE medication_events SET generic = ? WHERE id = ?", (found, _id))
    con.commit()
    print(f"\n  filled {len(filled)} row(s)")


if __name__ == "__main__":
    main()
