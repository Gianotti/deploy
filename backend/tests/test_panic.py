from datetime import datetime, timezone

from app.services import panic as pn


def test_slug_matches_frontend():
    assert pn.slugify("Tienda Macro Ñandú", 3) == "tienda-macro-nandu"
    assert pn.slugify("¡¡!!", 7) == "7"


def test_expression_covers_www_and_keeps_well_known():
    e = pn.expression(["tienda.com", "api-x.avenida.com"])
    assert '"tienda.com" "www.tienda.com" "api-x.avenida.com" "www.api-x.avenida.com"' in e
    assert 'not starts_with(http.request.uri.path, "/.well-known/")' in e


def test_rule_body_and_ownership():
    b = pn.rule_body(4, "Macro", ["tienda.com"], "https://deploy.x.com/mantenimiento/macro")
    assert b["action"] == "redirect" and b["action_parameters"]["from_value"]["status_code"] == 302
    assert b["action_parameters"]["from_value"]["preserve_query_string"] is False
    assert pn.is_ours(b, 4) and not pn.is_ours(b, 40) and not pn.is_ours({"description": "otra"}, 4)
    assert pn.rule_state(None, b) == "missing"
    assert pn.rule_state(dict(b), b) == "active"
    assert pn.rule_state({**b, "enabled": False}, b) == "disabled"
    assert pn.rule_state({**b, "expression": "true"}, b) == "outdated"


def test_check_target():
    assert pn.check_target("", ["a.com"])
    assert pn.check_target("http://deploy.x.com", ["a.com"])
    assert "bucle" in pn.check_target("https://www.a.com", ["a.com"])
    assert pn.check_target("https://deploy.a.com/", ["a.com"]) is None      # a subdomain isn't cut
    assert pn.target_url("https://deploy.x.com/", "macro") == "https://deploy.x.com/mantenimiento/macro"


def test_confirm():
    assert pn.validate_confirm("  tienda   MACRO ", "Tienda Macro")
    assert not pn.validate_confirm("", "")
    assert not pn.validate_confirm("Macro", "Tienda Macro")


def test_chat_text_and_log():
    at = datetime(2026, 12, 28, 15, 4, tzinfo=timezone.utc)
    t = pn.chat_text(True, "Macro", ["a.com"], "ana@x.com", "defacement", at, ["b.com: error"], "https://d/security")
    assert "ACTIVADO" in t and "28/12 15:04 UTC" in t and "defacement" in t and "b.com: error" in t
    assert "desactivado" in pn.chat_text(False, "Macro", ["a.com"], "ana", "", at, [])
    log = pn.append_log([{"n": i} for i in range(pn.LOG_KEEP)], {"n": -1})
    assert log[0] == {"n": -1} and len(log) == pn.LOG_KEEP
