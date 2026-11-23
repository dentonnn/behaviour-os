"""REPAIR-06 r13: the last three guidance surfaces, RED against 403a8fe.

The sticky operator-review annotation is already visible in the settlement,
claim and reward views, and it already derives the settle/claim guidance. The
status, history and recover next-action surfaces still present clean guidance
when an annotation exists. Each must reuse the same annotation-evidence helper
and instruct operator review; the existing wording remains where no annotation
exists.
"""

from __future__ import annotations

from behaviour_os.ports import FakeChainPort
from tests.support import MutableClock, at, make_engine

WALLET = "0xDenton0000000000000000000000000000000001"
DAY1 = "2026-11-18"
DAY2 = "2026-11-19"
DAY3 = "2026-11-20"
ANNOTATION = {
    "kind": "MISMATCH_STOP",
    "state": "MISMATCH",
    "reason": "WRONG_CHAIN_ID",
}


def _close_and_settle(engine, clock, chain, day: str, steps: int) -> None:
    quote = engine.place_stake(local_date=day, request_id=f"quote-{day}")
    chain.record_deposit(
        nonce=quote["round"]["nonce"],
        amount_wei=int(quote["quote_wei"]),
        tx_hash=f"0xdep-{day}",
        state="CONFIRMED",
        at=at(*[int(part) for part in day.split("-")], 12),
    )
    engine.place_stake(
        local_date=day, request_id=f"confirm-{day}", tx_hash=f"0xdep-{day}"
    )
    engine.check_in(local_date=day, steps=steps, request_id=f"ci-{day}")
    year, month, dom = (int(part) for part in day.split("-"))
    clock.set(at(year, month, dom + 1, 0, 1))
    engine.status(day)
    engine.settle(local_date=day, request_id=f"settle-{day}")


def _annotate(chain, day: str) -> None:
    chain._reload()
    chain._state["actions"][f"settle:{day}"]["operator_review"] = dict(ANNOTATION)
    chain._save()


def test_status_instructs_operator_review_when_an_annotation_exists(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_and_settle(engine, clock, chain, DAY1, 100)

    clean = engine.status(DAY1)
    assert "Operator review required" not in clean["next_action"], clean["next_action"]

    _annotate(chain, DAY1)
    engine.recover()
    annotated = engine.status(DAY1)

    assert annotated["settlement"]["operator_review"] == ANNOTATION, annotated
    assert "Operator review required" in annotated["next_action"], annotated
    assert "The day is frozen" not in annotated["next_action"], annotated


def test_history_instructs_operator_review_for_an_annotated_page(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    for day, steps in ((DAY1, 100), (DAY2, 100), (DAY3, 100)):
        _close_and_settle(engine, clock, chain, day, steps)

    _annotate(chain, DAY2)
    engine.recover()

    first = engine.history(DAY1, DAY3, page_size=1)
    assert [r["local_date"] for r in first["records"]] == [DAY1]
    assert first["has_more"] is True
    assert "Operator review required" not in first["next_action"], first["next_action"]

    second = engine.history(
        DAY1, DAY3, page_size=1, cursor=first["next_cursor"]
    )
    assert [r["local_date"] for r in second["records"]] == [DAY2]
    assert second["has_more"] is True
    assert second["records"][0]["settlement"]["operator_review"] == ANNOTATION
    assert "Operator review required" in second["next_action"], second["next_action"]
    assert "Request the next page" not in second["next_action"], second["next_action"]

    third = engine.history(
        DAY1, DAY3, page_size=1, cursor=second["next_cursor"]
    )
    assert [r["local_date"] for r in third["records"]] == [DAY3]
    assert third["has_more"] is False
    assert "Operator review required" not in third["next_action"], third["next_action"]
    assert "The requested range is complete." == third["next_action"], third


def test_recover_instructs_operator_review_over_multiple_annotations(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    for day, steps in ((DAY1, 100), (DAY2, 100)):
        _close_and_settle(engine, clock, chain, day, steps)

    _annotate(chain, DAY1)
    _annotate(chain, DAY2)

    recovered = engine.recover()

    assert "Operator review required" in recovered["next_action"], recovered
    assert (
        recovered["next_action"]
        != "Recovery reconciled chain actions and elapsed dates."
    ), recovered
