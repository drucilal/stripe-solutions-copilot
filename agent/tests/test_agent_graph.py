import json

import pytest
from agent_fakes import (
    CREATED,
    DETAILS,
    DOCS,
    GOOD_PLAN,
    FakeModel,
    FakeRetriever,
    FakeStripe,
    FakeTools,
    chunk,
    design,
    plan,
    script,
)

from copilot.agent.graph import Deps, build_graph, references, resolve
from copilot.agent.operations import Operations, parameter_names, trim_details
from copilot.agent.retrievers import StripeDocsRetriever, search_all
from copilot.agent.schemas import PlanOutline, Rewrite, StepParameters
from copilot.agent.tools import ToolResult
from copilot.agent.verify import verify_object
from copilot.llm import ModelError

pytestmark = pytest.mark.anyio

SCENARIO = "A small business wants to sell one product on a monthly subscription."


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Rig:
    def __init__(self, tmp_path, *, tools=None, stripe=None, use_rewrite=True, **overrides):
        self.model = FakeModel(**script(**overrides))
        self.tools = tools or FakeTools()
        self.retriever = FakeRetriever()
        self.stripe = stripe
        self.graph = build_graph(
            Deps(
                model=self.model,
                retriever=self.retriever,
                tools=self.tools,
                operations=Operations(self.tools, tmp_path),
                stripe=stripe,
                use_rewrite=use_rewrite,
            )
        )

    async def run(self, scenario=SCENARIO, execute=True) -> dict:
        state = await self.graph.ainvoke(
            {"scenario": scenario, "execute": execute, "run_id": "run_20261207_test"}
        )
        return state["report"]

    @property
    def writes(self):
        return self.tools.named("stripe_api_write")


def stripe_with_everything() -> FakeStripe:
    tags = {"run_id": "run_20261207_test"}
    return FakeStripe(
        {
            "/v1/products/prod_1": {"id": "prod_1", "name": "Tea club",
                                    "description": "Monthly tea", "metadata": tags},
            "/v1/prices/price_1": {"id": "price_1", "currency": "usd", "product": "prod_1",
                                   "unit_amount": 1500, "recurring": {"interval": "month"},
                                   "metadata": tags},
            "/v1/payment_links/plink_1": {"id": "plink_1", "url": "https://buy.test/x",
                                          "metadata": tags},
            "/v1/payment_links/plink_1/line_items": {"object": "list", "data": [
                {"id": "li_1", "price": {"id": "price_1", "unit_amount": 1500}, "quantity": 1}]},
        }
    )  # fmt: skip


async def test_full_run_creates_tagged_objects_in_order_and_verifies_them(tmp_path):
    rig = Rig(tmp_path, stripe=stripe_with_everything())
    report = await rig.run()

    assert report["errors"] == []
    assert report["queries"] == ["payment link subscription", "recurring price"]
    assert rig.retriever.queries == report["queries"]
    assert [w["arguments"]["stripe_api_operation_id"] for w in rig.writes] == [
        "PostProducts",
        "PostPrices",
        "PostPaymentLinks",
    ]
    price = rig.writes[1]["arguments"]["parameters"]
    assert price["product"] == "prod_1"
    assert price["unit_amount"] == 1500
    link = rig.writes[2]["arguments"]["parameters"]
    assert link["line_items"] == [{"price": "price_1", "quantity": 1}]
    for number, write in enumerate(rig.writes, start=1):
        assert write["arguments"]["parameters"]["metadata"] == {
            "run_id": "run_20261207_test",
            "step": f"step_{number}",
        }
        assert write["key"] == f"run_20261207_test:step_{number}"
    assert [r["object_id"] for r in report["results"]] == ["prod_1", "price_1", "plink_1"]
    assert report["results"][2]["url"] == "https://buy.test/x"
    assert report["verified"] is True
    assert rig.stripe.paths == [
        "/v1/products/prod_1",
        "/v1/prices/price_1",
        "/v1/payment_links/plink_1",
        "/v1/payment_links/plink_1/line_items",
    ]


async def test_citations_point_at_pages_that_were_retrieved(tmp_path):
    report = await Rig(tmp_path).run(execute=False)
    retrieved = {source["url"] for source in report["sources"]}
    assert [c["url"] for c in report["design"]["citations"]] == [
        f"{DOCS}payment-links/create.md",
        f"{DOCS}billing/subscriptions/overview.md",
    ]
    assert {c["url"] for c in report["design"]["citations"]} <= retrieved


