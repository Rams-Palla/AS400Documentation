from functools import lru_cache

import httpx

from .config import credential, required


@lru_cache
def workload_identity():
    return credential()


def bearer(scope):
    return {"Authorization": "Bearer " + workload_identity().get_token(scope).token}


def workflow_request(operation, payload):
    base, audience = required("WORKFLOW_URL", "WORKFLOW_AUDIENCE")
    response = httpx.post(f"{base.rstrip('/')}/api/control/{operation}", json=payload,
                          headers=bearer(audience.rstrip("/") + "/.default"), timeout=25)
    response.raise_for_status()
