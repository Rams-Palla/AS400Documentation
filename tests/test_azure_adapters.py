import pytest


def test_durable_binding_registration():
    pytest.importorskip("azure.durable_functions")
    import function_app
    bindings = {f.get_function_name(): [b.type for b in f.get_bindings()]
                for f in function_app.app.get_functions()}
    assert "orchestrationTrigger" in bindings["documentation_orchestrator"]
    assert "durableClient" in bindings["control"]
    assert "activityTrigger" in bindings["record_phase"]


def test_entra_workflow_authentication_checks_audience_role_and_identity(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace

    jwt = pytest.importorskip("jwt")
    from cryptography.hazmat.primitives.asymmetric import rsa
    from app import security

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(security, "jwks", lambda tenant: SimpleNamespace(
        get_signing_key_from_jwt=lambda token: SimpleNamespace(key=key.public_key())))
    tenant = "11111111-1111-1111-1111-111111111111"
    audience = "api://22222222-2222-2222-2222-222222222222"
    monkeypatch.setenv("ENTRA_TENANT_ID", tenant)
    monkeypatch.setenv("WORKFLOW_AUDIENCE", audience)
    monkeypatch.setenv("WORKFLOW_CALLER_CLIENT_ID", "operator-client")
    valid = {"tid": tenant, "aud": audience, "exp": datetime.now(timezone.utc) + timedelta(minutes=1),
             "iss": f"https://login.microsoftonline.com/{tenant}/v2.0",
             "azp": "operator-client", "roles": ["Workflow.Invoke"], "idtyp": "app"}

    def authorized(**override):
        headers = {"Authorization": "Bearer " + jwt.encode({**valid, **override}, key, algorithm="RS256")}
        return security.workflow_principal(headers)

    assert authorized()
    assert not authorized(roles=[])
    assert not authorized(aud="wrong-audience")
    assert not authorized(azp="another-client")
    assert not authorized(scp="delegated")