async def test_a_design_citing_an_unknown_source_is_retried_once_with_the_reason(tmp_path):
    rig = Rig(tmp_path, design=[design("S1", "S9"), design("S2")])
    report = await rig.run(execute=False)
    assert report["errors"] == []
    assert [c["source_id"] for c in report["design"]["citations"]] == ["S2"]
    second = [r for r in rig.model.requests if r["node"] == "design"][1]
    assert "not provided: ['S9']" in second["instructions"]


@pytest.mark.parametrize("bad", [design("S7"), design()])
async def test_a_design_that_stays_uncited_or_miscited_stops_the_run(tmp_path, bad):
    rig = Rig(tmp_path, design=[bad, bad])
    report = await rig.run()
    assert report["design"] is None
    assert "design rejected" in report["errors"][0]
    assert rig.writes == []
    assert rig.tools.calls == []


async def test_without_execute_nothing_is_written(tmp_path):
    rig = Rig(tmp_path)
    report = await rig.run(execute=False)
    assert len(report["plan"]) == 3
    assert rig.writes == []
    assert report["results"] == []
    assert report["verified"] is False


async def test_rewrite_can_be_switched_off(tmp_path):
    rig = Rig(tmp_path, use_rewrite=False)
    report = await rig.run(execute=False)
    assert report["queries"] == [SCENARIO]
    assert "rewrite" not in [r["node"] for r in rig.model.requests]


async def test_an_empty_rewrite_falls_back_to_the_scenario(tmp_path):
    report = await Rig(tmp_path, rewrite=[Rewrite(queries=["  ", ""])]).run(execute=False)
    assert report["queries"] == [SCENARIO]


async def test_at_most_three_queries_are_searched(tmp_path):
    rig = Rig(tmp_path, rewrite=[Rewrite(queries=["a", "b", "c", "d", "e"])])
    await rig.run(execute=False)
    assert rig.retriever.queries == ["a", "b", "c"]


@pytest.mark.parametrize("scenario", ["", "   ", "x" * 2001])
async def test_bad_scenarios_stop_at_intake(tmp_path, scenario):
    rig = Rig(tmp_path)
    report = await rig.run(scenario=scenario)
    assert report["errors"]
    assert rig.model.requests == []


async def test_a_model_failure_is_reported_not_raised(tmp_path):
    report = await Rig(tmp_path, rewrite=[ModelError("rewrite: refusal")]).run()
    assert report["errors"] == ["rewrite: refusal"]


async def test_only_create_operations_without_path_parameters_are_offered(tmp_path):
    rig = Rig(tmp_path)
    await rig.run(execute=False)
    outline_request = next(r for r in rig.model.requests if r["node"] == "plan_outline")
    assert "PostProducts" in outline_request["content"]
    assert "PostProductsId" not in outline_request["content"]
    assert "DeleteProductsId" not in outline_request["content"]


BAD_PLANS = [
    (plan(("PostRefunds", '{"charge": "ch_1"}')), "not offered"),
    (plan(("PostProducts", '{"description": "no name"}')), "missing required parameters"),
    (plan(("PostProducts", "not json")), "not valid JSON"),
    (plan(("PostProducts", '["name"]')), "must be a JSON object"),
    (plan(("PostPrices", '{"currency": "usd", "product": "$step_2.id"}')), "do not come before"),
    (plan(), "no steps"),
    (plan(("PostProducts", '{"name": "x", "active": true}')), "does not accept: ['active']"),
    (
        plan(("PostPrices", '{"currency": "usd", "recurring": {"interval": "month", "x": 1}}')),
        "does not accept: ['recurring.x']",
    ),
    (
        plan(("PostPaymentLinks", '{"line_items": [{"price": "p", "quantity": 1, "sku": "s"}]}')),
        "does not accept: ['line_items[].sku']",
    ),
    (plan(("PostProducts", '{"name": "x", "description": null}')), "null parameter"),
    (plan(("PostProducts", '{"name": "x", "tags": [{"a": null}]}')), "null parameter"),
    (plan(*[("PostProducts", '{"name": "x"}')] * 9), "more than 8 steps"),
]


