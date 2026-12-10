"""End-state checks on hand-made objects: each rule, then whole scenarios."""

import copy

import pytest

from copilot.evals.benchmark.checks import MISSING, leaves, matches, score
from copilot.evals.benchmark.scenario import SCENARIO_DIR, ExpectedObject, load_scenario

IDS = {"mug": "prod_1", "gone": None}


@pytest.mark.parametrize(
    ("expected", "actual", "ok"),
    [
        (1800, 1800, True),
        (1800, 180000, False),
        (20, 20.0, True),  # Stripe returns percentages as floats
        (1, True, False),  # a boolean is not a number
        (True, True, True),
        ("usd", "USD", False),
        ("usd", None, False),
        ({"$text": "Ceramic Mug"}, "  ceramic   MUG ", True),
        ({"$text": "Ceramic Mug"}, "Ceramic Mugs", False),
        ({"$includes": "mug"}, "Ceramic Mug", True),
        ({"$includes": "mug"}, "Cup", False),
        ({"$includes": "mug"}, None, False),
        ({"$ref": "mug"}, "prod_1", True),
        ({"$ref": "mug"}, {"id": "prod_1", "object": "product"}, True),  # expanded
        ({"$ref": "mug"}, "prod_2", False),
        ({"$ref": "gone"}, None, False),  # the referenced object was never created
        ({"$present": True}, "https://x", True),
        ({"$present": True}, None, False),
        ({"$present": False}, None, True),
        ({"$one_of": ["month", "year"]}, "year", True),
        ({"$one_of": ["month", "year"]}, "week", False),
        ({"$set": ["a", "b"]}, ["b", "a"], True),
        ({"$set": ["a", "b"]}, ["a", "b", "b"], False),
        ({"$set": ["a", "b"]}, ["a"], False),
        ({"$set": ["a"]}, "a", False),
        ({"interval": "month"}, {"interval": "month", "interval_count": 1}, True),
        ({"interval": "month"}, {"interval": "year"}, False),
        ({"interval": "month"}, None, False),
        ([{"up_to": 10}, {"up_to": None}], [{"up_to": 10, "x": 1}, {"up_to": None}], True),
        ([{"up_to": 10}, {"up_to": None}], [{"up_to": None}, {"up_to": 10}], False),  # ordered
        ([1, 2], {"object": "list", "data": [1, 2]}, True),  # a Stripe list object
        (
            {"$unordered": [{"amount": 7500}, {"amount": 1800}]},
            {"object": "list", "data": [{"amount": 1800}, {"amount": 7500}]},
            True,
        ),
        ({"$unordered": [{"amount": 7500}, {"amount": 1800}]}, [{"amount": 1800}] * 2, False),
        ({"products": [{"$ref": "mug"}]}, {"products": ["prod_1"]}, True),
    ],
)
def test_matches(expected, actual, ok):
    assert matches(expected, actual, IDS) is ok


def test_leaves_walk_mappings_but_keep_lists_and_matchers_whole():
    expect = {
        "name": {"$includes": "mug"},
        "recurring": {"interval": "month", "interval_count": 1},
        "tiers": [{"up_to": 10}],
    }
    assert [name for name, _ in leaves(expect)] == [
        "name",
        "recurring.interval",
        "recurring.interval_count",
        "tiers",
    ]


def expected(key, kind, **expect):
    return ExpectedObject(key=key, type=kind, expect=expect)


def by_name(result):
    return {(c.object, c.name): c for c in result.checks}


def test_a_correct_object_passes_every_check_and_the_count():
    result = score(
        [expected("mug", "product", name={"$includes": "mug"}, active=True)],
        {"product": [{"id": "prod_1", "name": "Ceramic Mug", "active": True}]},
    )
    assert result.full and (result.passed, result.total) == (3, 3)


def test_a_wrong_field_gives_partial_credit():
    result = score(
        [expected("p", "price", unit_amount=1800, currency="usd")],
        {"price": [{"id": "price_1", "unit_amount": 18, "currency": "usd"}]},
    )
    assert not result.full
    assert result.fraction == pytest.approx(2 / 3)
    failed = by_name(result)[("p", "unit_amount")]
    assert (failed.expected, failed.actual) == (1800, 18)


def test_a_missing_object_fails_all_its_checks_and_the_count():
    result = score([expected("p", "price", unit_amount=1800, currency="usd")], {})
    assert result.passed == 0 and result.total == 3
    assert by_name(result)[("p", "currency")].actual == MISSING
    assert by_name(result)[("count", "price")].actual == 0


def test_an_extra_object_fails_only_the_count():
    mug = {"id": "prod_1", "name": "Mug", "created": 1}
    result = score(
        [expected("mug", "product", name="Mug")],
        {"product": [mug, {"id": "prod_2", "name": "Mug", "created": 2}]},
    )
    assert not result.full
    assert [c.name for c in result.checks if not c.ok] == ["product"]


