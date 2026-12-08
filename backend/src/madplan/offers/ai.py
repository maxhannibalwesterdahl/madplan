"""Claude Haiku vurderer, hvilke varer et tilbud dækker.

Regelmatcheren (match.py) finder kandidater ud fra ordene, men tager fejl på
mærkenavne og sammensatte produkter ("Matilde kakaoskummetmælk" -> mælk,
"Kaffe med kage" -> kaffe). Haiku får ugens tilbud og hele varelisten i ét kald
og svarer for hvert tilbud, hvilke varer det reelt er.

Kræver ANTHROPIC_API_KEY. Uden nøgle (eller hvis kaldet fejler) svarer
`judge_offers` med None, og appen bruger reglerne alene.

Der sendes kun Bilkas offentlige tilbudstekster og den fælles vareliste.
"""

import logging
import os
from dataclasses import dataclass

from pydantic import BaseModel

log = logging.getLogger("madplan")

MODEL = "claude-haiku-5-5"
# Tilbud pr. kald: en hel uge (ca. 200) giver for langt et svar i ét stykke.
CHUNK = 70

SYSTEM = """Du hjælper en dansk familie med indkøbslisten. Du får ugens tilbud fra et supermarked og en liste over de varer, familien kan have på indkøbslisten.

For hvert tilbud: angiv de varer fra listen, som tilbuddet er et rigtigt køb for. Spørg dig selv: hvis "vare" står på indkøbslisten, kan familien så købe dette tilbud i stedet og være tilfreds?

Regler:
- Brug kun varenavne, der står ordret på listen. Find ikke på nye.
- Mærkenavne er ligegyldige: "Arla letmælk" er letmælk.
- Et tilbud med flere alternativer ("A, B eller C") kan dække flere varer. Medtag dem, der passer.
- Et fælles ord er ikke nok. Et produkt, der kun ligner varen, tæller ikke: smagsvarianter (jordbærskyr er ikke skyr), færdigretter og bagværk, der indeholder varen (en kyllingesandwich er ikke kylling), og drikke, der ikke er selve varen.
- Blandingsprodukter tæller ikke som de rene varer.
- Er du i tvivl, så udelad varen. Et forkert tilbud på listen er værre end et manglende.
- Non-food, pynt, elektronik og lignende: ingen varer.

Svar for hvert tilbud med dets nummer og en liste over varer (tom liste, hvis ingen)."""


class _Verdict(BaseModel):
    n: int
    items: list[str]


class _Answer(BaseModel):
    offers: list[_Verdict]


@dataclass(frozen=True)
class OfferText:
    heading: str
    description: str = ""


def available() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def _prompt(offers: list[OfferText], names: list[str]) -> str:
    lines = ["Varer på listen:", ", ".join(names), "", "Tilbud:"]
    for i, o in enumerate(offers, 1):
        desc = " ".join(o.description.split())[:160]
        lines.append(f"{i}. {o.heading}" + (f" ({desc})" if desc else ""))
    return "\n".join(lines)


def judge_offers(offers: list[OfferText], names: list[str], client=None) -> list[set[str]] | None:
    """Varerne for hvert tilbud, i samme rækkefølge. None: Haiku er ikke sat op
    eller svarede ikke, så kalderen skal bruge reglerne alene."""
    if not offers:
        return []
    if client is None:
        if not available():
            return None
        import anthropic

        client = anthropic.Anthropic()
    known = set(names)
    result: list[set[str]] = []
    try:
        for start in range(0, len(offers), CHUNK):
            part = offers[start:start + CHUNK]
            resp = client.messages.parse(
                model=MODEL,
                max_tokens=16000,
                system=SYSTEM,
                messages=[{"role": "user", "content": _prompt(part, names)}],
                output_format=_Answer,
            )
            if resp.stop_reason != "end_turn" or resp.parsed_output is None:
                log.warning("Haiku svarede ikke færdigt på tilbuddene (%s)", resp.stop_reason)
                return None
            by_n = {v.n: v.items for v in resp.parsed_output.offers}
            # Kun varer, der findes. Et tilbud, Haiku sprang over, får ingen varer.
            result += [{x for x in by_n.get(i, []) if x in known} for i in range(1, len(part) + 1)]
    except Exception:
        log.exception("Haiku-vurdering af tilbud fejlede; bruger reglerne alene")
        return None
    return result
