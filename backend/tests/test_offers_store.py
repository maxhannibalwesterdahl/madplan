"""Tilbud på indkøbslisten: gemning, Haiku-vurdering, visning og "Ikke dette tilbud".

Ingen net og ingen API-nøgle: Haiku er erstattet af en falsk klient."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_shopping import items, week  # noqa: F401  (fixture)

from madplan.models import Ingredient, OfferMatch, OfferVerdict, Setting
from madplan.offers import ai
from madplan.offers.store import due, refresh
from madplan.offers.tjek import Offer as TjekOffer

DATA = Path(__file__).parent / "data"
NOW = datetime.now(timezone.utc)
FMT = "%Y-%m-%dT%H:%M:%S+0000"


def offer(id, heading, price=10.0, days=6, start=-1, **kw):
    return TjekOffer(
        id=id, dealer="Bilka", heading=heading, description=kw.pop("description", ""), price=price,
        pre_price=None, size_from=kw.pop("size_from", None), size_to=kw.pop("size_to", None),
        unit=kw.pop("unit", None), pieces=kw.pop("pieces", None),
        run_from=(NOW + timedelta(days=start)).strftime(FMT), run_till=(NOW + timedelta(days=days)).strftime(FMT),
    )


class FakeClaude:
    """Svarer som Haiku ud fra en tabel: tilbudsnavn -> varer."""

    def __init__(self, table: dict[str, list[str]], stop_reason="end_turn", fail=False):
        self.table, self.stop_reason, self.fail, self.calls = table, stop_reason, fail, 0
        self.messages = self

    def parse(self, **kw):
        self.calls += 1
        if self.fail:
            raise RuntimeError("netværk")
        lines = kw["messages"][0]["content"].split("Tilbud:\n", 1)[1].splitlines()
        verdicts = []
        for line in lines:
            n, heading = line.split(". ", 1)
            heading = heading.split(" (", 1)[0]
            verdicts.append(ai._Verdict(n=int(n), items=self.table.get(heading, [])))
        return SimpleNamespace(stop_reason=self.stop_reason, parsed_output=ai._Answer(offers=verdicts))


@pytest.fixture
def db(app, client):
    with app.state.db.sessionmaker() as s:
        yield s


def _name(s, ingredient_id):
    return s.get(Ingredient, ingredient_id).name


def names(s):
    return {(m.offer.heading, _name(s, m.ingredient_id), m.confidence, m.source) for m in s.query(OfferMatch)}


# --- Haiku ------------------------------------------------------------------------

def test_judge_drops_unknown_names_and_keeps_order():
    fake = FakeClaude({"Dava danske frilandsæg": ["æg", "påfundet vare"], "Agurk": ["agurk"]})
    out = ai.judge_offers([ai.OfferText("Dava danske frilandsæg"), ai.OfferText("Agurk"), ai.OfferText("Fjernsyn")],
                          ["æg", "agurk"], fake)
    assert out == [{"æg"}, {"agurk"}, set()]


def test_judge_gives_up_on_unfinished_answer_or_error():
    assert ai.judge_offers([ai.OfferText("Agurk")], ["agurk"], FakeClaude({}, stop_reason="max_tokens")) is None
    assert ai.judge_offers([ai.OfferText("Agurk")], ["agurk"], FakeClaude({}, fail=True)) is None


def test_judge_without_key_is_off(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert ai.judge_offers([ai.OfferText("Agurk")], ["agurk"]) is None


# --- Gemning ------------------------------------------------------------------------

def test_rules_alone_without_haiku(db, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    r = refresh(db, [offer("a", "Agurk"), offer("b", "Matilde kakaoskummetmælk"), offer("c", "Gammel", days=-1)])
    assert (r.offers, r.haiku) == (2, False)  # det udløbne tilbud gemmes ikke
    assert names(db) == {("Agurk", "agurk", "sikker", "regel"), ("Matilde kakaoskummetmælk", "mælk", "usikker", "regel")}


def test_haiku_decides_and_is_remembered(db):
    fake = FakeClaude({"Agurk": ["agurk"], "Zucchi ekstra jomfru olivenolie": ["olivenolie"],
                       "Dava danske frilandsæg": ["æg"]})
    offers = [offer("a", "Agurk"), offer("b", "Matilde kakaoskummetmælk"),
              offer("c", "Zucchi ekstra jomfru olivenolie"), offer("d", "Dava danske frilandsæg")]
    r = refresh(db, offers, client=fake)
    assert (r.haiku, r.asked_haiku, fake.calls) == (True, 4, 1)
    assert names(db) == {
        ("Agurk", "agurk", "sikker", "begge"),  # enige
        ("Zucchi ekstra jomfru olivenolie", "olivenolie", "sikker", "begge"),  # usikker regel, Haiku siger ja
        ("Dava danske frilandsæg", "æg", "sikker", "haiku"),  # reglerne fandt den ikke
        # kakaomælk: reglerne gættede mælk, Haiku sagde nej -> vises ikke
    }
    assert db.query(OfferVerdict).count() == 4

    # Næste dag: samme tilbud plus ét nyt. Kun det nye vurderes.
    fake.table["Danske kartofler"] = ["kartofler"]
    r = refresh(db, offers + [offer("e", "Danske kartofler")], client=fake)
    assert (r.asked_haiku, fake.calls) == (1, 2)
    assert ("Danske kartofler", "kartofler", "sikker", "begge") in names(db)


def test_haiku_can_add_what_rules_missed(db):
    refresh(db, [offer("a", "Entrecotes eller ribeyes")], client=FakeClaude({"Entrecotes eller ribeyes": ["oksekød"]}))
    assert names(db) == {("Entrecotes eller ribeyes", "oksekød", "sikker", "haiku")}


def test_failed_haiku_falls_back_to_rules_and_retries_later(db):
    r = refresh(db, [offer("b", "Matilde kakaoskummetmælk")], client=FakeClaude({}, fail=True))
    assert r.haiku is False
    assert names(db) == {("Matilde kakaoskummetmælk", "mælk", "usikker", "regel")}
    assert db.query(OfferVerdict).count() == 0


def test_week_40_snapshot_with_rules(db, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    raw = json.loads((DATA / "bilka_food_offers_2026-09-28.json").read_text("utf-8"))
    rows = [TjekOffer(**{**o, "run_from": (NOW - timedelta(days=1)).strftime(FMT),
                         "run_till": (NOW + timedelta(days=6)).strftime(FMT)}) for o in raw]
    r = refresh(db, rows)
    assert r.offers == len(raw) and r.matches > 30


def test_due_once_a_day_after_six(db):
    morning = datetime(2026, 12, 8, 5, 0)
    assert due(db, morning)  # aldrig hentet
    db.add(Setting(household_id=0, key="offers_fetched_on", value=json.dumps("2026-12-07")))
    db.commit()
    assert not due(db, morning)
    assert due(db, morning.replace(hour=6))
    assert not due(db, datetime(2026, 12, 7, 12, 0))


# --- Indkøbslisten -------------------------------------------------------------------

def test_offers_on_the_list(app, client, week, db):  # noqa: F811
    refresh(db, [
        offer("k", "Hakket okse-, grise- eller grise/kalvekød", price=105, size_from=500, size_to=500, unit="g"),
        offer("m", "Matilde kakaoskummetmælk", price=12, size_from=1, unit="l"),
        offer("x", "Hakket oksekød ekstra", price=40, days=-1),  # udløbet
    ], client=FakeClaude({"Hakket okse-, grise- eller grise/kalvekød": ["hakket oksekød", "hakket svinekød"]}))
    client.post("/api/shopping/extras?today=2026-10-01", json={"text": "kaffe"})

    it = items(client.get("/api/shopping?today=2026-10-01").json())
    [o] = it["hakket oksekød"]["offers"]
    assert (o["heading"], o["price"], o["amount"], o["sure"]) == ("Hakket okse-, grise- eller grise/kalvekød", 105, "500 g", True)
    assert it["løg"]["offers"] == [] and it["kaffe"]["offers"] == []


def test_reject_offer_for_household_and_undo(app, client, week, db):  # noqa: F811
    refresh(db, [offer("a", "Agurk", price=5)], client=FakeClaude({"Agurk": ["agurk"]}))
    data = client.post("/api/shopping/extras?today=2026-10-01", json={"text": "agurk"}).json()
    ing = next(i for i in data["items"] if i["name"] == "agurk")
    assert [o["id"] for o in ing["offers"]] == ["a"]
    ing_id = next(i["id"] for i in client.get("/api/ingredients").json() if i["name"] == "agurk")

    data = client.post("/api/offers/a/reject?today=2026-10-01", json={"ingredient_id": ing_id}).json()
    assert items(data)["agurk"]["offers"] == []
    # Det samme tilbud næste uge (nyt id, samme navn) er stadig afvist.
    refresh(db, [offer("a2", "Agurk", price=4)], client=FakeClaude({"Agurk": ["agurk"]}))
    assert items(client.get("/api/shopping?today=2026-10-01").json())["agurk"]["offers"] == []

    # Fortryd
    data = client.post("/api/offers/a2/reject?today=2026-10-01", json={"ingredient_id": ing_id, "rejected": False}).json()
    assert [o["id"] for o in items(data)["agurk"]["offers"]] == ["a2"]
    assert client.post("/api/offers/findes-ikke/reject", json={"ingredient_id": ing_id}).status_code == 404


def test_reject_is_per_household(app, client, week, db):  # noqa: F811
    from conftest import add_user, login

    refresh(db, [offer("a", "Agurk")], client=FakeClaude({"Agurk": ["agurk"]}))
    ing_id = next(i["id"] for i in client.get("/api/ingredients").json() if i["name"] == "agurk")
    client.post("/api/offers/a/reject", json={"ingredient_id": ing_id})

    add_user(app, "anna", "Familie B")
    other = login(app, "anna")
    data = other.post("/api/shopping/extras", json={"text": "agurk"}).json()
    assert [o["id"] for o in items(data)["agurk"]["offers"]] == ["a"]
