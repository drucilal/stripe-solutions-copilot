from pathlib import Path

import pytest

from policy_gateway.policy import ALLOW, APPROVE, DENY, READ, WRITE, PolicyError, load_policy

HEADER = "version: 1\ndefault: deny\nrules:\n"

HTTP_POLICY = (
    HEADER
    + """
  - name: read-anything-in-v1-products
    tool: api
    kind: read
    action: allow
    http: {method: verb, path: url}
    methods: [GET]
    paths: ["/v1/products", "/v1/products/{id:prod_}"]
  - name: create-product
    tool: api
    kind: write
    action: approve
    http: {method: verb, path: url}
    methods: [POST]
    paths: ["/v1/products"]
  - name: never-refund
    tool: api
    kind: write
    action: deny
    http: {method: verb, path: url}
    methods: [POST, DELETE]
    paths: ["/v1/refunds", "/v1/refunds/{id}"]
"""
)

OPERATION_POLICY = (
    HEADER
    + """
  - name: search
    tool: search_docs
    kind: read
    action: allow
  - name: create
    tool: api_write
    kind: write
    action: approve
    when:
      operation: [PostProducts, PostPrices]
  - name: update-product
    tool: api_write
    kind: write
    action: approve
    when:
      operation: PostProductsId
      parameters.id: "{id:prod_}"
  - name: hidden
    tool: send_money
    kind: write
    action: deny
"""
)


def test_unknown_tool_is_denied():
    decision = load_policy(OPERATION_POLICY).decide("delete_everything", {})
    assert decision.action == DENY
    assert decision.rule is None
    assert "no rule for tool" in decision.reason


def test_empty_policy_denies_everything():
    assert load_policy(HEADER + "  []\n").decide("anything", {}).action == DENY


def test_read_tool_is_allowed():
    decision = load_policy(OPERATION_POLICY).decide("search_docs", {"question": "x"})
    assert (decision.action, decision.kind, decision.rule) == (ALLOW, READ, "search")


def test_missing_arguments_are_treated_as_empty():
    assert load_policy(OPERATION_POLICY).decide("search_docs", None).action == ALLOW


def test_listed_operation_needs_approval():
    decision = load_policy(OPERATION_POLICY).decide("api_write", {"operation": "PostProducts"})
    assert (decision.action, decision.kind, decision.rule) == (APPROVE, WRITE, "create")


@pytest.mark.parametrize(
    "arguments",
    [
        {"operation": "PostRefunds"},
        {"operation": "postproducts"},
        {"operation": "PostProducts "},
        {"operation": " PostProducts"},
        {"operation": "PostProducts\n"},
        {"operation": "PostProducts\x00"},
        {"operation": ["PostProducts"]},
        {"operation": {"id": "PostProducts"}},
        {"operation": None},
        {"Operation": "PostProducts"},
        {},
        "PostProducts",
        ["PostProducts"],
    ],
)
def test_anything_but_an_exact_listed_operation_is_denied(arguments):
    assert load_policy(OPERATION_POLICY).decide("api_write", arguments).action == DENY


def test_condition_on_a_nested_id():
    policy = load_policy(OPERATION_POLICY)
    good = {"operation": "PostProductsId", "parameters": {"id": "prod_123", "name": "x"}}
    assert policy.decide("api_write", good).rule == "update-product"


@pytest.mark.parametrize(
    "identifier",
    [
        "../refunds",
        "prod_1/../../refunds",
        "prod_1%2F..%2Frefunds",
        "prod_1?x=1",
        "prod_1#x",
        "price_123",
        "prod_",
        "",
        123,
        None,
        ["prod_1"],
    ],
)
def test_an_id_that_could_change_the_path_does_not_match(identifier):
    policy = load_policy(OPERATION_POLICY)
    arguments = {"operation": "PostProductsId", "parameters": {"id": identifier}}
    assert policy.decide("api_write", arguments).action == DENY


def test_missing_nested_argument_does_not_match():
    policy = load_policy(OPERATION_POLICY)
    assert policy.decide("api_write", {"operation": "PostProductsId"}).action == DENY
    wrong_shape = {"operation": "PostProductsId", "parameters": "id=prod_1"}
    assert policy.decide("api_write", wrong_shape).action == DENY


def test_values_are_compared_with_their_type():
    policy = load_policy(
        HEADER + "  - {name: r, tool: t, kind: read, action: allow, when: {limit: [1]}}\n"
    )
    assert policy.decide("t", {"limit": 1}).action == ALLOW
    assert policy.decide("t", {"limit": True}).action == DENY
    assert policy.decide("t", {"limit": 1.0}).action == DENY
    assert policy.decide("t", {"limit": "1"}).action == DENY


