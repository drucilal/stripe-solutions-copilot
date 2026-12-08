import pytest

from policy_gateway.redact import REDACTED, fingerprint, passes_luhn, redact, redact_text

# Built at run time so that no secret-shaped literal sits in the repository.
STRIPE_SECRET = "sk_" + "test_" + "51Abc" + "DEFghiJKL0123456789"
RESTRICTED = "rk_" + "live_" + "9zYxWvUtSrQpOnMl"
WEBHOOK = "whsec_" + "a1B2c3D4e5F6g7H8"
VISA = "4242424242424242"


@pytest.mark.parametrize(
    "key",
    [
        "Authorization",
        "api_key",
        "apiKey",
        "client_secret",
        "access_token",
        "approval_token",
        "password",
        "passwd",
        "cvc",
        "card_number",
        "account_number",
        "private_key",
    ],
)
def test_values_under_secret_looking_keys_are_replaced(key):
    assert redact({key: "anything at all"}) == {key: REDACTED}
    assert redact({"outer": [{key: {"nested": 1}}]}) == {"outer": [{key: REDACTED}]}


def test_ordinary_keys_and_values_are_kept():
    value = {"name": "Tea club", "unit_amount": 1500, "active": True, "metadata": {"run": "r1"}}
    assert redact(value) == value


def test_none_under_a_secret_key_stays_none():
    assert redact({"token": None}) == {"token": None}


@pytest.mark.parametrize(
    "secret, kept",
    [
        (STRIPE_SECRET, "sk_test_"),
        (RESTRICTED, "rk_live_"),
        (WEBHOOK, "whsec_"),
        ("sk-ant-" + "api03-abcDEF123456", "sk-ant-"),
        ("pi_3Abc_secret_" + "XyZ123abc", "pi_3Abc_secret_"),
    ],
)
def test_secrets_inside_text_are_replaced_and_the_prefix_is_kept(secret, kept):
    out = redact_text(f"before {secret} after")
    assert out == f"before {kept}{REDACTED} after"


def test_bearer_token_in_text():
    assert (
        redact_text("Authorization: Bearer abc.DEF-123_xyz") == f"Authorization: Bearer {REDACTED}"
    )


@pytest.mark.parametrize(
    "text",
    [
        VISA,
        "4242 4242 4242 4242",
        "4242-4242-4242-4242",
        "card 5555555555554444.",
        "378282246310005",
    ],
)
def test_card_numbers_are_replaced_and_keep_the_last_four(text):
    out = redact_text(text)
    digits = "".join(c for c in text if c.isdigit())
    assert digits not in out.replace(" ", "").replace("-", "")
    assert f"ending {digits[-4:]}" in out


@pytest.mark.parametrize(
    "text",
    [
        "4242424242424241",  # fails the checksum
        "1500",
        "order 20261207 ref 1234567",
        "prod_4242424242424242",  # part of an identifier
        "price_1QabcDEF and plink_1Qxyz",
        "pk_test_notSecretPublishableKey",
    ],
)
def test_things_that_only_look_a_bit_like_secrets_are_kept(text):
    assert redact_text(text) == text


def test_luhn():
    assert passes_luhn(VISA)
    assert not passes_luhn("4242424242424241")


def test_redact_does_not_change_its_input():
    original = {"headers": {"Authorization": "Bearer abcdefgh"}, "items": [STRIPE_SECRET]}
    copy = {"headers": {"Authorization": "Bearer abcdefgh"}, "items": [STRIPE_SECRET]}
    redacted = redact(original)
    assert original == copy
    assert STRIPE_SECRET not in str(redacted)
    assert "abcdefgh" not in str(redacted)


def test_non_string_values_pass_through():
    assert redact([1, 2.5, True, None, ("a", 1)]) == [1, 2.5, True, None, ["a", 1]]


def test_fingerprint_ignores_key_order_and_changes_with_content():
    assert fingerprint({"a": 1, "b": [1, 2]}) == fingerprint({"b": [1, 2], "a": 1})
    assert fingerprint({"a": 1}) != fingerprint({"a": 2})
    assert len(fingerprint({})) == 64
