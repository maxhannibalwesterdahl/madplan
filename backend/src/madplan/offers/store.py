"""Gemmer ugens tilbud og deres koblinger til varer, og henter dem hver dag.

Koblingen laves af reglerne (match.py) og, når ANTHROPIC_API_KEY er sat, af
Claude Haiku (ai.py):

    regler og Haiku enige         -> sikker
    kun Haiku                     -> sikker
    kun reglerne (Haiku sagde nej) -> vises ikke
    Haiku ikke sat op / fejlede   -> reglerne alene (sikker/usikker)

Haikus svar gemmes pr. tilbudsnavn (OfferVerdict), så et tilbud, der går igen,
ikke koster et nyt kald.
"""

import asyncio
import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, selectinload, sessionmaker

from ..catalog import Catalog
from ..config import local_now
from ..ingredients.matcher import key as item_key
from ..models import Ingredient, Offer, OfferMatch, OfferVerdict, Setting
from . import ai
from .match import match_offer
from .tjek import Offer as TjekOffer

log = logging.getLogger("madplan")

FETCHED_KEY = "offers_fetched_on"  # Setting (household 0): seneste dag med hentning
FETCH_HOUR = 6  # hentes efter kl. 6 dansk tid (ny avis udkommer om natten)


def _utc(value: str | datetime) -> datetime:
    """Tjek skriver "2026-09-24T22:00:00+0000". SQLite giver tidspunkter uden zone tilbage."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z").astimezone(timezone.utc)


def heading_key(heading: str) -> str:
    return item_key(heading)[:300]


@dataclass
class RefreshResult:
    offers: int
    matches: int
    asked_haiku: int
    haiku: bool


def _verdicts(session: Session, offers: list[TjekOffer], names: list[str], client=None) -> tuple[dict[str, set[str]] | None, int]:
    """Haikus varer pr. tilbudsnavn (fra gemte svar, ellers et nyt kald). None: brug reglerne."""
    cached = {v.key: set(json.loads(v.items)) for v in session.scalars(select(OfferVerdict))}
    todo: dict[str, TjekOffer] = {}
    for o in offers:
        k = heading_key(o.heading)
        if k not in cached:
            todo.setdefault(k, o)
    if todo:
        if client is None and not ai.available():
            return None, 0
        answers = ai.judge_offers([ai.OfferText(o.heading, o.description) for o in todo.values()], names, client)
        if answers is None:
            return None, 0
        for k, items in zip(todo, answers):
            session.add(OfferVerdict(key=k, items=json.dumps(sorted(items), ensure_ascii=False), model=ai.MODEL))
            cached[k] = items
    return cached, len(todo)


def refresh(session: Session, offers: list[TjekOffer], client=None, now: datetime | None = None) -> RefreshResult:
    """Erstatter de gemte tilbud med `offers` og kobler dem til varer."""
    now = now or datetime.now(timezone.utc)
    offers = [o for o in offers if _utc(o.run_till) > now]
    catalog = Catalog(session)
    ids = {i.name: i.id for i in session.scalars(select(Ingredient))}
    verdicts, asked = _verdicts(session, offers, sorted(ids), client)

    session.execute(delete(OfferMatch))
    session.execute(delete(Offer))
    session.flush()
    n_matches = 0
    for o in offers:
        row = Offer(
            id=o.id, dealer=o.dealer, heading=o.heading, description=o.description or "",
            price=o.price, pre_price=o.pre_price, size_from=o.size_from, size_to=o.size_to,
            unit=o.unit, pieces=o.pieces, run_from=_utc(o.run_from), run_till=_utc(o.run_till), fetched_at=now,
        )
        rules = {r.ingredient.name: r.confidence for r in match_offer(o.heading, catalog.matcher)}
        if verdicts is None:
            found = {name: (conf, "regel") for name, conf in rules.items()}
        else:
            judged = verdicts.get(heading_key(o.heading), set())
            found = {name: ("sikker", "begge" if name in rules else "haiku") for name in judged}
        for name, (conf, source) in found.items():
            if name in ids:
                row.matches.append(OfferMatch(ingredient_id=ids[name], confidence=conf, source=source))
                n_matches += 1
        session.add(row)
    session.commit()
    return RefreshResult(len(offers), n_matches, asked, verdicts is not None)


def fetch_and_refresh(sm: sessionmaker) -> RefreshResult:
    from .tjek import fetch_food_offers

    offers = fetch_food_offers()
    if not offers:
        # Tom avis er næsten altid en fejl hos kilden: behold de gemte tilbud.
        raise RuntimeError("Tjek svarede uden tilbud")
    with sm() as s:
        result = refresh(s, offers)
        row = s.get(Setting, (0, FETCHED_KEY))
        today = local_now().date().isoformat()
        if row is None:
            s.add(Setting(household_id=0, key=FETCHED_KEY, value=json.dumps(today)))
        else:
            row.value = json.dumps(today)
        s.commit()
    return result


def due(session: Session, now: datetime | None = None) -> bool:
    """Én hentning om dagen, efter kl. 6 (eller med det samme, hvis der aldrig er hentet)."""
    now = now or local_now()
    row = session.get(Setting, (0, FETCHED_KEY))
    if row is None:
        return True
    return json.loads(row.value) != now.date().isoformat() and now.hour >= FETCH_HOUR


async def run_forever(sm: sessionmaker, every: float = 15 * 60, first_delay: float = 60) -> None:
    """Henter Bilkas tilbud én gang om dagen, så længe appen kører. OFFERS=0 slår det fra.
    Fejl logges bare: uden nye tilbud bliver de gamle liggende, til de udløber."""
    if os.environ.get("OFFERS", "1") == "0":
        return
    await asyncio.sleep(first_delay)
    while True:
        try:
            with sm() as s:
                go = due(s)
            if go:
                r = await asyncio.to_thread(fetch_and_refresh, sm)
                log.info("hentede %d tilbud, %d koblinger til varer (Haiku: %s, %d nye vurderinger)",
                         r.offers, r.matches, "ja" if r.haiku else "nej", r.asked_haiku)
        except Exception:
            log.exception("tilbud kunne ikke hentes; prøver igen senere")
        await asyncio.sleep(every)


def active(session: Session, now: datetime | None = None) -> list[Offer]:
    """Tilbud, der gælder nu, med deres koblinger."""
    now = now or datetime.now(timezone.utc)
    rows = session.scalars(select(Offer).options(selectinload(Offer.matches))).all()
    return [o for o in rows if _utc(o.run_from) <= now < _utc(o.run_till)]

