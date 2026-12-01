from functools import lru_cache

from .config import required


@lru_cache
def jwks(tenant):
    import jwt
    return jwt.PyJWKClient(f"https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys")


def validate_entra(token, tenant, audience):
    import jwt
    if not token:
        return None
    try:
        unverified = jwt.get_unverified_header(token)
        if unverified.get("alg") != "RS256":
            return None
        key = jwks(tenant).get_signing_key_from_jwt(token).key
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=[audience, audience.removeprefix("api://")],
                            issuer=[f"https://login.microsoftonline.com/{tenant}/v2.0", f"https://sts.windows.net/{tenant}/"],
                            options={"require": ["exp", "aud", "iss", "tid"]})
    except jwt.PyJWTError:
        return None
    return claims if claims.get("tid") == tenant else None


def workflow_principal(headers):
    tenant, audience, caller = required("ENTRA_TENANT_ID", "WORKFLOW_AUDIENCE", "WORKFLOW_CALLER_CLIENT_ID")
    method, _, token = headers.get("Authorization", "").partition(" ")
    claims = validate_entra(token, tenant, audience) if method.lower() == "bearer" else None
    if (claims and (claims.get("azp") or claims.get("appid")) == caller
            and not claims.get("scp") and "Workflow.Invoke" in claims.get("roles", [])):
        return claims.get("oid") or caller
    return None




