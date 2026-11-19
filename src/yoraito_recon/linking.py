"""Data-driven discovery of how files link to each other (no header names involved).

Header-name rules ("Deal ID", "Settlement Date") break the moment an export renames a column. This module looks at
the VALUES instead:

* ``discover_keys`` - which column in one file shares its values with a column in another file? Two files that both
  carry the same booking / deal / invoice numbers are linked by that column, whatever it is called.
* ``apply_keys`` - make that column the transaction ``reference`` used by the matching engine and the totals.

Amount-like, low-variety (dates, statuses) and word-only columns (names) are never candidates, so a coincidental overlap of round
amounts or repeated dates cannot create a link. The column the parser already chose as the reference stays a candidate
and wins ties, so files that already work behave exactly as before.
"""

from __future__ import annotations

import re
from typing import Any

from .matching import _ordinal
from .parser import infer_dayfirst, normalize_date

MIN_SHARED = 5          # distinct shared values needed to call two columns "the same key"
MIN_OVERLAP = 0.5       # shared / distinct values of the smaller side
MIN_FILL = 0.5          # at least this share of rows must have a value
MIN_DISTINCT = 5
VIRTUAL = "(reference as read)"


def _norm(v: Any) -> str:
    return re.sub(r"[\s\-_/#.]+", "", str(v).strip().lower())


def _looks_like_amount(values: list[str]) -> bool:
    """Mostly numeric and short (or with decimals): an amount, not an identifier."""
    numeric = 0
    for v in values[:400]:
        s = v.replace(",", "").strip()
        try:
            float(s)
        except ValueError:
            continue
        if "." in s or len(s.lstrip("-")) <= 9:
            numeric += 1
    return numeric >= 0.9 * len(values[:400])


def _looks_like_date(values: list[str]) -> bool:
    sample = values[:200]
    dayfirst = infer_dayfirst(sample)
    return sum(1 for v in sample if _ordinal(normalize_date(v, dayfirst)) is not None) >= 0.7 * len(sample)


def _candidate_columns(rows: list[dict]) -> dict[str, set[str]]:
    """column name -> set of normalised values, for columns that could be identifiers."""
    n = len(rows)
    out: dict[str, set[str]] = {}
    if not n:
        return out
    # the reference the parser already chose
    refs = [_norm(r.get("reference") or "") for r in rows]
    refs = [v for v in refs if v]
    if len(set(refs)) >= MIN_DISTINCT and len(refs) >= MIN_FILL * n:
        out[VIRTUAL] = set(refs)
    columns: dict[str, list[str]] = {}
    for r in rows:
        for k, v in (r.get("raw_data") or {}).items():
            if v is not None and str(v).strip():
                columns.setdefault(k, []).append(str(v).strip())
    for k, vals in columns.items():
        if len(vals) < MIN_FILL * n:
            continue
        distinct = {_norm(v) for v in vals}
        if len(distinct) < MIN_DISTINCT or len(distinct) < 0.2 * len(vals):
            continue                                  # dates, statuses, categories
        if sum(len(v) for v in vals[:200]) / len(vals[:200]) < 4:
            continue
        if _looks_like_amount(vals) or _looks_like_date(vals):
            continue
        if sum(1 for v in vals[:400] if re.search(r"\d", v)) < 0.7 * len(vals[:400]):
            continue                                  # names and words are not identifiers: an ID contains digits
        out[k] = distinct
    return out


def discover_keys(sources: list[dict], txns: list[dict]) -> dict:
    """Find the columns that link the files.

    Returns ``{"keys": {source_id: column}, "links": [...], "notes": [...]}``. ``keys`` only lists sources whose
    best linking column is NOT the reference the parser already chose.
    """
    by_source: dict[str, list[dict]] = {s["id"]: [] for s in sources}
    for t in txns:
        if t["source_id"] in by_source:
            by_source[t["source_id"]].append(t)
    cols = {sid: _candidate_columns(rows) for sid, rows in by_source.items()}
    names = {s["id"]: s["name"] for s in sources}

    links = []
    for i, a in enumerate(sources):
        for b in sources[i + 1:]:
            best = None
            for ca, va in cols[_key(a)].items():
                for cb, vb in cols[_key(b)].items():
                    shared = len(va & vb)
                    overlap = shared / min(len(va), len(vb))
                    if shared < MIN_SHARED or overlap < MIN_OVERLAP:
                        continue
                    # ties go to the column the parser already chose
                    rank = (overlap * shared ** 0.5, (ca == VIRTUAL) + (cb == VIRTUAL))
                    if best is None or rank > best[0]:
                        best = (rank, ca, cb, shared, overlap)
            if best:
                links.append({"a": _key(a), "a_column": best[1], "b": _key(b), "b_column": best[2],
                              "shared": best[3], "overlap": round(best[4], 3)})

    keys: dict[str, str] = {}
    strength: dict[str, float] = {}
    notes: list[str] = []
    for l in links:
        for sid, col, other, ocol in ((l["a"], l["a_column"], l["b"], l["b_column"]), (l["b"], l["b_column"], l["a"], l["a_column"])):
            score = l["overlap"] * l["shared"] ** 0.5
            if score > strength.get(sid, 0):
                strength[sid] = score
                keys[sid] = col
    changed = {sid: col for sid, col in keys.items() if col != VIRTUAL}
    for l in links:
        ca = "the column read as reference" if l["a_column"] == VIRTUAL else f"'{l['a_column']}'"
        cb = "the column read as reference" if l["b_column"] == VIRTUAL else f"'{l['b_column']}'"
        if l["a_column"] != VIRTUAL or l["b_column"] != VIRTUAL:
            notes.append(f"Linked {names[l['a']]} {ca} with {names[l['b']]} {cb} "
                         f"({l['shared']:,} shared values, found from the data, not the column names).")
    return {"keys": changed, "links": links, "notes": notes}


