"""Assert production Compose injects only the settings each process uses."""

import json
import os
import subprocess
from pathlib import Path

DATABASE = {"DATABASE_URL"}
BROKER = {"INGESTION_BROKER_URL"}
STORAGE = {
    "STORAGE_MODE",
    "STORAGE_BUCKET",
    "STORAGE_REGION",
    "AWS_EC2_METADATA_V1_DISABLED",
}
INGESTION = {
    "INGESTION_ENABLED",
    "SEC_USER_AGENT",
    "GEMINI_API_KEY",
    "ALLOW_HOSTED_PRIVATE_PDFS",
}
RETRIEVAL = {
    "CHROMA_URL",
    "GEMINI_API_KEY",
    "RETRIEVAL_ENABLED",
    "ALLOW_HOSTED_PRIVATE_PDFS",
}
RESEARCH = {"RESEARCH_HOSTED_ENABLED", "RESEARCH_MODEL"}
OPERATIONS = {
    "M6_CONTROL_URL",
    "M6_CACHE_URL",
    "M6_CACHE_ENABLED",
    "M6_TRACE_ENABLED",
    "M6_TRACE_URL",
    "M6_TRACE_PUBLIC_KEY",
    "M6_TRACE_SECRET_KEY",
}

EXPECTED = {
    "migrate": DATABASE,
    "research-reconcile": DATABASE | BROKER,
    "ingestion": DATABASE
    | BROKER
    | STORAGE
    | INGESTION
    | {"CHROMA_URL", "INGESTION_CACHE_URL"},
    "research": DATABASE | BROKER | RETRIEVAL | RESEARCH | OPERATIONS,
    "api": DATABASE
    | BROKER
    | STORAGE
    | INGESTION
    | RETRIEVAL
    | RESEARCH
    | OPERATIONS
    | {
        "APP_ENV",
        "AUTH_ALLOWED_ORIGINS",
        "JWT_SECRET_HEX",
        "DOCUMENT_QA_ENABLED",
        "DOCUMENT_QA_MODEL",
        "ALLOW_HOSTED_PRIVATE_QA",
        "RESEARCH_BACKGROUND_ENABLED",
    },
    "postgres": {"POSTGRES_DB", "POSTGRES_PASSWORD", "POSTGRES_USER"},
    "nginx": {"PUBLIC_HOST", "NGINX_ENVSUBST_FILTER"},
    "web": set(),
    "redis-control": set(),
    "redis-cache": set(),
    "chroma": set(),
}
PLACEHOLDERS = {
    "RELEASE": "verify",
    "PUBLIC_HOST": "finresearch.example",
    "POSTGRES_DB": "finresearch",
    "POSTGRES_USER": "finresearch",
    "POSTGRES_PASSWORD": "test-password",
    "DATABASE_URL": "postgresql+asyncpg://finresearch:test-password@postgres/finresearch",
    "JWT_SECRET_HEX": "01" * 32,
    "AUTH_ALLOWED_ORIGINS": '["https://finresearch.example"]',
    "STORAGE_BUCKET": "finresearch-placeholder",
    "SEC_USER_AGENT": "FinResearch audit verification@example.invalid",
    "GEMINI_API_KEY": "placeholder-key",
    "M6_TRACE_SECRET_KEY": "placeholder-trace-key",
}


def main() -> None:
    config = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            os.devnull,
            "-f",
            "compose.production.yml",
            "--profile",
            "operations",
            "config",
            "--format",
            "json",
        ],
        cwd=Path(__file__).resolve().parents[1],
        env={
            "PATH": os.environ["PATH"],
            "HOME": os.environ.get("HOME", ""),
            **PLACEHOLDERS,
        },
        capture_output=True,
        check=False,
        text=True,
    )
    if config.returncode:
        raise SystemExit("Production Compose rendering failed")
    services = json.loads(config.stdout)["services"]
    if set(services) != set(EXPECTED):
        raise SystemExit(
            f"Unexpected service inventory: {sorted(set(services) ^ set(EXPECTED))}"
        )
    mismatches = []
    for name, allowed in EXPECTED.items():
        keys = set(services[name].get("environment") or {})
        if keys != allowed or services[name].get("env_file"):
            mismatches.append(
                f"{name}: missing {sorted(allowed - keys)}, extra {sorted(keys - allowed)}, "
                f"has env_file: {bool(services[name].get('env_file'))}"
            )
    if mismatches:
        raise SystemExit("\n".join(mismatches))
    print("Production service environment allowlists verified")


if __name__ == "__main__":
    main()
