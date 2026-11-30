"""Regressions for unit conversion.

A 2021 report printed Vitamin D as "31.29 nmol/L" while the codebook keeps it in
ng/mL with a 30-80 range. Stored unconverted, that reading looks normal against
a scale it does not belong to. This is the single easiest way to put a
plausible, badly wrong number into a medical record.
"""

from __future__ import annotations

import pytest

from src.units import convert, display_unit_and_range, load_units


@pytest.fixture(scope="module")
def units() -> dict:
    return load_units()


class TestConversion:
    @pytest.mark.parametrize(
        "analyte, value, unit, expected",
        [
            ("Vitamin D", 31.29, "nmol/L", 12.53),  # the one that started this
            ("Platelet Count", 215.0, "10^3/uL", 215000.0),
            ("WBC", 6.8, "10^3/uL", 6800.0),
            ("T4", 8.08, "micg/dl", 103.99),
            ("Fasting Blood Sugar", 5.5, "mmol/L", 99.09),
        ],
    )
    def test_converts_to_codebook_units(
        self, units: dict, analyte: str, value: float, unit: str, expected: float
    ) -> None:
        got, _canonical, reason = convert(analyte, value, unit, units)
        assert reason is None
        assert got == pytest.approx(expected, rel=0.001)

    @pytest.mark.parametrize("unit", ["mg/dL", "mg/dl", "MG/DL", "mg / dL", "# mg/dl"])
    def test_unit_spelling_is_irrelevant(self, units: dict, unit: str) -> None:
        got, _canonical, reason = convert("Cholesterol", 170.0, unit, units)
        assert reason is None and got == 170.0

    @pytest.mark.parametrize(
        "analyte, value, unit, expected",
        [
            ("WBC", 7200.0, "cells/cumm", 7200.0),
            ("WBC", 7200.0, "cells/cu.mm", 7200.0),
            ("Platelet Count", 215000.0, "Cells /Cmm", 215000.0),
            ("WBC", 7200.0, "Cells/Cum", 7200.0),
            ("WBC", 7200.0, "cells/cum\nm", 7200.0),
            ("WBC", 7200.0, "cells/cum m", 7200.0),
            ("WBC", 6.8, "Thous/cumm", 6800.0),
            ("Platelet Count", 215.0, "Thous/\u00b5l", 215000.0),
            ("Platelet Count", 2.15, "Lakhs/Cum", 215000.0),
            ("Platelet Count", 215000.0, " # /cu.mm", 215000.0),
            ("RBC", 5.1, "million/cum", 5.1),
            ("RBC", 5.1, "Millions/cumm", 5.1),
            ("Haemoglobin", 13.4, "gm/dl", 13.4),
            ("Haemoglobin", 13.4, "gm%", 13.4),
            ("Haemoglobin", 13.4, "# g/dl", 13.4),
            ("Packed cell volume", 40.0, "# %", 40.0),
            ("Packed cell volume", 40.0, "%Vol", 40.0),
            ("TSH", 2.4, "\u00b5U/ml", 2.4),
            ("Erythrocyte Sedimentation Rate", 12.0, "mm at the end of 1 hour", 12.0),
        ],
    )
    def test_indian_lab_unit_foldings(
        self, units: dict, analyte: str, value: float, unit: str, expected: float
    ) -> None:
        got, _canonical, reason = convert(analyte, value, unit, units)
        assert reason is None, f"unexpected refusal for {analyte} {unit!r}: {reason}"
        assert got == pytest.approx(expected, rel=0.001)

    @pytest.mark.parametrize(
        "analyte, value, unit",
        [
            ("T4", 8.0, "ng/dL"),
            ("Vitamin D", 30.0, "pg/ml"),
            ("Haemoglobin", 80.0, "%"),
            ("Creatinine", 1.0, "mg/d!"),
        ],
    )
    def test_ambiguous_or_corrupted_units_still_refuse(
        self, units: dict, analyte: str, value: float, unit: str
    ) -> None:
        got, _canonical, reason = convert(analyte, value, unit, units)
        assert got is None
        assert reason and "unknown unit" in reason

    def test_matching_unit_passes_through(self, units: dict) -> None:
        got, canonical, reason = convert("HbA1c", 5.2, "%", units)
        assert (got, canonical, reason) == (5.2, "%", None)


class TestRefusal:
    """An unknown unit is never guessed. Guessing is how a value ends up 10x off."""

    def test_unknown_unit_refuses(self, units: dict) -> None:
        got, _canonical, reason = convert("Vitamin D", 31.29, "IU/mL", units)
        assert got is None
        assert reason and "unknown unit" in reason

    def test_missing_unit_refuses(self, units: dict) -> None:
        got, _canonical, reason = convert("Cholesterol", 170.0, "", units)
        assert got is None
        assert reason and "no unit" in reason

    def test_analyte_without_units_passes_through(self, units: dict) -> None:
        # Imaging measurements and ratios have no unit table entry. Nothing to
        # convert means nothing to get wrong.
        got, _canonical, reason = convert("EF", 60.0, "%", units)
        assert got == 60.0 and reason is None


class TestDisplayUnitAndRange:
    def test_converted_unit_and_scaled_range(self, units: dict) -> None:
        assert display_unit_and_range(
            "Platelet Count", 215000.0, "x10^3/uL", 150.0, 400.0, units
        ) == ("/uL", 150000.0, 400000.0)

    def test_canonical_unit_passes_through_unscaled(self, units: dict) -> None:
        assert display_unit_and_range("Haemoglobin", 13.4, "g/dL", 12.0, 15.5, units) == (
            "g/dL",
            12.0,
            15.5,
        )

    def test_qualitative_and_unnamed_and_unknown_unit_passthrough(self, units: dict) -> None:
        assert display_unit_and_range("Platelet Count", None, "x10^3/uL", 150.0, 400.0, units) == (
            "x10^3/uL",
            150.0,
            400.0,
        )
        assert display_unit_and_range(None, 215.0, "x10^3/uL", 150.0, 400.0, units) == (
            "x10^3/uL",
            150.0,
            400.0,
        )
        assert display_unit_and_range("Vitamin D", 31.29, "IU/mL", 10.0, 50.0, units) == (
            "IU/mL",
            10.0,
            50.0,
        )

    def test_legacy_unscaled_reclassified_row_keeps_printed_unit_and_range(
        self, units: dict
    ) -> None:
        assert display_unit_and_range(
            "Platelet Count", 215.0, "x10^3/uL", 150.0, 400.0, units, raw_value="215"
        ) == ("x10^3/uL", 150.0, 400.0)