def test_strictest_matching_rule_wins_whatever_the_order():
    rules = [
        "  - {name: wide, tool: t, kind: read, action: allow}\n",
        "  - {name: narrow, tool: t, kind: read, action: deny, when: {mode: [secret]}}\n",
        "  - {name: middle, tool: t, kind: read, action: approve, when: {mode: [secret, x]}}\n",
    ]
    for ordering in (rules, rules[::-1], [rules[1], rules[0], rules[2]]):
        policy = load_policy(HEADER + "".join(ordering))
        assert policy.decide("t", {"mode": "secret"}).rule == "narrow"
        assert policy.decide("t", {"mode": "x"}).rule == "middle"
        assert policy.decide("t", {"mode": "open"}).rule == "wide"


def test_a_matching_write_rule_makes_the_call_a_write():
    policy = load_policy(
        HEADER
        + "  - {name: r, tool: t, kind: read, action: deny}\n"
        + "  - {name: w, tool: t, kind: write, action: approve}\n"
    )
    decision = policy.decide("t", {})
    assert (decision.action, decision.kind) == (DENY, WRITE)


def test_http_rules_use_the_normalized_method_and_path():
    policy = load_policy(HTTP_POLICY)
    decision = policy.decide("api", {"verb": "get", "url": "/v1//products/?limit=3"})
    assert (decision.action, decision.kind) == (ALLOW, READ)
    assert decision.request.path == "/v1/products"
    assert decision.request.query == "limit=3"
    assert policy.decide("api", {"verb": "post", "url": "/v1/products/"}).action == APPROVE
    assert policy.decide("api", {"verb": "GET", "url": "/v1/products/prod_9"}).action == ALLOW


@pytest.mark.parametrize(
    "verb, url",
    [
        ("POST", "/v1/products/../refunds"),
        ("POST", "/v1/products/%2e%2e/refunds"),
        ("post", "/v1/%72efunds/"),
        ("DELETE", "/v1/refunds/re_1"),
        ("POST", "/v1/products%2F..%2Frefunds"),
        ("POST", "/v1/products/%252e%252e/refunds"),
        ("POST", "https://api.stripe.com/v1/products"),
        ("POST", "/v1/products/prod_1"),
        ("DELETE", "/v1/products"),
        ("PUT", "/v1/products"),
        ("GET", "/v1/customers"),
        ("GET", "/v1/products/price_1"),
        ("TRACE", "/v1/products"),
        ("POST", None),
        (None, "/v1/products"),
    ],
)
def test_http_bypass_attempts_are_denied(verb, url):
    assert load_policy(HTTP_POLICY).decide("api", {"verb": verb, "url": url}).action == DENY


def test_kind_of_an_unmatched_http_call_comes_from_its_method():
    policy = load_policy(HTTP_POLICY)
    assert policy.decide("api", {"verb": "DELETE", "url": "/v1/customers/cus_1"}).kind == WRITE
    assert policy.decide("api", {"verb": "GET", "url": "/v1/customers"}).kind == READ


def test_rejected_request_explains_why():
    decision = load_policy(HTTP_POLICY).decide("api", {"verb": "POST", "url": "/v1/a%2Fb"})
    assert decision.action == DENY
    assert decision.reason.startswith("request rejected")


def test_visibility_hides_tools_that_can_never_run():
    policy = load_policy(OPERATION_POLICY)
    assert policy.is_visible("search_docs")
    assert policy.is_visible("api_write")
    assert not policy.is_visible("send_money")
    assert not policy.is_visible("never_mentioned")


RULE = "  - {name: r, tool: t, kind: read, action: allow}\n"


@pytest.mark.parametrize(
    "text, message",
    [
        ("", "must be a mapping"),
        ("- a\n- b\n", "must be a mapping"),
        ("version: 1\ndefault: deny\nrules: [\n", "not valid YAML"),
        ("version: 2\ndefault: deny\nrules: []\n", "'version' must be 1"),
        ("version: 1\ndefault: allow\nrules: []\n", "'default' must be 'deny'"),
        ("version: 1\nrules: []\n", "'default' must be 'deny'"),
        ("version: 1\ndefault: deny\n", "'rules' must be a list"),
        ("version: 1\ndefault: deny\nrules: []\nextra: 1\n", "unknown top-level keys"),
        (HEADER + "  - just-a-string\n", "must be a mapping"),
        (HEADER + "  - {tool: t, kind: read, action: allow}\n", "needs a 'name'"),
        (HEADER + "  - {name: r, kind: read, action: allow}\n", "'tool' must be"),
        (HEADER + "  - {name: r, tool: t, action: allow}\n", "'kind' must be"),
        (HEADER + "  - {name: r, tool: t, kind: read, action: permit}\n", "'action' must be"),
        (HEADER + "  - {name: r, tool: t, kind: read, action: allow, extra: 1}\n", "unknown keys"),
        (HEADER + RULE + RULE, "duplicate rule names"),
        (HEADER + "  - {name: r, tool: t, kind: read, action: allow, when: {}}\n", "non-empty"),
        (HEADER + "  - {name: r, tool: t, kind: read, action: allow, when: {a: []}}\n", "value"),
        (
            HEADER + "  - {name: r, tool: t, kind: read, action: allow, when: {a: {b: 1}}}\n",
            "value",
        ),
        (
            HEADER + "  - {name: r, tool: t, kind: read, action: allow, when: {a..b: 1}}\n",
            "invalid",
        ),
        (
            HEADER + "  - {name: r, tool: t, kind: read, action: allow, when: {a: '{name}'}}\n",
            "is not '{id}'",
        ),
        (HEADER + "  - {name: r, tool: t, kind: read, action: allow, methods: [GET]}\n", "need an"),
    ],
)
def test_malformed_policies_are_rejected(text, message):
    with pytest.raises(PolicyError, match=message):
        load_policy(text)


