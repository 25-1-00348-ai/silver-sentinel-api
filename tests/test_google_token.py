import pytest

from sentinel import google_token as g

NOW = 1_800_000_000
AUDIENCES = ["web-client-id"]


def claims(**changes):
    return {"iss": "https://accounts.google.com", "aud": "web-client-id", "sub": "123",
            "email": "rider@example.org", "email_verified": True, "name": "Rider One",
            "iat": NOW - 10, "exp": NOW + 3000, **changes}


def test_a_good_token_gives_the_identity():
    assert g.check(claims(), AUDIENCES, NOW) == {
        "sub": "123", "email": "rider@example.org", "name": "Rider One"}


def test_the_bare_issuer_and_a_list_of_audiences_are_accepted():
    assert g.check(claims(iss="accounts.google.com", aud=["other", "web-client-id"]),
                   AUDIENCES, NOW)


def test_a_missing_name_is_allowed_and_a_long_one_is_cut():
    assert g.check(claims(name=None), AUDIENCES, NOW)["name"] is None
    assert len(g.check(claims(name="x" * 300), AUDIENCES, NOW)["name"]) == 100


@pytest.mark.parametrize("changes", [
    {"iss": "https://evil.example"},
    {"aud": "someone-elses-client-id"},
    {"aud": None},
    {"email_verified": False},
    {"email_verified": None},
    {"iat": NOW - 301},          # too old: could be a copied token
    {"iat": NOW + 61},           # from the future
    {"iat": "yesterday"},
    {"iat": True},
    {"sub": ""},
    {"sub": None},
    {"email": None},
])
def test_a_token_that_fails_any_check_is_refused(changes):
    with pytest.raises(ValueError):
        g.check(claims(**changes), AUDIENCES, NOW)


def test_the_age_limits_are_inclusive():
    assert g.check(claims(iat=NOW - 300), AUDIENCES, NOW)
    assert g.check(claims(iat=NOW + 60), AUDIENCES, NOW)


def test_a_string_true_for_email_verified_is_accepted():
    assert g.check(claims(email_verified="true"), AUDIENCES, NOW)


def test_verify_turns_a_bad_signature_into_value_error(monkeypatch):
    from google.oauth2 import id_token

    def refuse(*args, **kwargs):
        raise ValueError("Could not verify token signature.")
    monkeypatch.setattr(id_token, "verify_oauth2_token", refuse)

    with pytest.raises(ValueError):
        g.verify("token", AUDIENCES)


def test_verify_reports_unreachable_keys_as_unavailable(monkeypatch):
    from google.auth.exceptions import TransportError
    from google.oauth2 import id_token

    def unreachable(*args, **kwargs):
        raise TransportError("no network")
    monkeypatch.setattr(id_token, "verify_oauth2_token", unreachable)

    with pytest.raises(g.Unavailable):
        g.verify("token", AUDIENCES)


def test_verify_checks_the_claims_after_the_signature(monkeypatch):
    import time

    from google.oauth2 import id_token
    monkeypatch.setattr(id_token, "verify_oauth2_token", lambda *a, **k: claims(
        iat=int(time.time()), aud="someone-elses-client-id"))

    with pytest.raises(ValueError):
        g.verify("token", AUDIENCES)
