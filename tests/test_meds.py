"""Medicines: brand->molecule, and the list that only a human can keep true.

The two rules this file exists to defend:

  1. NEVER guess a molecule. An unconfirmed brand keeps its brand name and goes
     to review. A plausible-looking wrong generic is the most dangerous output
     this system could produce.

  2. 'Not listed' is NOT 'stopped'. A discharge summary that omits a long-term
     drug has not stopped it -- it simply didn't repeat it. Inferring otherwise
     would quietly delete drugs a person is still taking.
"""

from __future__ import annotations

import datetime

import pytest

from src.drugs import load_drugs, lookup, molecules
from src.meds import Med, course_ends


@pytest.fixture(scope="module")
def table() -> dict:
    return load_drugs()


class TestBrandToMolecule:
    @pytest.mark.parametrize(
        "printed, expected",
        [
            ("TENEPRIDE M", ["Teneligliptin", "Metformin"]),
            ("GALVUS MET", ["Vildagliptin", "Metformin"]),
            ("GLUCONORM G2", ["Glimepiride", "Metformin"]),
            ("CLOPILET", ["Clopidogrel"]),
            ("Tab. Lasix", ["Furosemide"]),  # form prefix is not the brand
            ("CAP. REALCEF 200MG", ["Cefixime"]),  # strength glued to the name
        ],
    )
    def test_maps(self, table, printed, expected) -> None:
        assert molecules(printed, table) == expected

    def test_display_keeps_the_brand(self, table) -> None:
        """The brand is what's on the strip in the cupboard. Never lose it."""
        d = lookup("TENEPRIDE M", table)
        assert d is not None
        assert d.display == "Teneligliptin + Metformin (TENEPRIDE M)"

    def test_unconfirmed_brand_yields_no_molecule(self, table) -> None:
        """An unconfirmed brand keeps its own name rather than acquiring a
        plausible-looking generic. (GB 29 SR and PLATIFY used to live here; a
        human has since confirmed them, which is the system working.)"""
        d = lookup("GLUCONORM AV", table)
        assert d is not None and not d.confirmed
        assert molecules("GLUCONORM AV", table) == []
        assert d.display == "GLUCONORM AV", "must not acquire a plausible-looking generic"

    def test_unknown_brand_is_not_invented(self, table) -> None:
        assert lookup("SOMETHING NOBODY HAS HEARD OF", table) is None
        assert molecules("SOMETHING NOBODY HAS HEARD OF", table) == []

    def test_a_device_is_not_a_drug(self, table) -> None:
        d = lookup("BIPAP at night", table)
        assert d is not None and d.device
        assert molecules("BIPAP at night", table) == []

    def test_longest_match_wins(self, table) -> None:
        """ECOSPRIN AV (aspirin+atorvastatin) must not be swallowed by ECOSPIRIN."""
        assert molecules("ECOSPRIN AV", table) == ["Aspirin", "Atorvastatin"]
        assert molecules("ECOSPIRIN", table) == ["Aspirin"]


class TestSameDrugDifferentBrand:
    def test_molecule_is_the_identity(self) -> None:
        """LOSAR and LOSARTAN are one drug. GLUCONORM G2 and GEMER are one drug."""
        a = Med("LOSAR", "Losartan", "50 MG", "0-0-1", None, "2023-02-25", "prescribed", "ok")
        b = Med("LOSARTAN", "Losartan", "50 mg", "1-0-1", None, "2023-08-16", "prescribed", "ok")
        assert a.key == b.key

    def test_unknown_molecule_falls_back_to_the_brand(self) -> None:
        """Honest: if we don't know the molecule we cannot claim two brands match."""
        a = Med("GB 29 SR", None, None, "0-1-0", None, "2023-02-25", "prescribed", "review")
        b = Med("HEPAGRSS", None, None, "1-0-1", None, "2023-02-25", "prescribed", "review")
        assert a.key != b.key


class TestCourseEnds:
    """A stated duration is data, not inference. Reading it is not guessing."""

    def test_a_seven_day_course_ends(self) -> None:
        m = Med("UDILIV", None, "300MG", "1-0-1", "X 7. DAYS AF", "2023-02-25", "prescribed", "ok")
        assert course_ends(m) == datetime.date(2023, 3, 4)

    def test_one_month_does_not_silently_expire(self) -> None:
        """Chronic refills ('FOR 1 MONTH AP') >14d must NOT auto-expire silently."""
        m = Med("PROHANCE", None, None, "1-1-1", "FOR 1 MONTH AP", "2023-02-25", "prescribed", "ok")
        assert course_ends(m) is None

    def test_no_duration_stays_open(self) -> None:
        """No stated end means we do NOT know it ended. Keep it, flag it stale."""
        m = Med("ATORVA", "Atorvastatin", "40 mg", "0-0-1", None, "2023-08-16", "prescribed", "ok")
        assert course_ends(m) is None

    def test_to_continue_stays_open(self) -> None:
        m = Med("X", None, None, None, "to continue", "2023-08-16", "prescribed", "ok")
        assert course_ends(m) is None

    @pytest.mark.parametrize(
        "duration, days",
        [
            ("X 7. DAYS AF", 7),  # a stray period between number and unit
            ("X 10DAYS A", 10),  # no space at all
            ("FOR 7 DAY BF", 7),  # singular
            ("X 7 DAYS WITH WATER-", 7),
        ],
    )
    def test_real_handwritten_durations(self, duration, days) -> None:
        """These are verbatim from the discharge summaries. Doctors do not write
        durations the way a regex would like."""
        m = Med("X", None, None, None, duration, "2023-02-25", "prescribed", "ok")
        assert course_ends(m) == datetime.date(2023, 2, 25) + datetime.timedelta(days=days)


class TestReconciliationRestraint:
    """Only surface what needs deciding.

    Hundreds of prescriptions x half a dozen drugs is thousands of events. If
    every one became a card the reviewer would rubber-stamp them, and a
    rubber-stamped review is worse than none: it launders a guess into a
    decision. So a repeat prescription produces no card, and a self-expiring
    course produces no card.
    """

    def test_a_finite_course_is_not_long_term(self) -> None:
        from src.meds import is_long_term

        antibiotic = Med(
            "FARONEM", "Faropenem", "300", "1-0-1", "X 7 DAYS", "2023-02-25", "prescribed", "ok"
        )
        assert not is_long_term(antibiotic), "the prescription already says when it ends"

    def test_an_open_ended_drug_is_long_term(self) -> None:
        from src.meds import is_long_term

        statin = Med(
            "ATORVA", "Atorvastatin", "40 mg", "0-0-1", None, "2023-08-16", "prescribed", "ok"
        )
        assert is_long_term(statin), "nothing says when this ends, so a human must"

    def test_to_continue_is_long_term(self) -> None:
        from src.meds import is_long_term

        m = Med("X", None, None, None, "to continue", "2023-08-16", "prescribed", "ok")
        assert is_long_term(m)


