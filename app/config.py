import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / "config/.env")
MODE = os.getenv("APP_MODE", "local")
if MODE not in {"local", "azure"}:
    raise RuntimeError("APP_MODE must be local or azure.")
AGENT_RUNTIME = os.getenv("AGENT_RUNTIME", "direct" if MODE == "azure" else "deterministic")
if AGENT_RUNTIME not in {"deterministic", "direct", "foundry", "openai"} or MODE == "azure" and AGENT_RUNTIME not in {"direct", "foundry"}:
    raise RuntimeError("AGENT_RUNTIME must be deterministic, direct, foundry, or openai. Azure mode requires direct or foundry.")
DATA = Path(os.getenv("APP_DATA", str(ROOT / ".runtime/headless"))).resolve()
MAX_ARCHIVE = 25 * 1024 * 1024
MAX_EXPANDED = 100 * 1024 * 1024

def required(*names):
    missing = [name for name in names if not os.getenv(name)]
    if missing:
        raise RuntimeError("Missing configuration: " + ", ".join(missing))
    return [os.environ[name] for name in names]

def credential():
    from azure.identity import AzureCliCredential, ManagedIdentityCredential
    if MODE == "azure":
        client_id, = required("AZURE_CLIENT_ID")
        return ManagedIdentityCredential(client_id=client_id)
    return AzureCliCredential()

def instrument():
    if os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING"):
        from azure.monitor.opentelemetry import configure_azure_monitor
        configure_azure_monitor(enable_live_metrics=False, instrumentation_options={
            "azure_sdk": {"enabled": False}, "requests": {"enabled": False},
            "urllib": {"enabled": False}, "urllib3": {"enabled": False},
        })