@pytest.mark.parametrize("bad, message", BAD_PLANS)
async def test_an_invalid_plan_stops_the_run_before_any_write(tmp_path, bad, message):
    rig = Rig(tmp_path, plan=[bad])
    report = await rig.run()
    assert message in report["errors"][0]
    assert rig.writes == []


async def test_step_ids_must_be_in_order(tmp_path):
    wrong = GOOD_PLAN.model_copy(deep=True)
    wrong.steps[0].id = "step_7"
    report = await Rig(tmp_path, plan=[wrong]).run()
    assert "must have the id 'step_1'" in report["errors"][0]


async def test_an_outline_with_an_operation_that_was_not_offered_stops_the_run(tmp_path):
    outline = PlanOutline.model_validate(
        {"steps": [{"id": "step_1", "operation_id": "PostPayouts", "purpose": "p",
                    "parameter_names": []}]}
    )  # fmt: skip
    rig = Rig(tmp_path, plan_outline=[outline])
    report = await rig.run()
    assert "not offered" in report["errors"][0]
    assert rig.writes == []


async def test_the_planner_sees_trimmed_specifications_not_the_full_details(tmp_path):
    rig = Rig(tmp_path)
    await rig.run(execute=False)
    plan_request = next(r for r in rig.model.requests if r["node"] == "plan")
    assert "unused_3" in plan_request["content"]  # listed by name
    assert plan_request["content"].count("d" * 161) == 0  # no full descriptions
    assert "ask the user about tax" not in plan_request["content"]
    assert len(plan_request["content"]) < len(json.dumps(DETAILS)) / 3


async def test_a_refused_write_stops_the_run_and_is_not_repaired(tmp_path):
    tools = FakeTools([ToolResult(False, "", CREATED["PostProducts"]),
                       ToolResult(True, "Not approved (timeout). The call was not made.")])  # fmt: skip
    rig = Rig(tmp_path, tools=tools)
    report = await rig.run()
    assert len(rig.writes) == 2
    assert "step_2 failed" in report["errors"][0]
    assert [r["ok"] for r in report["results"]] == [True, False]
    assert "repair" not in [r["node"] for r in rig.model.requests]


async def test_an_unknown_outcome_is_never_sent_again(tmp_path):
    tools = FakeTools([ToolResult(True, "The call to the upstream server failed. If this...")])
    rig = Rig(tmp_path, tools=tools)
    await rig.run()
    assert len(rig.writes) == 1


async def test_a_rejected_call_is_repaired_once_with_a_new_key(tmp_path):
    tools = FakeTools(
        [
            ToolResult(True, "Invalid parameter: description is too long"),
            ToolResult(False, "", CREATED["PostProducts"]),
            ToolResult(False, "", CREATED["PostPrices"]),
            ToolResult(True, "Invalid parameter: line_items"),
        ]
    )
    rig = Rig(tmp_path, tools=tools,
              repair=[StepParameters(parameters_json='{"name": "Tea club"}')])  # fmt: skip
    report = await rig.run()
    assert [w["key"] for w in rig.writes] == [
        "run_20261207_test:step_1",
        "run_20261207_test:step_1:r1",
        "run_20261207_test:step_2",
        "run_20261207_test:step_3",
    ]
    assert rig.writes[1]["arguments"]["parameters"]["name"] == "Tea club"
    assert "description" not in rig.writes[1]["arguments"]["parameters"]
    # the second failure is not repaired: one repair per run
    assert "step_3 failed" in report["errors"][0]
    assert [r["node"] for r in rig.model.requests].count("repair") == 1


async def test_verification_reports_a_mismatch_and_a_missing_object(tmp_path):
    stripe = stripe_with_everything()
    stripe.objects["/v1/prices/price_1"]["unit_amount"] = 150
    del stripe.objects["/v1/payment_links/plink_1"]
    report = await Rig(tmp_path, stripe=stripe).run()
    product, price, link = report["verification"]
    assert product["ok"] is True
    bad = [check for check in price["checks"] if not check["ok"]]
    assert bad == [{"name": "unit_amount", "ok": False, "expected": 1500, "actual": 150}]
    assert link["found"] is False
    assert report["verified"] is False


