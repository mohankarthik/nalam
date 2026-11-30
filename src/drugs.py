"""Indian brand name -> molecule. Display keeps the brand.

Three questions that a brand list alone cannot answer, and this can:

  "Is this patient on metformin?"  Possibly -- as TENEPRIDE M, GALVUS MET or
                               GLUCONORM G2. Three brands, one molecule.
  "Is anything duplicated?"    GLUCONORM G2 and GEMER are both
                               glimepiride+metformin. Two doctors, one drug,
                               twice the dose.
  "What class is this?"        CLOPILET is an antiplatelet. It matters whether
                               someone is on one after a stroke.

Display is "Metformin + Teneligliptin (TENEPRIDE M)": the generic first because
that is the drug, the brand kept because that is what is printed on the strip in
the cupboard and what the doctor wrote.

An UNCONFIRMED mapping is never used. Guessing a molecule is the most dangerous
thing this system could do, so an unknown brand keeps its brand name and goes to
review rather than acquiring a plausible-looking generic.

Matching safety rules (validated against full prod DB + LLM cache POC):
  1. Dosage-form/pack prefixes (`Tab.`, `Cap.`, `T.`, `Inj.`, etc.) are droppable,
     while release modifiers (`SR`, `XR`, `ER`, `CR`, `MR`, `LA`, `DR`, `XL`,
     `RETARD`) are NEVER dropped — sustained release is clinically distinct.
  2. Prefix matches require a non-letter boundary (`^K(?![A-Z])`), longest match
     wins.
  3. Trailing remainder after the matched brand key must contain ONLY pure
     strength/dosage-form/route noise (or verified parenthetical molecules
     matching the entry's own generics). Unrecognized letter suffixes (`CP`,
     `LC`, `DM`, `FORTE`, etc.) and multi-drug conjunctions are REFUSED so a
     combination drug can never silently lose its second active ingredient.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

from src import config

DRUGS = "data/drugs.json"

# Dosage-form prefixes doctors prepend. Not part of the brand.
#
# Indian prescriptions use single-letter shorthand -- "T. Glycomet GP1", "C.
# Becosules", "Inj. Monocef" -- and missing it means the brand is never found:
# "T. Glycomet GP1" does not start with "GLYCOMET", so it maps to nothing at all.
# The single letters require the dot, so a drug that merely begins with T or C is
# safe.
#
# IMPORTANT: Release modifiers (SR, XR, ER, CR, MR, LA, DR, XL, TR, PR, RETARD)
# are EXCLUDED from this regex so they are NEVER stripped.
_FORM_PREFIX_RE = re.compile(
    r"^(?:"
    r"(?:t|c|s|d|e|i|p|j)\.\s*"  # dotted single-letter shorthand (+ OCR P., J.)
    r"|(?:tab|tabs|tablet|tablets|cap|caps|capsule|capsules|inj|injection|"
    r"syp|syr|syrup|susp|suspension|oint|ointment|cream|drops|drop|neb|nebs|"
    r"nebulization|nebulisation|respule|respules|smartule|liq|liquid|"
    r"lotion|gel|powder|sachet|sachets|spray|wash|soap|shampoo|"
    r"ab|tap|typ|jab)(?:\.\s*|-\s*|:\s*|\s+)"  # verified OCR typos: ab/tap/typ/jab
    r")",
    re.IGNORECASE,
)

# Release modifiers that MUST NEVER be dropped or silently ignored in remainder.
_RELEASE_MOD_RE = re.compile(
    r"\b(?:SR|XR|ER|CR|MR|LA|DR|XL|TR|PR|RETARD|"
    r"SUSTAINED\s+RELEASE|EXTENDED\s+RELEASE|PROLONGED\s+RELEASE|MODIFIED\s+RELEASE)\b",
    re.IGNORECASE,
)

# Pure noise tokens allowed in the trailing remainder after brand key K.
# NOTE: Combination/strength-modifier tokens like FORTE, PLUS, DS, DSR, OD, BD,
# H, M, GP, CP, LC, DM, AV, CV, LD, AM are intentionally NOT here and are refused
# if not part of K itself.
_NOISE_FORM_ROUTE_WORDS = {
    "TAB",
    "TABS",
    "TABLET",
    "TABLETS",
    "CAP",
    "CAPS",
    "CAPSULE",
    "CAPSULES",
    "SYP",
    "SYR",
    "SYRUP",
    "SUSP",
    "SUSPENSION",
    "DROP",
    "DROPS",
    "EYE",
    "EAR",
    "NASAL",
    "ORAL",
    "TOPICAL",
    "WASH",
    "SHAMPOO",
    "SOAP",
    "CREAM",
    "OINT",
    "OINTMENT",
    "GEL",
    "LOTION",
    "SPRAY",
    "SOLUTION",
    "SOLN",
    "LIQ",
    "LIQUID",
    "NEB",
    "NEBS",
    "NEBULIZATION",
    "NEBULISATION",
    "RESPULE",
    "RESPULES",
    "SMARTULE",
    "SACHET",
    "SACHETS",
    "POWDER",
    "GRANULES",
    "INJ",
    "INJECTION",
    "INFUSION",
    "SUPP",
    "SUPPS",
    "SUPPOSITORY",
    "INHALER",
    "MDI",
    "ROTAHALER",
    "ROTACAP",
    "ROTACAPS",
    "TRANSHALER",
    "KWIK",
    "PEN",
    "PREFILLED",
    "SYRINGE",
    "PFS",
    "VIAL",
    "VIALS",
    "AMP",
    "AMPOULE",
    "AMPOULES",
    "DISPERSIBLE",
    "DT",
    "CHEWABLE",
    "EFFERVESCENT",
    "MOUTH",
    "DISSOLVING",
    "KID",
    "PAED",
    "PED",
    "PEDIATRIC",
    "PAEDIATRIC",
    "ADULT",
    "JUNIOR",
    "JR",
    "PLAIN",
    "IP",
    "BP",
    "USP",
    "AT",
    "NIGHT",
    "N/D",
    "P/V",
    "S/C",
    "SC",
    "IM",
    "IV",
    "PV",
    "I/M",
    "I/V",
}

# Join unambiguous multi-letter units (or %) ONLY when immediately preceded
# by a number token (e.g. "0 5 MG" -> "0 5MG", "100 UNITS" -> "100UNITS").
# Single-letter tokens (L, G, K, U) are intentionally excluded so FDC
# combination suffixes like "PAN L", "PAN 40 L", "RABLET L", "TELMA-L",
# "PAN 40 G", and "PAN 40 K" are always refused.
_SPACED_UNIT_RE = re.compile(
    r"\b(\d+(?:\.\d+)?)\s+((?:MG|MCG|UG|GM|GMS|ML|IU|UNITS?|MEQ|MMOL|MILLION|MU)\b|%)",
    re.IGNORECASE,
)

_STRENGTH_TOKEN_RE = re.compile(
    r"^\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?)?"
    r"(?:MG|MCG|UG|G|GM|GMS|ML|IU|UNITS?|U|K|%|MEQ|MMOL|MILLION|B|MU)?"
    r"(?:/(?:\d+(?:\.\d+)?)?(?:ML|MG|MCG|G|GM|HR|HRS|H))?$",
    re.IGNORECASE,
)

_GLUED_STRENGTH_FORM_RE = re.compile(
    r"^(\d+(?:\.\d+)?(?:MG|MCG|UG|G|GM|ML|IU|K|%))(TAB|TABS|TABLET|CAP|CAPS|CAPSULE|SYP|DROPS?)$",
    re.IGNORECASE,
)

_PAREN_SYNONYMS = {
    "vitamin d3": "cholecalciferol",
    "vit d3": "cholecalciferol",
    "vitamin c": "ascorbic acid",
    "folic acid": "folic acid",
    "modafinil": "modafinil",
    "domeperidone": "domperidone",
    "plain lispro": "insulin lispro",
    "formoterol fumarate": "formoterol",
    "caffeine citrate": "caffeine",
}


@dataclass(frozen=True)
class Drug:
    brand: str
    generic: list[str]
    drug_class: str
    confirmed: bool
    device: bool
    # GIVEN once, on a date -- a vaccine, or a monoclonal antibody injection. Not a
    # medicine anybody is "on". It stays in the log and in --history, because it
    # happened and when it happened matters; it never belongs in a list of what
    # someone is currently taking. A child was listed as currently on five vaccines.
    single_dose: bool = False

    @property
    def display(self) -> str:
        """'Metformin + Teneligliptin (TENEPRIDE M)'. Brand always kept."""
        if self.device:
            return f"{self.brand} [device, not a drug]"
        if not self.generic or not self.confirmed:
            return self.brand
        return f"{' + '.join(self.generic)} ({self.brand})"


def load_drugs() -> dict[str, dict]:
    return config.load(DRUGS)["drugs"]


def _key(printed: str) -> str:
    """Fold a printed drug name to a lookup key WITHOUT stripping release modifiers.

    'Tab. Pan - DSR' and 'TAB. PAN - DSR' and 'PAN' are not all the same drug:
    the DSR is a different formulation, and 'SR' is distinct from immediate
    release. So dosage-form prefixes are stripped (up to 3 stacked prefixes)
    while release modifiers and formulation suffixes are preserved.
    """
    name = (printed or "").strip()
    for _ in range(3):
        new_name = _FORM_PREFIX_RE.sub("", name, count=1)
        if new_name == name:
            break
        name = new_name.strip()
    # Punctuation is not identity: the table says FOLVITE-MB, the prescription
    # says FOLVITE MB, the strip says Folvite MB. Fold hyphens, dots and
    # underscores to spaces on BOTH sides so they compare equal.
    name = re.sub(r"[-_.]+", " ", name)
    name = re.sub(r"\s+", " ", name)
    return name.upper().strip(" .,-:")


def _is_pure_strength_or_form_noise(rem: str, single_dose: bool = False) -> tuple[bool, str]:
    """Validate that a trailing remainder contains ONLY strength/form/route noise."""
    rem = rem.strip(" .,-:;")
    if not rem:
        return True, "exact"

    # Strip trailing saline dilution vehicle like "& 5ml of N.S."
    rem_clean = re.sub(
        r"(?:^|\s)(?:&|\+|AND|WITH)\s+(?:\d+(?:/\d+)?(?:\.\d+)?\s*(?:ML|CC|L)\s+(?:OF\s+)?)?"
        r"(?:N\.?\s*S\.?|NS|NORMAL\s+SALINE)\b\.?",
        " ",
        rem,
        flags=re.IGNORECASE,
    ).strip()

    # Collapse dotted route abbreviations (folded "I.M." -> "I M") only as adjacent pairs.
    rem_clean = re.sub(r"\bI\s+M\b", "IM", rem_clean)
    rem_clean = re.sub(r"\bI\s+V\b", "IV", rem_clean)
    rem_clean = re.sub(r"\bS\s+C\b", "SC", rem_clean)
    rem_clean = re.sub(r"\bP\s+V\b", "PV", rem_clean)
    rem_clean = _SPACED_UNIT_RE.sub(r"\1\2", rem_clean)

    if single_dose:
        rem_clean = re.sub(
            r"\b(?:(?:1ST|2ND|3RD|4TH|BOOSTER)\s+DOSE|DOSE\s*\d+|BOOSTER)\b", " ", rem_clean
        ).strip()

    if not rem_clean:
        return True, "noise_ok"

    for tok in rem_clean.split():
        t = tok.strip(".,;:()[]{}")
        if not t:
            continue
        tu = t.upper()
        if tu in {"/", "&", "+", "AND", "WITH"}:
            return False, f"conjunction:{tu}"
        if _STRENGTH_TOKEN_RE.match(tu) or _GLUED_STRENGTH_FORM_RE.match(tu):
            continue
        if "/" in tu and tu not in {"N/D", "P/V", "S/C", "I/M", "I/V"}:
            parts = tu.split("/")
            if not all(_STRENGTH_TOKEN_RE.match(p) for p in parts if p):
                return False, f"slash_token:{tu}"
            continue
        if _RELEASE_MOD_RE.fullmatch(tu):
            return False, f"unmatched_release_modifier:{tu}"
        if tu in _NOISE_FORM_ROUTE_WORDS:
            continue
        return False, f"unrecognized_token:{tu}"

    return True, "noise_ok"


def _check_parentheticals(rem: str, entry: dict[str, Any]) -> tuple[str, Optional[str]]:
    """Verify parenthetical blocks carry only strength noise or known entry generics."""
    generics = [g.lower() for g in (entry.get("generic") or [])]

    def norm_mol(s: str) -> str:
        s = re.sub(r"\b\d+(?:\.\d+)?\s*(?:MG|MCG|G|ML|IU|%)\b", "", s, flags=re.I)
        s = re.sub(r"\b(?:TAB|TABLET|CAP|CAPSULE|DROP|DROPS|RESPULES?|SYRUP)\b", "", s, flags=re.I)
        s = re.sub(r"\s+", " ", s).strip().lower()
        return _PAREN_SYNONYMS.get(s, s)

    single_dose = bool(entry.get("single_dose"))
    for m in re.finditer(r"\(([^)]*)\)", rem):
        inner = m.group(1).strip()
        if not inner:
            continue
        ok, _ = _is_pure_strength_or_form_noise(inner, single_dose=single_dose)
        if ok:
            continue
        parts = [
            norm_mol(p) for p in re.split(r"\s*[+,]\s*|\s+AND\s+", inner, flags=re.I) if p.strip()
        ]
        if not parts:
            continue
        if not generics:
            return rem, f"paren_on_empty_generic:{inner}"
        for p in parts:
            if not p:
                continue
            if not any(p == g or p.startswith(g + " ") for g in generics):
                return rem, f"paren_unlisted_or_mismatch:{inner}"

    stripped = re.sub(r"\([^)]*\)", " ", rem)
    if "(" in stripped or ")" in stripped:
        return rem, f"unbalanced_paren:{rem.strip()}"
    return stripped, None


def lookup_with_reason(
    printed: str, table: Optional[dict[str, dict]] = None
) -> tuple[Optional[Drug], str]:
    """Map a printed drug name to its molecule, returning (Drug | None, reason)."""
    table = table if table is not None else load_drugs()
    key = _key(printed)
    if not key:
        return None, "empty"

    # Non-letter boundary ^K(?![A-Z]), longest folded key wins.
    candidates: list[tuple[str, str, dict]] = []
    for k, v in table.items():
        fk = _key(k)
        if not fk:
            continue
        if key == fk or (key.startswith(fk) and not key[len(fk)].isalpha()):
            candidates.append((k, fk, v))

    if not candidates:
        return None, "no_prefix_match"

    brand_k, brand_fk, entry = max(candidates, key=lambda item: len(item[1]))
    remainder = key[len(brand_fk) :].strip()

    if remainder:
        rem_no_paren, paren_err = _check_parentheticals(remainder, entry)
        if paren_err:
            return None, paren_err
        ok, noise_reason = _is_pure_strength_or_form_noise(
            rem_no_paren, single_dose=bool(entry.get("single_dose"))
        )
        if not ok:
            return None, noise_reason

    return (
        Drug(
            brand=printed.strip(),
            generic=list(entry.get("generic") or []),
            drug_class=str(entry.get("class") or ""),
            confirmed=bool(entry.get("confirmed")),
            device=bool(entry.get("device")),
            single_dose=bool(entry.get("single_dose")),
        ),
        "matched",
    )


def lookup(printed: str, table: Optional[dict[str, dict]] = None) -> Optional[Drug]:
    """Map a printed drug name to its molecule. None = not in the table or refused.

    Longest match first on a non-letter boundary, with strict trailing-remainder
    validation so combination suffixes and release modifiers are never dropped.
    """
    drug, _reason = lookup_with_reason(printed, table)
    return drug


def is_non_medicine(printed: str, table: Optional[dict[str, dict]] = None) -> bool:
    """Return True if printed names a device or single-dose vaccine (never 'currently taking').

    Also handles slash-separated alternatives like 'Fluarix Tetra/Vaxigrip':
    returns True only when every non-empty component resolves to a device or
    single_dose entry, so a vaccine paired with a real drug is never hidden.
    """
    table = table if table is not None else load_drugs()
    d = lookup(printed, table)
    if d is not None:
        return bool(d.device or d.single_dose)
    if "/" in (printed or ""):
        parts = [p.strip() for p in printed.split("/") if p.strip()]
        if len(parts) >= 2:
            resolved = [lookup(p, table) for p in parts]
            return all(r is not None and (r.device or r.single_dose) for r in resolved)
    return False


def molecules(printed: str, table: Optional[dict[str, dict]] = None) -> list[str]:
    """The molecules in a printed drug, or [] if unknown/unconfirmed."""
    d = lookup(printed, table)
    if d is None or not d.confirmed or d.device:
        return []
    return d.generic