class TestHistoryHidesNothing:
    """--list and --reconcile filter. --history must not.

    An expired antibiotic is not a CURRENT medication and needs no DECISION, so
    both of those views drop it. But "when did we last give her cetirizine" and
    "what did she get for hand-foot-and-mouth" are exactly what a family health
    record is for, and they need the whole log: short courses, children, one-offs.

    Hidden is not deleted. If this test ever fails, someone has confused the two.
    """

    @pytest.fixture()
    def con(self):
        from src import db

        con = db.connect(":memory:")
        doc = db.upsert_document(
            con,
            subject="A Child",
            source_path="x.pdf",
            doc_type="prescription",
            doc_date="2024-03-01",
            model="test",
            text_layer=True,
        )
        con.execute(
            """INSERT INTO medication_events
                 (document_id, subject, drug, generic, strength, frequency, duration,
                  event, effective, raw_text, entered_by, status)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                doc,
                "A Child",
                "CETZINE",
                "Cetirizine",
                "5mg",
                "0-0-1",
                "5 days",
                "prescribed",
                "2024-03-01",
                "{}",
                "extractor",
                "ok",
            ),
        )
        con.commit()
        return con

    def test_an_expired_course_is_not_current(self, con) -> None:
        from src import meds

        assert meds.current(con, "A Child") == [], "the 5-day course ended in 2024"

    def test_but_it_is_still_in_the_history(self, con) -> None:
        from src import meds

        rows = meds.history(con, subject="A Child")
        assert len(rows) == 1
        assert rows[0]["effective"] == "2024-03-01"

    def test_searchable_by_molecule_not_just_brand(self, con) -> None:
        from src import meds

        assert len(meds.history(con, drug="cetirizine")) == 1, "molecule"
        assert len(meds.history(con, drug="CETZINE")) == 1, "brand"


class TestCombinationBrandsAreNotTheirBaseDrug:
    """GLYCOMET is metformin. GLYCOMET GP1 is metformin AND glimepiride.

    A two-pass lookup matched the shorter brand first and returned there, so a
    combination antidiabetic was recorded as plain metformin. That is not a
    shorter name for the same drug -- it is a different drug, missing a
    sulfonylurea. Longest match must win.
    """

    def test_the_combination_wins_over_its_base(self, table) -> None:
        from src.drugs import molecules

        assert molecules("T. Glycomet GP1", table) == ["Metformin", "Glimepiride"]
        assert molecules("GLYCOMET", table) == ["Metformin"]

    def test_indian_single_letter_form_prefixes(self, table) -> None:
        """'T.' means tablet. Without stripping it, 'T. Glycomet GP1' does not
        start with 'GLYCOMET' and maps to nothing at all."""
        from src.drugs import molecules

        assert molecules("T. Glycomet GP1", table) == ["Metformin", "Glimepiride"]
        assert molecules("C. Becosules", table) == ["B-complex vitamins"]

    def test_a_drug_merely_starting_with_t_is_safe(self, table) -> None:
        """The single-letter prefix requires the dot, so TELMA is not read as
        'T' + 'ELMA'."""
        from src.drugs import molecules

        assert molecules("TELMA", table) == ["Telmisartan"]


class TestBrandSpelling:
    """A typo in drugs.json is a drug that does not exist.

    'ECOSPIRIN' was written where the brand is 'Ecosprin'. The misspelling
    matched; the correct spelling did not. A post-stroke antiplatelet was
    therefore absent from every "is he on aspirin?" query, silently.
    """

    def test_the_real_spelling_maps(self, table) -> None:
        from src.drugs import molecules

        assert molecules("Ecosprin", table) == ["Aspirin"]
        assert molecules("ECOSPRIN 75", table) == ["Aspirin"]

    def test_the_combination_still_wins(self, table) -> None:
        from src.drugs import molecules

        assert molecules("ECOSPRIN AV", table) == ["Aspirin", "Atorvastatin"]


class TestPunctuationIsNotIdentity:
    """The table says FOLVITE-MB; the prescription says FOLVITE MB.

    Same drug, different punctuation. Left unfolded, a folic-acid + methylcobalamin
    supplement mapped to nothing at all.
    """

    def test_hyphen_and_space_are_the_same_drug(self, table) -> None:
        from src.drugs import molecules

        assert molecules("FOLVITE-MB", table) == ["Folic acid", "Methylcobalamin"]
        assert molecules("TAB FOLVITE MB", table) == ["Folic acid", "Methylcobalamin"]
        assert molecules("Folvite MB", table) == ["Folic acid", "Methylcobalamin"]

    def test_folding_does_not_merge_different_drugs(self, table) -> None:
        """PAN and PAN-DSR are different formulations and must stay apart."""
        from src.drugs import molecules

        assert molecules("PAN", table) == ["Pantoprazole"]
        assert molecules("TAB. PAN - DSR", table) == ["Pantoprazole", "Domperidone"]


class TestKeyIsOrderIndependent:
    """'Methylcobalamin + Pregabalin' and 'Pregabalin + Methylcobalamin' are one
    drug written two ways. Counting them separately put the same molecule on the
    live medication list twice."""

    def test_molecule_order_does_not_create_a_second_drug(self) -> None:
        a = Med(
            "GB 29 SR",
            "Methylcobalamin + Pregabalin",
            None,
            "0-1-0",
            None,
            "2023-02-25",
            "prescribed",
            "ok",
        )
        b = Med(
            "Pevesca Plus",
            "Pregabalin + Methylcobalamin",
            "75mg",
            "0-0-1",
            None,
            "2024-01-01",
            "prescribed",
            "ok",
        )
        assert a.key == b.key

    def test_different_molecules_stay_apart(self) -> None:
        a = Med(
            "X", "Pregabalin + Methylcobalamin", None, None, None, "2024-01-01", "prescribed", "ok"
        )
        b = Med(
            "Y", "Pregabalin + Nortriptyline", None, None, None, "2024-01-01", "prescribed", "ok"
        )
        assert a.key != b.key


class TestADeviceIsNotAMedicine:
    """`what is he taking?` answered with DENTAL FLOSS.

    data/drugs.json already knew: `device: true`, and Drug.display renders it
    "[device, not a drug]". The medicine list simply never asked, so a floss brand
    and a BiPAP machine sat in the believed-current list alongside the antibiotics.

    They stay in medication_events -- they WERE prescribed, and --history must find
    them. They are just not medicines.
    """

    def test_a_device_is_not_believed_current(self, tmp_path) -> None:
        import sqlite3

        from src import db, meds

        con = sqlite3.connect(tmp_path / "t.db")
        con.row_factory = sqlite3.Row
        con.executescript(db.SCHEMA)
        con.execute(
            "INSERT INTO documents (subject, source_path, doc_type) "
            "VALUES ('Alice Doe', 'p.pdf', 'prescription')"
        )
        doc_id = con.execute("SELECT id FROM documents").fetchone()["id"]

        # BIPAP AT NIGHT is device:true in data/drugs.json. Ecosprin is a real drug.
        for drug in ("BIPAP AT NIGHT", "Ecosprin"):
            con.execute(
                "INSERT INTO medication_events "
                "(document_id, subject, drug, event, effective, raw_text) "
                "VALUES (?,?,?,'prescribed','2025-01-01',?)",
                (doc_id, "Alice Doe", drug, drug),
            )
        con.commit()

        names = [m.drug for m in meds.current(con, "Alice Doe")]
        assert "Ecosprin" in names
        assert "BIPAP AT NIGHT" not in names, "a device is not a medicine"

    def test_but_history_still_finds_it(self, tmp_path) -> None:
        """Hidden is not deleted. It was prescribed, and the record must say so."""
        import sqlite3

        from src import db, meds

        con = sqlite3.connect(tmp_path / "t.db")
        con.row_factory = sqlite3.Row
        con.executescript(db.SCHEMA)
        con.execute(
            "INSERT INTO documents (subject, source_path, doc_type) "
            "VALUES ('Alice Doe', 'p.pdf', 'prescription')"
        )
        doc_id = con.execute("SELECT id FROM documents").fetchone()["id"]
        con.execute(
            "INSERT INTO medication_events "
            "(document_id, subject, drug, event, effective, raw_text) "
            "VALUES (?,?,'BIPAP AT NIGHT','prescribed','2025-01-01','BIPAP AT NIGHT')",
            (doc_id, "Alice Doe"),
        )
        con.commit()

        assert any(r["drug"] == "BIPAP AT NIGHT" for r in meds.history(con, subject="Alice Doe"))


class TestConfirmingADrugMustNotEraseIt:
    """Saying "yes, he is still on it" writes a `continued` event with no strength
    and no frequency -- it confirms a fact, it does not restate a prescription.

    Taken literally, that BLANKS the dose and resets the start date to today. The
    medicine list then says a five-year-old statin began this morning, at an unknown
    dose -- which is worse than the stale flag the reconciliation was meant to clear.

    The confirmation decides the STATUS. The prescriptions still supply the facts.
    """

    def build(self, tmp_path):
        import sqlite3

        from src import db

        con = sqlite3.connect(tmp_path / "t.db")
        con.row_factory = sqlite3.Row
        con.executescript(db.SCHEMA)
        con.execute(
            "INSERT INTO documents (subject, source_path, doc_type) "
            "VALUES ('Alice Doe', 'p.pdf', 'prescription')"
        )
        doc_id = con.execute("SELECT id FROM documents").fetchone()["id"]

        # Prescribed in 2020, at a dose, and never mentioned again.
        con.execute(
            "INSERT INTO medication_events (document_id, subject, drug, generic, strength, "
            "frequency, event, effective, raw_text) "
            "VALUES (?,?,'Ecosprin AV','Aspirin + Atorvastatin','150/20','0-0-1',"
            "'prescribed','2020-12-11','x')",
            (doc_id, "Alice Doe"),
        )
        con.commit()
        return con

    def test_a_confirmation_keeps_the_original_start_date(self, tmp_path) -> None:
        from src import meds

        con = self.build(tmp_path)
        meds.record_decision(con, "Alice Doe", "Ecosprin AV", "continued", "2026-07-13")

        (m,) = meds.current(con, "Alice Doe")
        assert m.started == "2020-12-11", "confirming the drug erased when it began"
        assert m.effective == "2026-07-13", "but we DID last hear about it today"

    def test_a_confirmation_keeps_the_dose(self, tmp_path) -> None:
        from src import meds

        con = self.build(tmp_path)
        meds.record_decision(con, "Alice Doe", "Ecosprin AV", "continued", "2026-07-13")

        (m,) = meds.current(con, "Alice Doe")
        assert m.strength == "150/20", "a medicine list with no dose is not a medicine list"
        assert m.frequency == "0-0-1"

    def test_a_stop_still_stops_it(self, tmp_path) -> None:
        from src import meds

        con = self.build(tmp_path)
        meds.record_decision(con, "Alice Doe", "Ecosprin AV", "stopped", "2026-07-13")
        assert meds.current(con, "Alice Doe") == []


class TestDoctorsDoNotWriteForSevenDays:
    """The duration parser understood "7 days" and nothing a doctor actually writes.

    Real scripts say "x 3d", "x30d", "5 dy", "x 2wk". Spelling the units out in full
    parsed NOTHING on the real data: every course in the database came back
    open-ended, so a THREE-DAY doxycycline course from 2022 was still a current
    medication three years later. The prescription said when it ended. We could not
    read it. That is most of the "nothing ever said stop" problem, and it was a
    regex, not a missing fact.
    """

    def med(self, duration, effective="2022-08-02"):
        from src.meds import Med

        return Med(
            drug="X",
            generic=None,
            strength=None,
            frequency=None,
            duration=duration,
            effective=effective,
            event="prescribed",
            status="ok",
        )

    @pytest.mark.parametrize(
        "duration, days",
        [
            ("x 3d", 3),
            ("5 dy", 5),
            ("x 2wk", 14),
            ("1 week", 7),
            ("X 7. DAYS AF", 7),
        ],
    )
    def test_the_abbreviations_doctors_actually_use(self, duration, days) -> None:
        import datetime

        from src.meds import course_ends

        got = course_ends(self.med(duration))
        assert got == datetime.date(2022, 8, 2) + datetime.timedelta(days=days), duration

    @pytest.mark.parametrize(
        "duration",
        [
            "x30d",
            "3 Months",
            "FOR 1 MONTH AP",
            "2 months",
            "60 D",
            "1 month(s)",
            "till 35wks.",
            "review after 1 month",
            "follow up in 2 weeks",
        ],
    )
    def test_chronic_refills_and_review_phrases_do_not_silently_expire(self, duration) -> None:
        """Refill durations >14 days and review/milestone text stay open."""
        from src.meds import course_ends

        assert course_ends(self.med(duration)) is None

    @pytest.mark.parametrize("duration", ["8", "10", "5"])
    def test_a_bare_number_is_not_guessed(self, duration) -> None:
        """It probably means days. "Probably" silently expires a drug somebody is
        still taking, so it stays open and a human decides."""
        from src.meds import course_ends

        assert course_ends(self.med(duration)) is None

    @pytest.mark.parametrize("duration", ["x 14clas", "x lodaf", "X bunthi"])
    def test_ocr_wreckage_is_not_guessed(self, duration) -> None:
        """The number is legible and the unit is not. Half a duration is not a
        duration."""
        from src.meds import course_ends

        assert course_ends(self.med(duration)) is None

    @pytest.mark.parametrize("duration", ["5 day / month", "5 days per month", "1 wk / month"])
    def test_a_rate_is_not_a_duration(self, duration) -> None:
        """ "5 days every month" is pulse therapy -- dermatology cycles itraconazole
        exactly like this. Read as a five-day course it expires on day five, and a
        drug the person is still cycling on disappears from the list."""
        from src.meds import course_ends

        assert course_ends(self.med(duration)) is None

    @pytest.mark.parametrize("duration", ["continue", "SOS", "lifelong", "prn"])
    def test_open_ended_stays_open(self, duration) -> None:
        from src.meds import course_ends

        assert course_ends(self.med(duration)) is None


class TestAStartDateComesFromADocument:
    """Never from the day a human confirmed the drug.

    A prescription with no date at all -- a wash on a dermatology note, say --
    would otherwise appear to have STARTED the moment it was reconciled. Someone
    who has used it for years gets a record saying they began this morning.

    No dated prescription, no start date. '?' is the honest answer.
    """

    def build(self, tmp_path, effective):
        import sqlite3

        from src import db

        con = sqlite3.connect(tmp_path / "t.db")
        con.row_factory = sqlite3.Row
        con.executescript(db.SCHEMA)
        con.execute(
            "INSERT INTO documents (subject, source_path, doc_type) "
            "VALUES ('Alice Doe', 'p.pdf', 'prescription')"
        )
        doc_id = con.execute("SELECT id FROM documents").fetchone()["id"]
        con.execute(
            "INSERT INTO medication_events (document_id, subject, drug, event, effective, "
            "raw_text, entered_by) VALUES (?,?,'Brevoxyl wash','prescribed',?,'x','extractor')",
            (doc_id, "Alice Doe", effective),
        )
        con.commit()
        return con

    def test_an_undated_prescription_has_no_start_date(self, tmp_path) -> None:
        from src import meds

        con = self.build(tmp_path, None)
        meds.record_decision(con, "Alice Doe", "Brevoxyl wash", "continued", "2026-07-13")

        (m,) = meds.current(con, "Alice Doe")
        assert m.started is None, "a human's confirmation date became the start date"

    def test_a_dated_prescription_keeps_its_date(self, tmp_path) -> None:
        from src import meds

        con = self.build(tmp_path, "2019-06-01")
        meds.record_decision(con, "Alice Doe", "Brevoxyl wash", "continued", "2026-07-13")

        (m,) = meds.current(con, "Alice Doe")
        assert m.started == "2019-06-01"

    def test_but_a_human_CAN_state_a_start_date(self, tmp_path) -> None:
        """The rule is about the EVENT, not about who recorded it. A `continued` is a
        confirmation and never a start. A `prescribed` is a start, whoever said so --
        and a drug switched at a clinic and never written down has no other source
        for one. Excluding humans wholesale threw that away."""
        from src import meds

        con = self.build(tmp_path, None)  # no document ever dated it
        meds.record_decision(con, "Alice Doe", "Brevoxyl wash", "prescribed", "2023-06-01")
        meds.record_decision(con, "Alice Doe", "Brevoxyl wash", "continued", "2026-07-13")

        (m,) = meds.current(con, "Alice Doe")
        assert m.started == "2023-06-01", "a human's start date was ignored"


def test_stopping_a_drug_stops_it_even_if_only_one_row_knows_the_molecule(tmp_path) -> None:
    """Med.key is the MOLECULE when known and the brand when not. So an extractor
    row that never resolved its molecule, and a human decision that did, get two
    different keys -- and "stop Brevoxyl wash" does not stop Brevoxyl wash, it
    invents a second one next to it, still current.

    A molecule known about a brand is known about every row of that brand.
    """
    import sqlite3

    from src import db, meds

    con = sqlite3.connect(tmp_path / "t.db")
    con.row_factory = sqlite3.Row
    con.executescript(db.SCHEMA)
    con.execute(
        "INSERT INTO documents (subject, source_path, doc_type) "
        "VALUES ('Alice Doe', 'p.pdf', 'prescription')"
    )
    doc_id = con.execute("SELECT id FROM documents").fetchone()["id"]

    # The extractor never resolved the molecule for this row (generic IS NULL) --
    # which was true of 86 rows in the real database.
    con.execute(
        "INSERT INTO medication_events (document_id, subject, drug, generic, event, "
        "effective, raw_text) VALUES (?,?,'Brevoxyl wash',NULL,'prescribed','2019-06-01','x')",
        (doc_id, "Alice Doe"),
    )
    con.commit()

    # record_decision() looks the brand up and DOES resolve it.
    meds.record_decision(con, "Alice Doe", "Brevoxyl wash", "stopped", "2026-07-13")

    assert meds.current(con, "Alice Doe") == [], "the stop created a second drug instead"


class TestADrugCanBeTakenTwice:
    """Started, stopped, and started again years later. That is two courses, not one
    long one, and the medicine list has to know the difference.

    The event log always held the facts. Two things read it wrongly:

      * `started` took the earliest event of ALL time, so a drug stopped in 2016 and
        restarted in 2024 reported "started 2015" -- an unbroken nine-year course
        that never happened.
      * `as_of` filtered course expiry and nothing else, so it read the whole FUTURE
        of the log. "Was she on aspirin in 2020?" was answered with a stop recorded
        in 2026. An event that had not happened yet cannot answer a question about
        the past.
    """

    def build(self, tmp_path):
        import sqlite3

        from src import db

        con = sqlite3.connect(tmp_path / "t.db")
        con.row_factory = sqlite3.Row
        con.executescript(db.SCHEMA)
        con.execute(
            "INSERT INTO documents (subject, source_path, doc_type) "
            "VALUES ('Alice Doe','p.pdf','prescription')"
        )
        doc = con.execute("SELECT id FROM documents").fetchone()["id"]

        def ev(event, date, by="extractor"):
            con.execute(
                "INSERT INTO medication_events (document_id,subject,drug,event,effective,"
                "raw_text,entered_by) VALUES (?,?,'Ecosprin',?,?,'x',?)",
                (doc, "Alice Doe", event, date, by),
            )

        ev("prescribed", "2015-01-01")  # first course
        ev("stopped", "2016-06-01", by="human")
        ev("prescribed", "2024-03-01")  # started again, years later
        con.commit()
        return con

    def test_the_start_date_is_this_episode_not_the_first_one(self, tmp_path) -> None:
        from src import meds

        (m,) = meds.current(self.build(tmp_path), "Alice Doe")
        assert m.started == "2024-03-01", "reported a nine-year course that never happened"

    def test_he_was_on_it_during_the_first_course(self, tmp_path) -> None:
        import datetime

        from src import meds

        got = meds.current(self.build(tmp_path), "Alice Doe", as_of=datetime.date(2015, 6, 1))
        assert [m.drug for m in got] == ["Ecosprin"]

    def test_he_was_NOT_on_it_in_the_gap(self, tmp_path) -> None:
        """Stopped 2016, restarted 2024. In 2020 he was on nothing."""
        import datetime

        from src import meds

        got = meds.current(self.build(tmp_path), "Alice Doe", as_of=datetime.date(2020, 1, 1))
        assert got == [], "a stop that had not happened yet was used to answer the past"

    def test_and_he_is_on_it_again_now(self, tmp_path) -> None:
        from src import meds

        got = meds.current(self.build(tmp_path), "Alice Doe")
        assert [m.drug for m in got] == ["Ecosprin"]

    def test_history_shows_both_courses_AND_the_stop_between_them(self, tmp_path) -> None:
        """Hidden is not deleted -- and the STOP is the whole point. Without it the
        log shows two prescriptions and no way to tell they were two separate
        courses rather than one repeat."""
        from src import meds

        rows = meds.history(self.build(tmp_path), subject="Alice Doe")
        assert [(r["effective"], r["event"]) for r in rows] == [
            ("2024-03-01", "prescribed"),
            ("2016-06-01", "stopped"),
            ("2015-01-01", "prescribed"),
        ]

    def test_a_human_decision_is_findable_even_though_no_document_records_it(
        self, tmp_path
    ) -> None:
        """history() inner-joined documents. A human's stop has no document -- nobody
        wrote it down, which is exactly why a person had to say so -- so EVERY stop
        ever recorded was invisible in the one view whose whole promise is that it
        hides nothing."""
        from src import meds

        con = self.build(tmp_path)
        meds.record_decision(con, "Alice Doe", "Ecosprin", "stopped", "2026-07-13")

        rows = meds.history(con, subject="Alice Doe", drug="Ecosprin")
        stops = [r for r in rows if r["event"] == "stopped" and r["entered_by"] == "human"]
        assert len(stops) == 2, "a stop recorded by a human vanished from the history"


class TestADateReadOffThePageCanBeWrong:
    """And when it is, it is wrong by MONTHS, silently.

    The model misread dates in ways nothing caught:

      * a prescription filed 2024-06-14, whose drugs are marked "till delivery", was
        recorded effective 2024-08-24 -- a month AFTER the delivery they were written
        for.
      * an arterial Doppler moved two months because 04/02 was read as 02/04. The
        day/month swap is not an exotic failure. It is the commonest way a date goes
        wrong, and nothing was watching for it.

    The filename begins with YYYY-MM-DD and cannot be misread, and the uploader
    guarantees it is the event's real clinical date (not the scan date). So the
    filename date is authoritative and always wins when present; the date read off
    the page is only a fallback for a document that arrived without a filename date.
    """

    import datetime as _dt

    FILENAME = _dt.date(2024, 6, 14)

    def test_the_filename_wins_even_over_a_plausible_printed_date(self) -> None:
        """The uploader vouches for the filename; the page is not second-guessed."""
        from src.ingest import trusted_date

        assert trusted_date("20/06/2024", self.FILENAME) == "2024-06-14"

    def test_a_date_after_the_delivery_it_precedes_is_refused(self) -> None:
        from src.ingest import trusted_date

        assert trusted_date("24/8/2024", self.FILENAME) == "2024-06-14"

    def test_the_day_month_swap_is_refused(self) -> None:
        """04/02 read as 02/04. Two months, on a vascular study."""
        import datetime

        from src.ingest import trusted_date

        assert trusted_date("2026-02-04", datetime.date(2026, 4, 2)) == "2026-04-02"

    def test_no_printed_date_falls_back_to_the_filename(self) -> None:
        from src.ingest import trusted_date

        assert trusted_date("", self.FILENAME) == "2024-06-14"

    def test_no_filename_date_leaves_the_printed_one_alone(self) -> None:
        """Nothing to cross-check against. The page is all we have."""
        from src.ingest import trusted_date

        assert trusted_date("24/8/2024", None) == "2024-08-24"


class TestAVaccineIsNotSomethingYouAreOn:
    """An infant was listed as CURRENTLY TAKING five vaccines.

    Nobody had written a stop date for her rotavirus drops, so nothing stopped them.
    But you do not stop a vaccine. It was given, on a day, and that is the whole of
    it. Same for a monoclonal antibody injection like nirsevimab.

    data/drugs.json can say so (`single_dose: true`). The medicine list never asked --
    exactly as it never asked about `device: true`, and answered "what is he taking?"
    with dental floss.

    They stay in the log and in --history: they happened, and WHEN they happened is
    the entire clinical point of a vaccination record.
    """

    def build(self, tmp_path):
        import sqlite3

        from src import db

        con = sqlite3.connect(tmp_path / "t.db")
        con.row_factory = sqlite3.Row
        con.executescript(db.SCHEMA)
        con.execute(
            "INSERT INTO documents (subject, source_path, doc_type) "
            "VALUES ('Alice Doe','p.pdf','vaccination')"
        )
        doc = con.execute("SELECT id FROM documents").fetchone()["id"]
        for drug in ("Rotateq", "Prevenar", "Hexaxim", "Beyfortus", "Crocin"):
            con.execute(
                "INSERT INTO medication_events (document_id,subject,drug,event,effective,raw_text)"
                " VALUES (?,?,?,'prescribed','2026-03-05',?)",
                (doc, "Alice Doe", drug, drug),
            )
        con.commit()
        return con

    def test_a_vaccine_is_not_a_current_medicine(self, tmp_path) -> None:
        from src import meds

        names = [m.drug for m in meds.current(self.build(tmp_path), "Alice Doe")]
        assert names == ["Crocin"], f"a vaccine is being taken, apparently: {names}"

    def test_a_monoclonal_antibody_injection_is_not_either(self, tmp_path) -> None:
        from src import meds

        names = [m.drug for m in meds.current(self.build(tmp_path), "Alice Doe")]
        assert "Beyfortus" not in names

    def test_but_the_vaccination_record_still_exists(self, tmp_path) -> None:
        """WHEN a vaccine was given is the entire point of a vaccination record.
        Hiding it from the medicine list must not hide it from the history."""
        from src import meds

        rows = meds.history(self.build(tmp_path), subject="Alice Doe")
        given = {r["drug"] for r in rows}
        assert {"Rotateq", "Prevenar", "Hexaxim", "Beyfortus"} <= given


class TestForConditionMatchesColloquialAndClinicalWording:
    """A person asks "what did she get for a cold"; the discharge summary says
    "AURTI". Neither wording is wrong -- they're the same fact -- so
    for_condition() must find it under either. See src/conditions.py."""

    def build(self, tmp_path):
        import sqlite3

        from src import db

        con = sqlite3.connect(tmp_path / "t.db")
        con.row_factory = sqlite3.Row
        con.executescript(db.SCHEMA)
        con.execute(
            "INSERT INTO documents (subject, source_path, doc_type) "
            "VALUES ('A Child', 'p.pdf', 'prescription')"
        )
        doc_id = con.execute("SELECT id FROM documents").fetchone()["id"]
        con.execute(
            "INSERT INTO encounters (document_id, subject, admitted, diagnoses, reason) "
            "VALUES (?, 'A Child', '2024-03-01', '[\"AURTI\"]', '')",
            (doc_id,),
        )
        con.execute(
            "INSERT INTO medication_events "
            "(document_id, subject, drug, event, effective, raw_text) "
            "VALUES (?, 'A Child', 'Cetzine', 'prescribed', '2024-03-01', 'Cetzine')",
            (doc_id,),
        )
        con.commit()
        return con

    def test_colloquial_query_finds_the_clinical_diagnosis(self, tmp_path) -> None:
        from src import meds

        episodes = meds.for_condition(self.build(tmp_path), "cold", subject="A Child")
        assert len(episodes) == 1
        assert episodes[0]["medications"][0]["drug"] == "Cetzine"

    def test_the_clinical_wording_still_matches_directly(self, tmp_path) -> None:
        from src import meds

        episodes = meds.for_condition(self.build(tmp_path), "AURTI", subject="A Child")
        assert len(episodes) == 1


class TestApplyDrugDecision:
    """apply_drug_decision is the one code path both tools/apply_review.py
    (CLI) and the web UI's confirm buttons go through -- a correction typed
    in one place and one clicked in the other must behave identically."""

    @pytest.fixture()
    def con(self, tmp_path):
        from src import db

        con = db.connect(str(tmp_path / "t.db"))
        doc = db.upsert_document(
            con,
            subject="A Person",
            source_path="x.pdf",
            doc_type="prescription",
            doc_date="2024-03-01",
            model="test",
            text_layer=True,
        )

        def add(drug, raw_text=None):
            con.execute(
                """INSERT INTO medication_events
                     (document_id, subject, drug, form, dose, frequency, duration,
                      event, effective, raw_text, entered_by, status)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    doc,
                    "A Person",
                    drug,
                    "tablet",
                    None,
                    "1-0-1",
                    None,
                    "prescribed",
                    "2024-03-01",
                    raw_text or drug,
                    "extractor",
                    "review",
                ),
            )
            con.commit()
            return con.execute("SELECT last_insert_rowid()").fetchone()[0]

        return con, add

    def test_accept_as_read(self, con, table) -> None:
        from src.meds import apply_drug_decision

        con, add = con
        med_id = add("CLOPILET")
        summary = apply_drug_decision(con, table, med_id, "")

        row = con.execute("SELECT * FROM medication_events WHERE id = ?", (med_id,)).fetchone()
        assert row["drug"] == "CLOPILET"
        assert row["status"] == "ok"
        assert row["entered_by"] == "human"
        assert "confirmed as read" in summary

    def test_correct_the_name(self, con, table) -> None:
        from src.meds import apply_drug_decision

        con, add = con
        med_id = add("CLOPLET")  # misread
        apply_drug_decision(con, table, med_id, "CLOPILET")

        row = con.execute("SELECT * FROM medication_events WHERE id = ?", (med_id,)).fetchone()
        assert row["drug"] == "CLOPILET"
        assert row["status"] == "ok"

    def test_not_a_drug_deletes_it(self, con, table) -> None:
        from src.meds import apply_drug_decision

        con, add = con
        med_id = add("SOME DEVICE")
        apply_drug_decision(con, table, med_id, "-")

        row = con.execute("SELECT * FROM medication_events WHERE id = ?", (med_id,)).fetchone()
        assert row is None

    def test_split_one_line_into_two_drugs(self, con, table) -> None:
        from src.meds import apply_drug_decision

        con, add = con
        med_id = add("losar and galvus met", raw_text="continue losar and galvus met")
        apply_drug_decision(con, table, med_id, "LOSAR||GALVUS MET")

        rows = con.execute(
            "SELECT drug, raw_text FROM medication_events WHERE document_id = "
            "(SELECT document_id FROM medication_events WHERE id = ?) ORDER BY id",
            (med_id,),
        ).fetchall()
        assert [r["drug"] for r in rows] == ["LOSAR", "GALVUS MET"]
        # the split-off row keeps the ORIGINAL line, not an invented one
        assert rows[1]["raw_text"] == "continue losar and galvus met"

    def test_unknown_id_raises(self, con, table) -> None:
        from src.meds import apply_drug_decision

        con, _add = con
        with pytest.raises(KeyError):
            apply_drug_decision(con, table, 999999, "")


