"""Måler Haikus tilbudsvurdering mod håndskrevet facit (kræver ANTHROPIC_API_KEY).

    python scripts/offer_ai_report.py tests/data/bilka_food_offers_2026-09-28.json tests/data/bilka_offer_matches.tsv

Sammenligner med reglerne alene (sikre og usikre) og med reglerne efterprøvet af Haiku.
"""

import json
import sys

from madplan.ingredients.matcher import RuleMatcher
from madplan.offers.ai import OfferText, judge_offers
from madplan.offers.match import match_offer

offers_path, labels_path = sys.argv[1], sys.argv[2]
expected: dict[str, set[str]] = {}
for line in open(labels_path, encoding="utf-8"):
    if line.startswith("#") or not line.strip():
        continue
    heading, names = line.rstrip("\n").split("\t")
    expected[heading] = {n.strip() for n in names.split(",") if n.strip()}

m = RuleMatcher()
raw = json.load(open(offers_path, encoding="utf-8"))
uniq = {o["heading"]: o for o in raw}
offers = [OfferText(h, o.get("description") or "") for h, o in sorted(uniq.items())]
verdicts = judge_offers(offers, sorted(m.by_name))
if verdicts is None:
    sys.exit("Haiku svarede ikke (mangler ANTHROPIC_API_KEY?)")
total = sum(len(s) for s in expected.values())


def score(label: str, found: dict[str, set[str]]) -> None:
    right = sum(len(f & expected.get(h, set())) for h, f in found.items())
    wrong = [(h, x) for h, f in found.items() for x in sorted(f - expected.get(h, set()))]
    print(f"{label:34} fundet {right}/{total}  forkerte {len(wrong)}")
    for h, x in wrong:
        print(f"    - {h} -> {x}")


rules = {o.heading: match_offer(o.heading, m) for o in offers}
ai = {o.heading: v for o, v in zip(offers, verdicts)}
score("Regler, kun sikre", {h: {r.ingredient.name for r in rs if r.confidence == "sikker"} for h, rs in rules.items()})
score("Regler, sikre + usikre", {h: {r.ingredient.name for r in rs} for h, rs in rules.items()})
score("Haiku alene", ai)
score("Regler efterprøvet af Haiku", {h: {r.ingredient.name for r in rs} & ai[h] for h, rs in rules.items()})
missed = [(h, x) for h, s in expected.items() for x in sorted(s - ai.get(h, set()))]
print("Haiku mangler:", missed)
