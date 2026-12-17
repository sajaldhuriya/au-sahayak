"""Run a validated Compose operation without inheriting application credentials."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
ACTIONS = {
    "check": ["config", "--quiet"],
    "build": ["build", "backend"],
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("environment", choices=("staging", "production"))
    parser.add_argument("action", choices=ACTIONS)
    args = parser.parse_args()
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
    if any(values.get(key) is None for key in allowed):
        raise SystemExit("Missing server settings. Compare the private file with its template.")
    result = subprocess.run([sys.executable, "-B", "-m", "app.config", str(path)],
                            env=env, cwd=ROOT / "backend")
    if result.returncode:
        raise SystemExit(result.returncode)
    env.update(values)
    # The blank template suppresses automatic .env loading. No secrets in argv.
    command = ["docker", "compose", "--env-file", template.name, "-f", "compose.production.yaml",
               "--project-name", "au-sahayak-" + args.environment, *ACTIONS[args.action]]
    raise SystemExit(subprocess.run(command, cwd=ROOT, env=env).returncode)


if __name__ == "__main__":
    main()
