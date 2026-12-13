import pytest
from pydantic import SecretStr, ValidationError


def load_jwt_settings():
    # Import after the test environment is set up and ignore the local .env.
    from blog_marketplace.config import JWTSettings

    return JWTSettings(_env_file=None)


def test_jwt_secret_is_required(monkeypatch):
    monkeypatch.delenv("JWT_SECRET", raising=False)
    with pytest.raises(ValidationError) as failure:
        load_jwt_settings()
    (error,) = failure.value.errors(include_input=False)
    assert error["loc"] == ("jwt_secret",)
    assert error["type"] == "missing"


@pytest.mark.parametrize(
    "secret",
    [
        pytest.param("", id="empty"),
        pytest.param(" " * 40, id="only-spaces"),
        pytest.param("x" + " " * 31, id="padded-short-key"),
        pytest.param("\t" + "a" * 31 + "\n", id="padded-31-bytes"),
        pytest.param("a" * 31, id="ascii-31-bytes"),
        pytest.param("я" * 15 + "a", id="utf8-31-bytes"),
    ],
)
def test_jwt_secret_too_short(monkeypatch, secret):
    monkeypatch.setenv("JWT_SECRET", secret)
    with pytest.raises(ValidationError, match="JWT_SECRET.*32") as failure:
        load_jwt_settings()
    assert failure.value.errors(include_input=False)[0]["loc"] == ("jwt_secret",)


def test_invalid_jwt_secret_is_hidden_in_error_message(monkeypatch):
    secret = "private-test-value"
    monkeypatch.setenv("JWT_SECRET", secret)
    with pytest.raises(ValidationError) as failure:
        load_jwt_settings()
    assert secret not in str(failure.value)


@pytest.mark.parametrize(
    "secret",
    [
        pytest.param("a" * 32, id="ascii-32-bytes"),
        pytest.param("я" * 16, id="utf8-32-bytes"),
        pytest.param("a" * 33, id="over-32-bytes"),
        pytest.param(" " + "a" * 32 + " ", id="preserve-original-key"),
    ],
)
def test_valid_jwt_secret_is_preserved_and_masked(monkeypatch, secret):
    monkeypatch.setenv("JWT_SECRET", secret)
    settings = load_jwt_settings()
    assert isinstance(settings.jwt_secret, SecretStr)
    assert settings.jwt_secret.get_secret_value() == secret
    assert secret not in repr(settings)