def test_an_object_of_an_unexpected_type_fails_its_count():
    result = score(
        [expected("mug", "product", name="Mug")],
        {"product": [{"id": "prod_1", "name": "Mug"}], "coupon": [{"id": "co_1"}]},
    )
    assert by_name(result)[("count", "coupon")].ok is False
    assert result.passed == 2 and result.total == 3


def test_no_expectations_and_no_objects_is_not_a_pass():
    assert score([], {}).full is False


def test_objects_are_paired_in_whichever_way_passes_most_checks():
    wanted = [
        expected("basic", "product", name={"$includes": "basic"}),
        expected("plus", "product", name={"$includes": "plus"}),
        expected("basic_price", "price", product={"$ref": "basic"}, unit_amount=1000),
        expected("plus_price", "price", product={"$ref": "plus"}, unit_amount=2500),
    ]
    found = {  # listed in the opposite order to the expectations
        "product": [{"id": "prod_plus", "name": "Plus"}, {"id": "prod_basic", "name": "Basic"}],
        "price": [
            {"id": "price_b", "product": "prod_plus", "unit_amount": 2500},
            {"id": "price_a", "product": "prod_basic", "unit_amount": 1000},
        ],
    }
    assert score(wanted, found).full


def test_a_price_on_the_wrong_product_fails_the_reference():
    wanted = [
        expected("basic", "product", name={"$includes": "basic"}),
        expected("plus", "product", name={"$includes": "plus"}),
        expected("plus_price", "price", product={"$ref": "plus"}, unit_amount=2500),
    ]
    found = {
        "product": [{"id": "prod_basic", "name": "Basic"}, {"id": "prod_plus", "name": "Plus"}],
        "price": [{"id": "price_b", "product": "prod_basic", "unit_amount": 2500}],
    }
    result = score(wanted, found)
    assert [(c.object, c.name) for c in result.checks if not c.ok] == [("plus_price", "product")]


def test_one_of_two_expected_objects_missing():
    wanted = [expected("basic", "product", name="Basic"), expected("plus", "product", name="Plus")]
    result = score(wanted, {"product": [{"id": "prod_plus", "name": "Plus"}]})
    assert by_name(result)[("plus", "name")].ok
    assert by_name(result)[("basic", "name")].actual == MISSING
    assert by_name(result)[("count", "product")].ok is False


# --- a whole scenario file: a correct end state passes, seeded mistakes fail ---

H4_CORRECT = {
    "product": [
        {"id": "prod_b", "name": "Basic", "active": True},
        {"id": "prod_p", "name": "Plus", "active": True},
    ],
    "price": [
        {"id": "price_b", "product": "prod_b", "unit_amount": 1000, "currency": "usd",
         "type": "recurring", "recurring": {"interval": "month", "interval_count": 1}},
        {"id": "price_p", "product": "prod_p", "unit_amount": 2500, "currency": "usd",
         "type": "recurring", "recurring": {"interval": "month", "interval_count": 1}},
    ],
    "coupon": [
        {"id": "co_1", "percent_off": 50.0, "duration": "repeating", "duration_in_months": 2,
         "applies_to": {"products": ["prod_p"]}},
    ],
    "promotion_code": [{"id": "promo_1", "code": "PLUS50", "active": True, "coupon": "co_1"}],
}  # fmt: skip


def h4():
    return load_scenario(SCENARIO_DIR / "H4.yaml").objects


def test_h4_correct_end_state_passes():
    assert score(h4(), H4_CORRECT).full


@pytest.mark.parametrize(
    ("kind", "index", "field", "value", "failing"),
    [
        ("price", 1, "unit_amount", 25, ("plus_price", "unit_amount")),
        ("price", 0, "currency", "eur", ("basic_price", "currency")),
        ("price", 0, "recurring", {"interval": "year", "interval_count": 1},
         ("basic_price", "recurring.interval")),
        ("coupon", 0, "duration", "forever", ("coupon", "duration")),
        ("coupon", 0, "applies_to", {"products": ["prod_b"]}, ("coupon", "applies_to.products")),
        ("coupon", 0, "applies_to", {"products": ["prod_b", "prod_p"]},
         ("coupon", "applies_to.products")),
        ("coupon", 0, "applies_to", None, ("coupon", "applies_to.products")),
        ("promotion_code", 0, "code", "plus50", ("code", "code")),
        ("promotion_code", 0, "coupon", "co_other", ("code", "coupon")),
    ],
)  # fmt: skip
def test_h4_seeded_mistakes_fail_the_right_check(kind, index, field, value, failing):
    found = copy.deepcopy(H4_CORRECT)
    found[kind][index][field] = value
    result = score(h4(), found)
    assert [(c.object, c.name) for c in result.checks if not c.ok] == [failing]