def test_a_write_can_never_be_allowed_without_approval():
    with pytest.raises(PolicyError, match="write cannot be allowed"):
        load_policy(HEADER + "  - {name: w, tool: t, kind: write, action: allow}\n")


def http_rule(extra: str) -> str:
    return HEADER + "  - {name: h, tool: t, " + extra + "}\n"


@pytest.mark.parametrize(
    "extra, message",
    [
        (
            "kind: read, action: allow, http: {method: m, path: p}, methods: [GET, POST], "
            + "paths: ['/a']",
            "may only list GET and HEAD",
        ),
        (
            "kind: read, action: allow, http: {method: m}, methods: [GET], paths: ['/a']",
            "must name",
        ),
        ("kind: read, action: allow, http: {method: m, path: p}, paths: ['/a']", "'methods' must"),
        (
            "kind: read, action: allow, http: {method: m, path: p}, methods: [get], paths: ['/a']",
            "upper-case",
        ),
        ("kind: read, action: allow, http: {method: m, path: p}, methods: [GET]", "'paths' must"),
        (
            "kind: read, action: allow, http: {method: m, path: p}, methods: [GET], paths: ['/a/*']",
            "invalid segment",
        ),
    ],
)
def test_malformed_http_rules_are_rejected(extra, message):
    with pytest.raises(PolicyError, match=message):
        load_policy(http_rule(extra))


def test_http_rules_for_one_tool_must_use_the_same_arguments():
    text = (
        HEADER
        + "  - {name: a, tool: t, kind: read, action: allow, http: {method: m, path: p}, "
        + "methods: [GET], paths: ['/a']}\n"
        + "  - {name: b, tool: t, kind: read, action: allow, http: {method: m, path: other}, "
        + "methods: [GET], paths: ['/b']}\n"
    )
    with pytest.raises(PolicyError, match="disagree"):
        load_policy(text)


def test_the_stripe_sandbox_policy_loads_and_behaves():
    path = Path(__file__).parent.parent / "policies" / "stripe-sandbox.yaml"
    policy = load_policy(path)

    tags = {"run_id": "run_20261207_ab12", "step": "step_1"}

    def write(operation, metadata=tags, **parameters):
        parameters = {**parameters, "metadata": metadata}
        return policy.decide(
            "stripe_api_write", {"stripe_api_operation_id": operation, "parameters": parameters}
        )

    assert write("PostProducts", name="Tea").action == APPROVE
    assert write("PostPrices").action == APPROVE
    assert write("PostPaymentLinks").action == APPROVE
    for operation in ("PostRefunds", "PostProductsId", "DeleteProductsId", "PostPayouts", ""):
        assert write(operation).action == DENY
    # an object that is not tagged with its run and step cannot be created
    for metadata in (
        {},
        {"run_id": "run_1"},
        {"step": "step_1"},
        {"run_id": "x", "step": "step_1"},
    ):
        assert write("PostProducts", metadata=metadata).action == DENY
    untagged = {"stripe_api_operation_id": "PostProducts", "parameters": {"name": "Tea"}}
    assert policy.decide("stripe_api_write", untagged).action == DENY
    assert policy.decide("stripe_api_read", {"stripe_api_operation_id": "GetProducts"}).action == (
        ALLOW
    )
    assert policy.decide("search_stripe_documentation", {"question": "x"}).action == ALLOW
    for hidden in ("send_money", "transfer_money", "send_stripe_feedback", "stripe_analytics"):
        assert policy.decide(hidden, {}).action == DENY
        assert not policy.is_visible(hidden)
    # no rule in this file may let a write through without a person
    assert all(rule.action != ALLOW for rule in policy.rules if rule.kind == WRITE)
