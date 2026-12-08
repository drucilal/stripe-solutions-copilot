import pytest

from policy_gateway.normalize import (
    NormalizedRequest,
    PathPattern,
    RequestRejected,
    normalize_method,
    normalize_path,
    normalize_request,
)


@pytest.mark.parametrize("raw", ["post", "Post", "POST", "pOsT"])
def test_method_case_is_normalized(raw):
    assert normalize_method(raw) == "POST"


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "TRACE",
        "POST ",
        " GET",
        "GET\n",
        "GET POST",
        "po\u017ft",  # long s: upper-cases to "POST" but is not what upstream receives
        None,
        7,
        ["GET"],
    ],
)
def test_unknown_or_odd_methods_are_rejected(raw):
    with pytest.raises(RequestRejected):
        normalize_method(raw)


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("/v1/products", "/v1/products"),
        ("/v1/products/", "/v1/products"),
        ("/v1/products///", "/v1/products"),
        ("/v1//products", "/v1/products"),
        ("/v1/./products", "/v1/products"),
        ("/v1/products/.", "/v1/products"),
        ("/v1/products/prod_123", "/v1/products/prod_123"),
        ("/", "/"),
    ],
)
def test_equivalent_spellings_give_the_same_path(raw, expected):
    assert normalize_path(raw) == (expected, "")


def test_path_case_is_kept_because_object_ids_are_case_sensitive():
    assert normalize_path("/v1/products/prod_AbC")[0] == "/v1/products/prod_AbC"
    assert normalize_path("/V1/Products")[0] == "/V1/Products"


def test_query_string_is_split_off_and_never_part_of_the_path():
    assert normalize_path("/v1/products?limit=3&active=true") == (
        "/v1/products",
        "limit=3&active=true",
    )
    assert normalize_path("/v1/products/?x=/v1/refunds") == ("/v1/products", "x=/v1/refunds")


# Each of these tries to look like a products call while reaching something else,
# or to look like something else while reaching refunds.
@pytest.mark.parametrize(
    "raw, expected",
    [
        ("/v1/products/../refunds", "/v1/refunds"),
        ("/v1/products/%2e%2e/refunds", "/v1/refunds"),
        ("/v1/products/%2E%2E/refunds", "/v1/refunds"),
        ("/v1/products/.%2e/refunds", "/v1/refunds"),
        ("/v1/products/../../v1/refunds/", "/v1/refunds"),
        ("/v1/%72efunds", "/v1/refunds"),
        ("/v1/%52efunds", "/v1/Refunds"),
        ("/%76%31/refunds", "/v1/refunds"),
        ("/v1/refunds/?", "/v1/refunds"),
        ("/v1/./refunds//", "/v1/refunds"),
    ],
)
def test_disguised_paths_resolve_to_what_they_reach(raw, expected):
    assert normalize_path(raw)[0] == expected


@pytest.mark.parametrize(
    "raw",
    [
        "/v1/products%2Frefunds",  # encoded slash
        "/v1/products%2frefunds",
        "/v1/products/%252e%252e/refunds",  # double-encoded dot segment
        "/v1/%2572efunds",  # double-encoded letter
        "/v1/products\\..\\refunds",  # backslash separators
        "/v1/products/%5c../refunds",
        "/v1/products/..;/refunds",  # path parameter trick
        "/v1/products;x=1",
        "/v1/products%00",
        "/v1/products%0a",
        "/v1/products\n",
        "/v1/products ",
        " /v1/products",
        "/v1/prod ucts",
        "/v1/products%20",
        "/v1/products%zz",  # malformed escape
        "/v1/products%",
        "/v1/\uff52efunds",  # full-width letter
        "/v1/refunds%c0%af",  # overlong encoding of a slash
        "/v1/products#/v1/refunds",
        "/v1/products?x=1#frag",
        "/../v1/refunds",  # climbs above the root
        "/v1/../../refunds",
        "v1/products",
        "",
        "?x=1",
        "https://api.stripe.com/v1/products",
        "//evil.example/v1/products",
        "/v1/products/@evil.example",
        "/v1/products:cancel",
        None,
        b"/v1/products",
        ["/v1/products"],
    ],
)
def test_ambiguous_paths_are_rejected(raw):
    with pytest.raises(RequestRejected):
        normalize_path(raw)


def test_normalize_request_returns_all_three_parts():
    assert normalize_request("post", "/v1/products/?expand[]=x") == NormalizedRequest(
        "POST", "/v1/products", "expand[]=x"
    )


def test_normalize_request_rejects_when_either_part_is_bad():
    with pytest.raises(RequestRejected):
        normalize_request("POST", "/v1/products%2F")
    with pytest.raises(RequestRejected):
        normalize_request("TRACE", "/v1/products")


def test_literal_pattern_matches_only_the_same_path():
    pattern = PathPattern.parse("/v1/products")
    assert pattern.matches("/v1/products")
    assert not pattern.matches("/v1/products/prod_1")
    assert not pattern.matches("/v1")
    assert not pattern.matches("/v1/Products")
    assert not pattern.matches("/v1/products_extra")


def test_id_placeholder_matches_exactly_one_segment():
    pattern = PathPattern.parse("/v1/products/{id}")
    assert pattern.matches("/v1/products/prod_123")
    assert not pattern.matches("/v1/products")
    assert not pattern.matches("/v1/products/prod_123/features")
    assert not pattern.matches("/v1/products/a.b")
    assert not pattern.matches("/v1/products/a-b")


def test_id_placeholder_with_a_prefix_does_not_match_other_words():
    pattern = PathPattern.parse("/v1/invoices/{id:in_}")
    assert pattern.matches("/v1/invoices/in_1Abc")
    # "create_preview" is a different API method that sits where an id would be
    assert not pattern.matches("/v1/invoices/create_preview")
    assert not pattern.matches("/v1/invoices/in_")
    assert not pattern.matches("/v1/invoices/xin_1")


def test_placeholder_in_the_middle_of_a_path():
    pattern = PathPattern.parse("/v1/subscriptions/{id:sub_}/discount")
    assert pattern.matches("/v1/subscriptions/sub_9/discount")
    assert not pattern.matches("/v1/subscriptions/sub_9")
    assert not pattern.matches("/v1/subscriptions/sub_9/other")


def test_root_pattern():
    assert PathPattern.parse("/").matches("/")
    assert not PathPattern.parse("/").matches("/v1")


@pytest.mark.parametrize(
    "path",
    ["/v1/products/../refunds", "/v1/products/%2e%2e/refunds", "/v1/products/..%2f..%2frefunds"],
)
def test_a_products_rule_never_matches_a_path_that_reaches_refunds(path):
    rule = PathPattern.parse("/v1/products/{id}")
    try:
        canonical, _ = normalize_path(path)
    except RequestRejected:
        return
    assert not rule.matches(canonical)
    assert PathPattern.parse("/v1/refunds").matches(canonical)


@pytest.mark.parametrize(
    "text",
    [
        "v1/products",
        "",
        "/v1/products/",
        "/v1//products",
        "/v1/*",
        "/v1/products/{id",
        "/v1/products/{name}",
        "/v1/products/{id:}",
        "/v1/products/{id:a/b}",
        "/v1/products/pre{id}",
        "/v1/../refunds",
        "/v1/./products",
        "/v1/prod ucts",
        "/v1/products?x=1",
        None,
    ],
)
def test_invalid_patterns_fail_when_the_policy_is_loaded(text):
    with pytest.raises(ValueError):
        PathPattern.parse(text)
