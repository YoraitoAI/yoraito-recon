"""Synthetic GL / bank data with known true matches, for measuring matching quality.

``make(n, seed, ...)`` returns ``(gl, bank, truth)`` where ``truth`` is the set of ``(gl_id, bank_id)`` pairs that are
really the same payment. Noise (all seeded, reproducible): bank dates 0-5 days late, vendor names in capitals, with
typos or as bank descriptors ("ACH PMT ACME"), references missing or with typos, amounts 1 cent off, repeated
"round" amounts that create ambiguity, and unmatched rows on both sides.
"""

from __future__ import annotations

import random
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from yoraito_recon.models import Transaction  # noqa: E402

VENDORS = [
    "Acme", "Globex", "Initech", "Umbrella", "Stark Industries", "Wayne Enterprises", "Hooli", "Pied Piper", "Aviato",
    "Raviga", "Soylent", "Initrode", "Dunder Mifflin", "Vandelay", "Bluth Company", "Cyberdyne", "Tyrell",
    "Massive Dynamic", "Oscorp", "LexCorp", "Gringotts", "Wonka", "Monsters Inc", "Prestige Worldwide",
    "Sterling Cooper", "Hanso", "Nakatomi", "Weyland", "Duff Beer", "Krusty Krab", "Los Pollos", "Gekko and Co",
    "Pendant Publishing", "Rekall", "Omni Consumer", "Spacely Sprockets", "Cogswell Cogs", "Planet Express",
    "Slate Rock", "Virtucon", "Tessier Ashpool", "Ollivanders", "Zorg Industries", "Buy n Large", "Ghostbusters Ltd",
    "Gladstone Farms", "Kwik E Mart", "Springfield Power",
]
SUFFIX = ["", " Inc", " LLC", " Ltd", " Corp", " Corporation", " Co"]


def typo(s: str, rng: random.Random) -> str:
    if len(s) < 4:
        return s
    i = rng.randrange(1, len(s) - 1)
    k = rng.random()
    if k < 0.4:
        return s[:i] + s[i + 1:]
    if k < 0.7:
        return s[:i] + s[i + 1] + s[i] + s[i + 2:] if i + 2 < len(s) else s
    return s[:i] + rng.choice("abcdefghijklmnop") + s[i + 1:]


def make(n: int, seed: int, ref_rate: float = 0.5, ref_typo: float = 0.15, vendor_noise: float = 0.5,
         unmatched: float = 0.08, round_amounts: float = 0.35):
    rng = random.Random(seed)
    base = date(2026, 1, 1)
    gl, bank, truth = [], [], set()
    common = [round(rng.uniform(20, 900), 2) for _ in range(12)]
    for i in range(n):
        v = rng.choice(VENDORS)
        amount = rng.choice(common) if rng.random() < round_amounts else round(rng.lognormvariate(6, 1), 2)
        d = base + timedelta(days=rng.randrange(0, 120))
        ref = f"INV-{10000 + i}"
        gv = v + rng.choice(SUFFIX)
        gid = f"g{i}"
        gl.append(Transaction(id=gid, source_id="GL", date=d.isoformat(), amount=amount, reference=ref, vendor=gv,
                              description=rng.choice(["Services", "Supplies", "Licence", "Hosting", "Consulting", "Equipment"])))
        if rng.random() < unmatched:
            continue
        shift = rng.choices([0, 1, 2, 3, 5], [50, 25, 12, 8, 5])[0]
        bv = gv
        r = rng.random()
        if r < vendor_noise * 0.4:
            bv = v.upper()
        elif r < vendor_noise * 0.7:
            bv = typo(v, rng)
        elif r < vendor_noise:
            bv = rng.choice(["ACH PMT ", "WIRE FROM ", "CARD PURCHASE ", ""]) + v.split()[0].upper()
        bref = ""
        if rng.random() < ref_rate:
            bref = ref
            if rng.random() < ref_typo:
                bref = typo(ref, rng)
        bamount = amount if rng.random() < 0.97 else round(amount + rng.choice([-0.01, 0.01]), 2)
        bid = f"b{i}"
        bank.append(Transaction(id=bid, source_id="BK", date=(d + timedelta(days=shift)).isoformat(), amount=bamount,
                                reference=bref, vendor=bv, description="Payment"))
        truth.add((gid, bid))
    for k in range(int(n * unmatched)):
        v = rng.choice(VENDORS)
        bank.append(Transaction(
            id=f"bx{k}", source_id="BK", date=(base + timedelta(days=rng.randrange(0, 120))).isoformat(),
            amount=rng.choice(common) if rng.random() < round_amounts else round(rng.lognormvariate(6, 1), 2),
            reference="", vendor=v + rng.choice(SUFFIX), description="Payment"))
    rng.shuffle(gl)
    rng.shuffle(bank)
    return gl, bank, truth