async def test_usage_is_summed_over_every_model_call(tmp_path):
    report = await Rig(tmp_path).run(execute=False)
    assert [call["node"] for call in report["calls"]] == [
        "rewrite",
        "design",
        "plan_outline",
        "plan",
    ]
    assert report["usage"]["calls"] == 4
    assert report["usage"]["input_tokens"] == 400
    assert report["usage"]["cache_read_tokens"] == 2400
    assert report["usage"]["cost_usd"] == pytest.approx(0.004)


async def test_operation_details_are_fetched_once_and_then_read_from_disk(tmp_path):
    tools = FakeTools()
    first = await Operations(tools, tmp_path).details("PostProducts")
    second = await Operations(tools, tmp_path).details("PostProducts")
    assert first == second == DETAILS["PostProducts"]
    assert len(tools.named("stripe_api_details")) == 1
    assert (tmp_path / "details" / "PostProducts.json").exists()


@pytest.mark.parametrize("operation", ["../../etc/passwd", "Post Products", "", "a/b"])
async def test_odd_operation_ids_never_become_file_names(tmp_path, operation):
    from copilot.agent.operations import OperationError

    with pytest.raises(OperationError):
        await Operations(FakeTools(), tmp_path).details(operation)
    assert list(tmp_path.iterdir()) == []


def test_trim_keeps_required_and_wanted_parameters_and_names_the_rest():
    trimmed = trim_details(DETAILS["PostProducts"], {"description"})
    assert set(trimmed["parameters"]) == {"name", "description"}
    assert len(trimmed["parameters"]["name"]["description"]) == 160
    assert "metadata" in trimmed["other_parameters"]
    assert len(trimmed["other_parameters"]) == 31
    assert "llm_context" not in trimmed
    assert len(json.dumps(trimmed)) < len(json.dumps(DETAILS["PostProducts"])) / 5


def test_trim_keeps_enums_and_cuts_deep_nesting_to_names():
    recurring = trim_details(DETAILS["PostPrices"], {"recurring"})["parameters"]["recurring"]
    assert recurring["properties"]["interval"]["enum"] == ["day", "week", "month", "year"]
    assert recurring["properties"]["interval"]["required"] is True
    assert recurring["properties"]["deep"]["properties"]["a"]["properties"] == ["b"]
    items = trim_details(DETAILS["PostPaymentLinks"], set())["parameters"]["line_items"]["items"]
    assert set(items["properties"]) == {"price", "quantity"}


def test_parameter_names_carry_no_descriptions():
    names = parameter_names(DETAILS["PostPrices"])
    assert {"name": "currency", "type": "string", "required": True} in names
    assert all(set(entry) == {"name", "type", "required"} for entry in names)


def test_references_and_resolve():
    value = {"product": "$step_1.id", "items": [{"price": "$step_2.id"}], "note": "$step_x"}
    assert references(value) == {"step_1", "step_2"}
    ids = {"step_1": "prod_1", "step_2": "price_1"}
    assert resolve(value, ids) == {
        "product": "prod_1",
        "items": [{"price": "price_1"}],
        "note": "$step_x",
    }


async def test_stripe_docs_retriever_maps_results_and_skips_ones_without_a_url():
    tools = FakeTools()
    results = await StripeDocsRetriever(tools).search("how do payment links work", 5)
    assert [r.page_url for r in results] == [f"{DOCS}payment-links/create"]
    assert results[0].heading_path == "Create a payment link"
    assert tools.calls[0]["arguments"] == {"question": "how do payment links work"}


async def test_search_all_interleaves_and_removes_duplicates():
    a, b, c, d = (chunk(n, f"page-{n}", f"text {n}") for n in range(4))
    retriever = FakeRetriever({"q1": [a, b, c], "q2": [b, d]})
    merged = await search_all(retriever, ["q1", "q2"], 3)
    assert [r.chunk_id for r in merged] == [0, 1, 3]


def test_verify_rejects_an_id_that_could_change_the_path():
    stripe = FakeStripe({})
    result = {"step": "step_1", "path": "/v1/products", "object_id": "../refunds", "parameters": {}}
    assert verify_object(stripe, result, "run_1")["found"] is False
    assert stripe.paths == []