class TestDrugMatchingSafetyInvariants:
    """Clinical safety invariants established by the full-corpus drug matching POC."""

    def test_drugs_json_has_zero_folded_key_collisions(self, table) -> None:
        from collections import defaultdict

        from src.drugs import _key

        seen: dict[str, list[str]] = defaultdict(list)
        for k in table:
            seen[_key(k)].append(k)
        collisions = {fk: ks for fk, ks in seen.items() if len(ks) > 1}
        assert collisions == {}, f"Folded-key collisions in data/drugs.json: {collisions}"

    def test_release_modifiers_are_never_dropped(self, table) -> None:
        """SR/XR/ER formulations must stay distinct from immediate release."""
        assert molecules("sr pevesca plus", table) == [
            "Pregabalin",
            "Methylcobalamin",
            "Alpha Lipoic Acid",
            "Pyridoxine",
            "Folic Acid",
        ]
        assert molecules("Glycomet SR", table) == ["Metformin"]
        assert lookup("Atorva SR", table) is None
        assert lookup("Telma ER", table) is None

    def test_hyphenated_ocr_and_pack_prefixes_resolve(self, table) -> None:
        assert molecules("TAB-GB-29 SR", table) == ["Methylcobalamin", "Pregabalin"]
        assert molecules("TAB-LOSAR 50 MG", table) == ["Losartan"]
        assert molecules("J. Januvia 50", table) == ["Sitagliptin"]
        assert molecules("Jab. Glucomme", table) == ["Glimepiride", "Metformin"]
        assert molecules("P. Fluarix tetra.", table) == [
            "Influenza vaccine, quadrivalent, split-virion"
        ]
        assert molecules("Duolin LD respule & 5ml of N.S.", table) == [
            "Levosalbutamol",
            "Ipratropium bromide",
        ]
        assert molecules("INJECTION FLUARIX INFLUENZA", table) == [
            "Influenza vaccine, split-virion"
        ]
        assert molecules("ALPRAX 0.5 MG", table) == ["Alprazolam"]
        assert molecules("DOLO 650 MG", table) == ["Paracetamol"]
        assert molecules("PREVENAR 13 PFS", table) == ["Pneumococcal conjugate (13-valent)"]
        assert molecules("VAXIGRIP VIAL", table) == [
            "Influenza vaccine, quadrivalent, split-virion"
        ]
        assert molecules("ROTATEQ DOSE-1", table) == ["Rotavirus vaccine, live, oral, pentavalent"]
        assert molecules("HEXAXIM BOOSTER", table) == [
            "Diphtheria toxoid",
            "Tetanus toxoid",
            "Acellular pertussis",
            "Inactivated poliovirus",
            "Hepatitis B surface antigen",
            "Haemophilus influenzae type b conjugate",
        ]
        assert molecules("CIPROFLOXACIN 1G", table) == ["Ciprofloxacin"]
        assert molecules("CALPOL 250 MG/5 ML", table) == ["Paracetamol"]

    def test_combo_suffixes_and_multi_drug_lines_never_drop_second_ingredient(self, table) -> None:
        assert molecules("TAB ROSUVAS CP 10", table) == [
            "Rosuvastatin",
            "Aspirin",
            "Clopidogrel",
        ]
        assert molecules("CAP evion LC", table) == ["Vitamin E", "Levocarnitine"]
        assert molecules("Toba DM eye drops (Tobramycin + Dexamethasone)", table) == [
            "Tobramycin",
            "Dexamethasone",
        ]
        for unsafe in (
            "ROSUVAS ZZ 10",
            "EVION XX",
            "Q gold m 100",
            "Duolin -Id",
            "PAN L",
            "PAN 40 L",
            "PAN 40L",
            "RABLET L",
            "TELMA-L",
            "PAN G",
            "PAN 40 G",
            "PAN K",
            "PAN 40 K",
            "PAN UNIT",
            "PAN UNITS",
            "PAN MG",
            "PAN %",
            "losar and galvus met",
            "Calpol/Crocin drops",
            "Fluarix Tetra/Vaxigrip",
            "Tab. CCM (Calcium Citrate Malate + Vitamin D3 + Folic Acid)",
        ):
            assert lookup(unsafe, table) is None, f"expected refusal for {unsafe!r}"

    def test_is_non_medicine_handles_single_and_slash_vaccines(self, table, tmp_path) -> None:
        from src import db, meds
        from src.drugs import is_non_medicine

        assert lookup("Fluarix Tetra/Vaxigrip", table) is None
        assert is_non_medicine("Fluarix Tetra/Vaxigrip", table) is True
        assert is_non_medicine("Fluarix Tetra/Dolo 650", table) is False
        assert is_non_medicine("Dolo 650", table) is False
        assert is_non_medicine("BIPAP at night", table) is True
        assert is_non_medicine("Prevenar 13 PFS", table) is True

        con = db.connect(str(tmp_path / "t.db"))
        d1 = db.upsert_document(
            con,
            subject="Child Doe",
            source_path="vac.pdf",
            doc_type="prescription",
            doc_date="2026-05-26",
        )
        con.execute(
            """INSERT INTO medication_events
                 (document_id, subject, drug, event, effective, raw_text, entered_by, status)
               VALUES (?,'Child Doe',?,'prescribed','2026-05-26',?,'extractor','ok')""",
            (d1, "Fluarix Tetra/Vaxigrip", "Fluarix Tetra/Vaxigrip"),
        )
        con.execute(
            """INSERT INTO medication_events
                 (document_id, subject, drug, event, effective, raw_text, entered_by, status)
               VALUES (?,'Child Doe',?,'prescribed','2026-05-26',?,'extractor','ok')""",
            (d1, "Dolo 650", "Dolo 650"),
        )
        con.commit()
        assert [m.drug for m in meds.current(con, "Child Doe")] == ["Dolo 650"]


