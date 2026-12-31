"""Render synthetic Compose models only. No daemon, build, network or .env."""

import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


def render(home, ai):
    env = {
        "PATH": os.defpath,
        "HOME": home,
        "DOCKER_CONFIG": home,
        "DOCKER_HOST": f"unix://{home}/absent.sock",
        "COMPOSE_DISABLE_ENV_FILE": "1",
        "DEMO_RUN": "static",
        "DEMO_DB_PASSWORD": "0" * 32,
        "DEMO_CLUSTER_ID": "A" * 22,
    }
    if ai:
        env.update(
            DEMO_OLLAMA_HOST="http://synthetic.invalid:11434",
            DEMO_EMBEDDING_MODEL="synthetic",
            DEMO_LLM_MODEL="synthetic",
        )
    command = ["docker", "compose", "--env-file", os.devnull, "-f", "compose.demo.yaml"]
    if ai:
        command.extend(["--profile", "ai"])
    result = subprocess.run(
        command + ["config", "--format", "json"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        timeout=30,
        check=True,
    )
    return json.loads(result.stdout)


def validate(model, ai):
    project = "sentinel-demo-static"
    services = model["services"]
    expected = {"demo-db", "demo-kafka", "bootstrap", "api", "ingestion", "dashboard"}
    if ai:
        expected.add("enrichment")
    if model["name"] != project or set(services) != expected:
        raise ValueError("Unexpected project or profile services")
    for kind, keys in (
        ("networks", {"default"}),
        ("volumes", {"db-data", "kafka-data"}),
    ):
        resources = model[kind]
        if set(resources) != keys or any(
            item.get("external") or item["name"] != f"{project}_{key}"
            for key, item in resources.items()
        ):
            raise ValueError("Resources must be project-local")
    for name in ("demo-db", "demo-kafka"):
        if services["bootstrap"]["depends_on"][name]["condition"] != "service_healthy":
            raise ValueError("Infrastructure readiness required")
    if services["dashboard"]["depends_on"]["api"]["condition"] != "service_healthy":
        raise ValueError("Dashboard requires a healthy API")
    if (
        services["dashboard"]["environment"]["SENTINEL_BACKEND_URL"]
        != "http://api:8000"
    ):
        raise ValueError("Unexpected dashboard destination")
    for name in ("bootstrap", "ingestion"):
        env = services[name]["environment"]
        if (
            env["KAFKA_BOOTSTRAP_SERVERS"] != "demo-kafka:29092"
            or env["KAFKA_CONSUMER_TOPIC"] != "sentinel-demo-vitals"
            or env["DEMO_CLUSTER_ID"]
            != services["demo-kafka"]["environment"]["CLUSTER_ID"]
        ):
            raise ValueError("Unexpected broker configuration")
    ports = []
    for name, service in services.items():
        if set(service["networks"]) != {"default"} or "container_name" in service:
            raise ValueError("Unexpected network or shared container name")
        if name not in {"bootstrap", "enrichment"} and not service.get(
            "healthcheck", {}
        ).get("test"):
            raise ValueError("Missing readiness check")
        if name in {"bootstrap", "api", "ingestion", "enrichment"}:
            env = service["environment"]
            if (
                env["POSTGRES_HOST"] != "demo-db"
                or env["POSTGRES_DB"] != "sentinel_demo"
                or env["POSTGRES_PASSWORD"]
                != services["demo-db"]["environment"]["POSTGRES_PASSWORD"]
            ):
                raise ValueError("Unexpected database configuration")
        for mount in service.get("volumes", []):
            if mount["type"] != "volume" or mount["source"] not in model["volumes"]:
                raise ValueError("Unexpected mount")
        for port in service.get("ports", []):
            ports.append(
                (name, port["host_ip"], str(port["published"]), port["target"])
            )
        if name in {"api", "ingestion", "enrichment"}:
            if (
                service["depends_on"]["bootstrap"]["condition"]
                != "service_completed_successfully"
            ):
                raise ValueError("Missing initialization gate")
        if name != "enrichment" and "OLLAMA_HOST" in service.get("environment", {}):
            raise ValueError("Unexpected model configuration")
    if sorted(ports) != [
        ("api", "127.0.0.1", "18000", 8000),
        ("dashboard", "127.0.0.1", "18501", 8501),
    ]:
        raise ValueError("Only the two loopback ports may be published")


if __name__ == "__main__":
    with TemporaryDirectory() as home:
        for ai in (False, True):
            validate(render(home, ai), ai)
    print("Default and optional AI Compose models validated")
