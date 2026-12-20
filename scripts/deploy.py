"""Run a validated Compose operation without inheriting application credentials."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
ACTIONS = {
    "check": ["config", "--quiet"],
    "storage": ["up", "-d", "--wait", "--wait-timeout", "180", "postgres", "qdrant"],
    "seed": ["run", "--rm", "--no-deps", "-v", "./data/transfer:/transfer:ro",
             "-v", "./scripts:/tools:ro", "backend", "python", "-B", "/tools/transfer_v3.py", "restore"],
    "build": ["build", "backend", "voice"],
    "start": ["up", "-d", "--wait", "--wait-timeout", "300"],
    "status": ["ps", "-a"],
    "health": ["exec", "-T", "backend", "python", "-c",
               "import httpx; r=httpx.get('http://127.0.0.1:8000/health'); "
               "r.raise_for_status(); d=r.json(); "
               "print(d['status'], d['operational_db'], d['operational_db_available']); "
               "raise SystemExit(0 if d['status']=='ok' and d['operational_db_available'] "
               "and d['qdrant_available'] else 1)"],
    "stop": ["down"],
}


def namespace(values):
    return {"au_bank_rag_v2": "au-sahayak", "au_bank_rag_v3": "au-sahayak-v3"}[values["QDRANT_COLLECTION"]]


def fetch_parameters(environment, values, system):
    """Read only this environment's required secrets via the EC2 instance role."""
    keys = ["ADMIN_SECRET_KEY", "QDRANT_API_KEY", "POSTGRES_PASSWORD",
            "POSTGRES_APP_PASSWORD", "DEEPSEEK_API_KEY", "GROQ_API_KEY"]
    if values.get("AU_TRACE_EXPORT") == "logfire":
        keys.append("LOGFIRE_TOKEN")
    if values.get("AU_TRACE_EXPORT") == "langfuse":
        keys.append("LANGFUSE_SECRET_KEY")
    if any(values.get(key) for key in [*keys, "LOGFIRE_TOKEN", "LANGFUSE_SECRET_KEY"]):
        raise SystemExit("Clear file credentials before enabling Parameter Store")
    names = {f"/{namespace(values)}/{environment}/{key}": key for key in keys}
    # Avoid credentials or endpoint overrides from a user's AWS profile.
    cli_env = dict(system, AWS_CONFIG_FILE=os.devnull, AWS_SHARED_CREDENTIALS_FILE=os.devnull,
                   AWS_PAGER="", AWS_MAX_ATTEMPTS="2")
    try:
        result = subprocess.run(
            ["aws", "ssm", "get-parameters", "--region", "ap-south-1", "--names",
             *names, "--with-decryption", "--output", "json"],
            env=cli_env, capture_output=True, check=True, timeout=25)
        payload = json.loads(result.stdout)
        params = payload["Parameters"]
        if payload.get("InvalidParameters") or len(params) != len(names):
            raise ValueError
        secrets = {}
        for item in params:
            value = item["Value"]
            if item["Type"] != "SecureString" or not isinstance(value, str) or not value.strip():
                raise ValueError
            if any(c in value for c in "\r\n\0"):
                raise ValueError
            secrets[names[item["Name"]]] = value
        if set(secrets) != set(keys):
            raise ValueError
        return secrets
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        raise SystemExit("Cannot read all SecureStrings. Check AWS CLI v2, EC2 role and parameter names.") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("environment", choices=("staging", "production"))
    parser.add_argument("action", choices=ACTIONS)
    parser.add_argument("--ssm", action="store_true", help="Load SecureStrings with the Mumbai EC2 role")
    parser.add_argument("--manifest-sha256", help="Trusted digest printed by transfer_v3.py package")
    args = parser.parse_args()
    if args.action == "seed":
        import re
        if not re.fullmatch("[a-f0-9]{64}", args.manifest_sha256 or ""):
            parser.error("seed requires --manifest-sha256")
        if not (ROOT / "data/transfer/manifest.json").is_file():
            parser.error("Missing data/transfer/manifest.json")
    elif args.manifest_sha256:
        parser.error("Use --manifest-sha256 only for seed")
    path = ROOT / (".env." + args.environment)
    if not path.is_file() or path.is_symlink():
        raise SystemExit("Provide a private, regular environment file for the selected deployment")
    # Compose gives shell variables priority over --env-file. Pass only system
    # necessities and validated application values, never local shell defaults.
    system = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "HOME", "USERPROFILE",
              "PROGRAMFILES", "PROGRAMDATA", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "XDG_RUNTIME_DIR", "LANG"}
    env = {k: v for k, v in os.environ.items() if k.upper() in system}
    template = ROOT / ".env.production.example"
    allowed = dotenv_values(template, interpolate=False)
    values = dotenv_values(path, interpolate=False, encoding="utf-8-sig")
    if values.get("AU_ENV") != args.environment or values.keys() - allowed.keys():
        raise SystemExit("Wrong environment or unrecognized server settings")
    for optional in ("LANGFUSE_BASE_URL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        values.setdefault(optional, "")
    if any(values.get(key) is None for key in allowed):
        raise SystemExit("Missing server settings. Compare the private file with its template.")
    command = [sys.executable, "-B", "-m", "app.config", str(path)]
    stdin = None
    if args.ssm:
        secrets = fetch_parameters(args.environment, values, env)
        values.update(secrets)
        command.append("--secrets-stdin")
        stdin = json.dumps(secrets).encode()
    result = subprocess.run(command, input=stdin, env=env, cwd=ROOT / "backend")
    if result.returncode:
        raise SystemExit(result.returncode)
    env.update(values)
    # The blank template suppresses automatic .env loading. No secrets in argv.
    command = ["docker", "compose", "--env-file", template.name, "-f", "compose.production.yaml",
               "--project-name", namespace(values) + "-" + args.environment, *ACTIONS[args.action]]
    if args.action == "seed":
        command.append(args.manifest_sha256)
    raise SystemExit(subprocess.run(command, cwd=ROOT, env=env).returncode)


if __name__ == "__main__":
    main()