def test_verify_checks_the_run_tag():
    stripe = FakeStripe({"/v1/products/prod_1": {"id": "prod_1", "metadata": {"run_id": "other"}}})
    result = {"step": "step_1", "path": "/v1/products", "object_id": "prod_1", "parameters": {}}
    report = verify_object(stripe, result, "run_1")
    assert report["found"] is True
    assert report["ok"] is False


async def test_values_the_planner_chose_itself_are_reported_as_assumptions(tmp_path):
    report = await Rig(tmp_path).run(execute=False)
    assert report["assumptions"] == ["The price is 15.00 USD; the scenario gave none."]


async def test_an_unknown_parameter_in_a_repair_is_not_sent(tmp_path):
    tools = FakeTools([ToolResult(True, "Invalid parameter: description is too long")])
    rig = Rig(tmp_path, tools=tools,
              repair=[StepParameters(parameters_json='{"name": "Tea club", "active": true}')])  # fmt: skip
    report = await rig.run()
    assert len(rig.writes) == 1
    assert "step_1 failed" in report["errors"][0]


def test_unknown_parameters_are_found_at_any_depth_and_free_form_objects_are_left_alone():
    from copilot.agent.operations import unknown_parameters

    assert (
        unknown_parameters(DETAILS["PostProducts"], {"name": "x", "metadata": {"any": "k"}}) == []
    )
    assert unknown_parameters(
        DETAILS["PostPrices"], {"currency": "usd", "bogus": 1, "recurring": {"deep": {"zz": 1}}}
    ) == ["bogus", "recurring.deep.zz"]


async def test_line_items_are_read_from_their_own_endpoint_and_compared(tmp_path):
    stripe = stripe_with_everything()
    report = await Rig(tmp_path, stripe=stripe).run()
    assert "/v1/payment_links/plink_1/line_items" in stripe.paths
    link = report["verification"][2]
    names = {check["name"]: check["ok"] for check in link["checks"]}
    assert names["line_items.length"] is True
    assert names["line_items[0].price"] is True  # sent an id, got the expanded price
    assert names["line_items[0].quantity"] is True
    assert report["verified"] is True


@pytest.mark.parametrize(
    "items, failed",
    [
        ([{"price": {"id": "price_other"}, "quantity": 1}], "line_items[0].price"),
        ([{"price": {"id": "price_1"}, "quantity": 3}], "line_items[0].quantity"),
        ([], "line_items.length"),
        ([{"price": {"id": "price_1"}, "quantity": 1}] * 2, "line_items.length"),
    ],
)
async def test_a_wrong_line_item_fails_verification(tmp_path, items, failed):
    stripe = stripe_with_everything()
    stripe.objects["/v1/payment_links/plink_1/line_items"] = {"object": "list", "data": items}
    report = await Rig(tmp_path, stripe=stripe).run()
    bad = [c["name"] for c in report["verification"][2]["checks"] if not c["ok"]]
    assert bad == [failed]
    assert report["verified"] is False


async def test_a_list_that_cannot_be_read_back_fails_verification(tmp_path):
    stripe = stripe_with_everything()
    del stripe.objects["/v1/payment_links/plink_1/line_items"]
    report = await Rig(tmp_path, stripe=stripe).run()
    bad = [c["name"] for c in report["verification"][2]["checks"] if not c["ok"]]
    assert bad == ["line_items"]


def test_lists_inside_the_object_are_compared_in_place():
    body = {"id": "prod_1", "metadata": {"run_id": "run_1"}, "images": ["a", "b"]}
    stripe = FakeStripe({"/v1/products/prod_1": body})
    result = {"step": "step_1", "path": "/v1/products", "object_id": "prod_1",
              "parameters": {"images": ["a", "c"]}}  # fmt: skip
    report = verify_object(stripe, result, "run_1")
    assert [c["name"] for c in report["checks"] if not c["ok"]] == ["images[1]"]
    assert stripe.paths == ["/v1/products/prod_1"]


async def test_operation_search_normalizes_snake_case_resource_names(tmp_path):
    tools = FakeTools()
    ops = Operations(tools, tmp_path)
    found = await ops.search("create", "payment_link")
    assert [op["id"] for op in found] == ["PostPaymentLinks"]
    assert tools.named("stripe_api_search")[0]["arguments"]["resource"] == "payment link"
