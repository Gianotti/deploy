"""Unit tests for Google SSO claim checks (no network)."""

import pytest

from app.services.google_sso import avatar_from, check_claims, role_for, split_list

DOMAINS = ["avenida.com"]


def claims(**over):
    base = {"iss": "https://accounts.google.com", "email": "Ana.Perez@avenida.com", "email_verified": True,
            "hd": "avenida.com", "name": "Ana Pérez"}
    return {**base, **over}


def test_workspace_account_of_allowed_domain_is_accepted():
    assert check_claims(claims(), DOMAINS) == ("ana.perez@avenida.com", "Ana Pérez")
    assert check_claims(claims(name=""), DOMAINS)[1] == "ana.perez"


@pytest.mark.parametrize("bad", [
    {"hd": None, "email": "ana@gmail.com"},          # Gmail personal
    {"hd": "otra.com", "email": "ana@otra.com"},     # otro Workspace
    {"hd": None},                                    # email del dominio sin Workspace (cuenta Google "consumer")
    {"email_verified": False},
    {"iss": "evil.com"},
    {"email": ""},
])
def test_rejects_accounts_outside_the_domain(bad):
    with pytest.raises(ValueError):
        check_claims(claims(**bad), DOMAINS)


def test_no_allowed_domains_rejects_everyone():
    with pytest.raises(ValueError):
        check_claims(claims(), [])


def test_roles():
    admins = split_list(" Jefe@avenida.com ; otro@avenida.com")
    assert admins == ["jefe@avenida.com", "otro@avenida.com"]
    assert role_for("jefe@avenida.com", "reader", admins, "reader") == "admin"
    assert role_for("ana@avenida.com", None, admins, "reader") == "reader"
    assert role_for("ana@avenida.com", "comercial", admins, "reader") == "comercial"   # no se pisa un rol asignado


def test_avatar_only_from_https_picture():
    assert avatar_from({"picture": "https://lh3.googleusercontent.com/a/x=s96-c"}).startswith("https://lh3.")
    assert avatar_from({"picture": "http://x/y.png"}) is None
    assert avatar_from({"picture": "javascript:alert(1)"}) is None
    assert avatar_from({}) is None
