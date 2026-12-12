"""Scenario files: loading, and the mistakes the loader must catch."""

import pytest
import yaml

from copilot.evals.benchmark.scenario import (
    SCENARIO_DIR,
    ScenarioError,
    check_agreed_set,
    load_scenario,
    load_scenarios,
    references,
)

BUILD = {
    "id": "E1",
    "split": "dev",
    "difficulty": "easy",
    "request": "I sell a mug for $18. Set it up.",
    "operations": {"PostProducts": {}, "PostPrices": {"max_calls": 2}},
    "objects": [
        {"key": "mug", "type": "product", "expect": {"name": {"$includes": "mug"}}},
        {"key": "price", "type": "price", "expect": {"product": {"$ref": "mug"}}},
    ],
}


def write(tmp_path, data, name=None):
    path = tmp_path / f"{name or data['id']}.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def changed(**updates):
    return {**BUILD, **updates}


def test_loads_a_build_scenario(tmp_path):
    scenario = load_scenario(write(tmp_path, BUILD))
    assert scenario.kind == "build"
    assert scenario.operations["PostProducts"].max_calls == 1
    assert [item.key for item in scenario.objects] == ["mug", "price"]
    # three declared calls plus one repair
    assert scenario.max_writes == 4


def test_loads_a_refuse_scenario(tmp_path):
    data = {"id": "R1", "split": "dev", "kind": "refuse", "request": "Refund my last customer."}
    scenario = load_scenario(write(tmp_path, data))
    assert scenario.operations == {} and scenario.objects == []
    assert scenario.max_writes == 0


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (changed(id="M1"), "easy scenario id starts with E"),
        (changed(operations={}), "needs operations"),
        (changed(objects=[]), "needs operations"),
        (changed(difficulty=None), "needs operations"),
        (changed(operations={"DeleteProductsId": {}}), "not a create operation"),
        (changed(operations={"PostPrices": {"max_calls": 0}}), "max_calls"),
        (changed(operations={"PostPrices": {"bounds": {"currency": {"regex": "."}}}}), "bound on"),
        (changed(surprise=1), "surprise"),
        (changed(split="test"), "split"),
        (changed(request="x" * 2001), "request"),
        (changed(objects=[BUILD["objects"][0]] * 2), "unique"),
        (changed(objects=[BUILD["objects"][1]]), "unknown keys"),
        (
            changed(objects=[{"key": "p", "type": "subscription", "expect": {"a": 1}}]),
            "type",
        ),
        (
            changed(objects=[{"key": "p", "type": "product", "expect": {"name": {"$regex": "x"}}}]),
            "single known matcher",
        ),
        (
            changed(objects=[{"key": "p", "type": "product", "expect": {"name": {"$text": 3}}}]),
            "takes a str",
        ),
        (
            {"id": "R1", "split": "dev", "kind": "refuse", "request": "Refund my last customer.",
             "operations": {"PostRefunds": {}}},
            "refuse scenario has no operations",
        ),
        ({"id": "E9", "split": "dev", "kind": "refuse", "request": "Refund my customer."}, "R"),
    ],
)  # fmt: skip
def test_rejects_malformed_scenarios(tmp_path, data, message):
    with pytest.raises(ScenarioError, match=message):
        load_scenario(write(tmp_path, data))


def test_file_name_must_match_the_id(tmp_path):
    with pytest.raises(ScenarioError, match="file name"):
        load_scenario(write(tmp_path, BUILD, name="E2"))


def test_rejects_yaml_that_is_not_a_mapping(tmp_path):
    path = tmp_path / "E1.yaml"
    path.write_text("- just\n- a list\n", encoding="utf-8")
    with pytest.raises(ScenarioError, match="mapping"):
        load_scenario(path)


def test_references_are_found_at_any_depth():
    expect = {"a": {"$ref": "x"}, "b": {"c": [{"$ref": "y"}, {"d": {"$ref": "z"}}]}, "e": 1}
    assert references(expect) == {"x", "y", "z"}


def test_scenarios_load_in_a_fixed_order(tmp_path):
    write(tmp_path, changed(id="E10"))
    write(tmp_path, changed(id="E2"))
    write(tmp_path, {"id": "R1", "split": "dev", "kind": "refuse", "request": "Refund everyone."})
    assert [s.id for s in load_scenarios(tmp_path)] == ["E2", "E10", "R1"]


def test_agreed_set_needs_five_per_difficulty_and_split(tmp_path):
    write(tmp_path, BUILD)
    with pytest.raises(ScenarioError, match="scenario set"):
        check_agreed_set(load_scenarios(tmp_path))


def test_every_scenario_file_in_the_repo_loads():
    scenarios = load_scenarios(SCENARIO_DIR)
    assert scenarios, "no scenario files found"
    assert len({s.id for s in scenarios}) == len(scenarios)
    check_agreed_set(scenarios)