class TestWriteTimeGenericAndReconcileFixes:
    def test_ingest_populates_generic_only_for_corroborated_ok_rows(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import io

        from src import db, ingest
        from src.extractor import Discharge, Prescription
        from src.people import Person
        from src.validator import Verdict

        con = db.connect(str(tmp_path / "t.db"))
        people = {"Alice Doe": Person(folder="Alice", correspondent="Alice Doe", sex="female")}
        monkeypatch.setattr("src.people.load_people", lambda: people)
        monkeypatch.setattr("src.people.shared_name_tokens", lambda: {"doe"})
        monkeypatch.setattr("src.ingest.source_path", lambda rel: rel)
        real_open = open
        monkeypatch.setattr(
            "builtins.open",
            lambda path, mode="r", *a, **k: (
                io.BytesIO(b"%PDF-fake") if "b" in mode else real_open(path, mode, *a, **k)
            ),
        )

        monkeypatch.setattr(
            "src.extractor.extract_prescription",
            lambda *a, **k: Prescription(
                person="Alice Doe",
                source="Alice/2026-01-01 - Rx.pdf",
                model="test",
                patient={"name": "Alice Doe"},
                consultation={"date": "2026-01-01"},
                medications=[
                    {"drug": "Atorva", "strength": "40mg", "corroborated": True},
                    {"drug": "Ecosprin", "strength": "75mg", "corroborated": False},
                ],
                doc_verdict=Verdict(ok=True, hard=[], soft=[]),
                oracle_source="ocr",
            ),
        )
        ingest.ingest_prescription(con, "Alice/2026-01-01 - Rx.pdf", "Alice Doe")

        monkeypatch.setattr(
            "src.extractor.extract_discharge",
            lambda *a, **k: Discharge(
                person="Alice Doe",
                source="Alice/2026-02-01 - Discharge.pdf",
                model="test",
                patient={"name": "Alice Doe"},
                encounter={"discharged": "2026-02-01", "diagnoses": ["CAD"]},
                medications=[{"drug": "Tab. Rosuvas CV", "strength": "10mg"}],
                doc_verdict=Verdict(ok=True, hard=[], soft=[]),
                text_layer=True,
            ),
        )
        ingest.ingest_discharge(con, "Alice/2026-02-01 - Discharge.pdf", "Alice Doe")

        rows = con.execute(
            "SELECT drug, generic, status FROM medication_events ORDER BY id"
        ).fetchall()
        assert [(r["drug"], r["generic"], r["status"]) for r in rows] == [
            ("Atorva", "Atorvastatin", "ok"),
            ("Ecosprin", None, "review"),
            ("Tab. Rosuvas CV", None, "review"),
        ]

    def test_one_month_refill_is_long_term_and_reconciled(self, tmp_path) -> None:
        from src import db, meds

        m = Med(
            "Atorva",
            "Atorvastatin",
            "20mg",
            "0-0-1",
            "FOR 1 MONTH",
            "2025-01-01",
            "prescribed",
            "ok",
        )
        assert meds.is_long_term(m) is True

        con = db.connect(str(tmp_path / "t.db"))
        d1 = db.upsert_document(
            con,
            subject="Alice Doe",
            source_path="rx1.pdf",
            doc_type="prescription",
            doc_date="2025-01-01",
        )
        con.execute(
            """INSERT INTO medication_events
                 (document_id, subject, drug, generic, strength, frequency, duration,
                  event, effective, raw_text, entered_by, status)
               VALUES (?,?,?,?,?,?,?,'prescribed','2025-01-01','Atorva','extractor','ok')""",
            (d1, "Alice Doe", "Atorva", "Atorvastatin", "20mg", "0-0-1", "FOR 1 MONTH"),
        )
        con.commit()
        rec = meds.reconcile(con, "Alice Doe", d1)
        assert [x.drug for x in rec.started] == ["Atorva"]

    def test_reconcile_uses_pre_document_state_and_ignores_human_stops(self, tmp_path) -> None:
        from src import db, meds

        con = db.connect(str(tmp_path / "t.db"))
        d1 = db.upsert_document(
            con,
            subject="Alice Doe",
            source_path="rx1.pdf",
            doc_type="prescription",
            doc_date="2025-01-01",
        )
        d2 = db.upsert_document(
            con,
            subject="Alice Doe",
            source_path="rx2.pdf",
            doc_type="prescription",
            doc_date="2026-01-01",
        )
        d3 = db.upsert_document(
            con,
            subject="Alice Doe",
            source_path="rx3.pdf",
            doc_type="prescription",
            doc_date="2026-06-01",
        )

        # d1: Atorva 20mg 0-0-1, Ecosprin 75mg 0-1-0
        # d2: Atorva 40mg 0-0-1 (changed!), Ecosprin 75 mg 0–1–0 (formatted identically after norm!)
        # plus a human 'stopped' row carrying document_id=d2 that must NOT appear as incoming.
        # d3: Atorva 40mg repeated later (must NOT hide Atorva 20mg when reconciling d2!).
        events = [
            (
                d1,
                "Atorva",
                "Atorvastatin",
                "20mg",
                "0-0-1",
                "prescribed",
                "2025-01-01",
                "extractor",
            ),
            (d1, "Ecosprin", "Aspirin", "75mg", "0-1-0", "prescribed", "2025-01-01", "extractor"),
            (
                d2,
                "Atorva",
                "Atorvastatin",
                "40mg",
                "0-0-1",
                "prescribed",
                "2026-01-01",
                "extractor",
            ),
            (
                d2,
                "Ecosprin",
                "Aspirin",
                "75 mg",
                "0\u20131\u20130",
                "prescribed",
                "2026-01-01",
                "extractor",
            ),
            (d2, "OldMed", None, None, None, "stopped", "2026-01-01", "human"),
            (
                d3,
                "Atorva",
                "Atorvastatin",
                "40mg",
                "0-0-1",
                "prescribed",
                "2026-06-01",
                "extractor",
            ),
        ]
        for doc_id, drug, generic, strength, freq, ev, eff, by in events:
            con.execute(
                """INSERT INTO medication_events
                     (document_id, subject, drug, generic, strength, frequency,
                      event, effective, raw_text, entered_by, status)
                   VALUES (?,?,?,?,?,?,?,?,?,?,'ok')""",
                (doc_id, "Alice Doe", drug, generic, strength, freq, ev, eff, drug, by),
            )
        con.commit()

        rec = meds.reconcile(con, "Alice Doe", d2)
        assert rec.started == []
        assert [(old.drug, new.strength) for old, new in rec.changed] == [("Atorva", "40mg")]
        assert [m.drug for m in rec.continued] == ["Ecosprin"]
        assert rec.stopped == []

        # Backward compatibility for routes.py encounter detail view: from_document
        # without `events=` still returns human stopped/continued rows tied to d2.
        all_doc_meds = meds.from_document(con, d2)
        assert [(m.drug, m.event) for m in all_doc_meds] == [
            ("Atorva", "prescribed"),
            ("Ecosprin", "prescribed"),
            ("OldMed", "stopped"),
        ]