def apply_keys(txns: list[dict], keys: dict[str, str]) -> None:
    """Set ``reference`` from the discovered column for the sources listed in ``keys`` (in place)."""
    if not keys:
        return
    for t in txns:
        col = keys.get(t["source_id"])
        if col:
            value = (t.get("raw_data") or {}).get(col)
            t["reference"] = "" if value is None else str(value).strip()


_TOKEN = re.compile(r"[A-Za-z0-9]{10,}")


def link_references_in_text(rows_by_source: list[list[dict]]) -> int:
    """Find one file's reference number written inside another file's description, and use it as that row's reference.

    A ledger often has no reference column but quotes the bank's reference in its narration ("... HDFCR520250424...").
    Any long token in a row's text that equals a reference held by a row of ANOTHER file becomes the row's reference, so
    the exact pass can use it (the exact pass still checks the amount and the date). Numeric references are also compared
    without their leading zeros ("0000509146032516" is written "509146032516" in the narration). Only rows without a
    reference of their own are changed. Returns how many rows were linked.
    """
    def forms(value: str) -> list[str]:
        n = _norm(value)
        out = [n]
        if n.isdigit() and n.lstrip("0") != n and len(n.lstrip("0")) >= 10:
            out.append(n.lstrip("0"))
        return out

    index: dict[str, tuple[int, str]] = {}          # normalised reference -> (source index, reference as written)
    clash: set[str] = set()
    for i, rows in enumerate(rows_by_source):
        for t in rows:
            ref = (t.get("reference") or "").strip()
            if len(_norm(ref)) < 10 or not any(c.isdigit() for c in ref):
                continue
            for f in forms(ref):
                if f in index and index[f][0] != i:
                    clash.add(f)                    # the same value is a reference in two files: leave it to the exact pass
                index.setdefault(f, (i, ref))
    linked = 0
    for i, rows in enumerate(rows_by_source):
        for t in rows:
            if (t.get("reference") or "").strip():
                continue
            hits = set()
            for tok in _TOKEN.findall(f"{t.get('vendor') or ''} {t.get('description') or ''}"):
                if not any(c.isdigit() for c in tok):
                    continue
                for f in forms(tok):
                    if f in index and f not in clash and index[f][0] != i:
                        hits.add(index[f][1])
            if len(hits) == 1:
                t["reference"] = next(iter(hits))
                linked += 1
    return linked + _link_unique_shared_tokens(rows_by_source, forms)


def _key(t: dict) -> str:
    return str(t.get("id") or id(t))


def _link_unique_shared_tokens(rows_by_source: list[list[dict]], forms) -> int:
    """No reference column anywhere? A long number that is written in exactly ONE row of each of two files (the same
    bank / UTR / RTGS number quoted in both narrations) is a very strong link: use it as the reference of both rows.
    A token seen in several rows of a file (a card number, a branch code) never links anything."""
    index: list[dict[str, list[dict]]] = []
    for rows in rows_by_source:
        idx: dict[str, list[dict]] = {}
        for t in rows:
            if (t.get("reference") or "").strip():
                continue
            seen = set()
            for tok in _TOKEN.findall(f"{t.get('vendor') or ''} {t.get('description') or ''}"):
                if not any(c.isdigit() for c in tok):
                    continue
                for f in forms(tok):
                    if f not in seen:
                        seen.add(f)
                        idx.setdefault(f, []).append(t)
        index.append(idx)
    partner: dict[str, set[str]] = {}
    token_of: dict[tuple[str, str], str] = {}
    for i in range(len(index)):
        for j in range(i + 1, len(index)):
            for f, rows_i in index[i].items():
                rows_j = index[j].get(f)
                if len(rows_i) == 1 and rows_j is not None and len(rows_j) == 1:
                    a, b = rows_i[0], rows_j[0]
                    partner.setdefault(_key(a), set()).add(_key(b))
                    partner.setdefault(_key(b), set()).add(_key(a))
                    token_of[(_key(a), _key(b))] = token_of[(_key(b), _key(a))] = f
    linked = 0
    by_id = {_key(t): t for rows in rows_by_source for t in rows}
    for a_id, others in partner.items():
        if len(others) != 1:
            continue                                  # ambiguous: leave it to the other passes
        b_id = next(iter(others))
        if partner.get(b_id) != {a_id}:
            continue
        a, b = by_id[a_id], by_id[b_id]
        if (a.get("reference") or "").strip() or (b.get("reference") or "").strip() or a_id > b_id:
            continue
        ref = token_of[(a_id, b_id)]
        a["reference"] = b["reference"] = ref
        linked += 2
    return linked
