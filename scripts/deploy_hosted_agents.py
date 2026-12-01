"""Register an immutable project-scoped release of the MAF Hosted Agents."""
import argparse
import time

import httpx

from app.foundry import HOSTED_VERSION, PARAMS, ROLES, SCOPE, agent_name, project_endpoint


def definition(image, role, model):
    return {"kind": "hosted", "container_configuration": {"image": image}, "cpu": "1", "memory": "2Gi",
            "protocol_versions": [{"protocol": "invocations", "version": "2.0.0"}],
            "environment_variables": {"AS400_AGENT_ROLE": role, "AS400_MODEL_DEPLOYMENT": model,
                                      "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "false",
                                      "PYTHONNOUSERSITE": "1"}}


def register(client, release, image, primary_model, review_model, wait_seconds=900):
    agents = {agent_name(role, release): definition(image, role, review_model if role == "A4" and review_model
                                                     else primary_model) for role in ROLES}
    deadline = time.monotonic() + wait_seconds
    while agents:
        for name, expected in list(agents.items()):
            response = client.get(f"agents/{name}/versions/{HOSTED_VERSION}")
            if response.status_code in {403, 429, 503}:
                continue
            if response.status_code == 404:
                created = client.post("agents", json={"name": name, "definition": expected})
                if created.status_code not in {403, 409, 429, 503}:
                    created.raise_for_status()
                continue
            response.raise_for_status()
            version = response.json()
            actual = version["definition"]
            if (actual["kind"] != "hosted" or actual["container_configuration"]["image"] != image
                    or any(actual["environment_variables"].get(key) != value
                           for key, value in expected["environment_variables"].items())):
                raise RuntimeError(f"Hosted agent {name} is registered with different settings. Use a new release tag.")
            status = version.get("status")
            if status == "failed":
                raise RuntimeError(f"Foundry could not provision {name}. Inspect its version status in Foundry.")
            if status == "active":
                del agents[name]
                print(f"{name} version {HOSTED_VERSION} active", flush=True)
        if not agents:
            break
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Hosted agents did not become active: {', '.join(agents)}")
        time.sleep(5)


def main():
    from azure.identity import AzureCliCredential

    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("project-endpoint", "release", "image", "primary-model"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--review-model", default="")
    args = parser.parse_args()
    endpoint = project_endpoint(args.project_endpoint)
    with AzureCliCredential() as identity:
        def authorize(request):
            request.headers["Authorization"] = f"Bearer {identity.get_token(SCOPE).token}"

        with httpx.Client(base_url=endpoint + "/", params=PARAMS, timeout=45,
                          event_hooks={"request": [authorize]}) as client:
            register(client, args.release, args.image, args.primary_model, args.review_model)


if __name__ == "__main__":
    main()

