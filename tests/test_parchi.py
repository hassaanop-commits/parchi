import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import parchi  # noqa: E402

EX = os.path.join(os.path.dirname(__file__), "..", "examples")


def load(name):
    with open(os.path.join(EX, name), encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def summary(o):
    return {
        "items": [[i.qty, i.name, i.color, i.size] for i in o.items],
        "total": o.total, "advance": o.advance, "delivery_charge": o.delivery_charge, "cod_amount": o.cod_amount,
        "payment": o.payment, "customer_name": o.customer_name, "phones": o.phones,
        "city": (o.address or {}).get("city"), "status": o.status, "issues": sorted(i.code for i in o.issues),
    }


@pytest.mark.parametrize("row", load("dev_orders.jsonl"), ids=lambda r: r["text"][:30])
def test_dev_orders(row):
    got = summary(parchi.parse_order(row["text"]))
    for key, want in row["expect"].items():
        assert got[key] == want, key


def test_doctest_in_module():
    import doctest
    assert doctest.testmod(parchi).failed == 0


def test_quantity_words_and_dozen():
    o = parchi.parse_order("teen shirt\nek darjan socks\ntotal 3000")
    assert [(i.qty, i.name) for i in o.items] == [(3, "shirt"), (12, "socks")]


def test_partial_advance_sets_cod_amount():
    o = parchi.parse_order("1 bag\ntotal 5000\n2000 advance jazzcash kar diya")
    assert (o.total, o.advance, o.cod_amount, o.payment) == (5000, 2000, 3000, "partial advance (jazzcash)")


def test_total_computed_from_unit_prices_and_delivery():
    o = parchi.parse_order("3 x Perfume @ 1200\nDelivery 250")
    assert o.total == 3850


def test_total_mismatch_is_flagged_with_question():
    o = parchi.parse_order("2 lawn suit @ 2500 each\ntotal 4500")
    issue = next(i for i in o.issues if i.code == "total_mismatch")
    assert "5,000" in issue.question_ur


def test_confirmation_message_lists_questions_when_info_missing():
    o = parchi.parse_order("2 kala kurta M\ntotal 4000")
    msg = o.confirmation_ur()
    assert "- 2 x Kurta (Black, size M)" in msg
    assert "Rider ke liye apna phone number bhej dein?" in msg
    assert o.status == "needs_info"


def test_cli_json(capsys):
    assert parchi.main(["--json", "1 cap\\ntotal 900\\nAli\\nHouse 3 Street 1 H-13 Islamabad\\n03001234567"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["status"] == "ready" and d["items"][0]["name"] == "cap"
