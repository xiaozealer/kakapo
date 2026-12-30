"""One-time setup on a maintainer's Mac. Only run from a trusted, reviewed checkout."""
import base64
import json
import re
import subprocess
import sys
from getpass import getpass
from pathlib import Path

REPO = "xiaozealer/kakapo"
TARGET = ["--repo", f"github.com/{REPO}", "--env", "release"]


def check_environment():
    response = subprocess.check_output([
        "gh", "api", "--hostname", "github.com", f"repos/{REPO}/environments/release/deployment-branch-policies",
    ])
    data = json.loads(response)
    rules = [(item["type"], item["name"]) for item in data["branch_policies"]]
    if data["total_count"] != 1 or rules != [("branch", "main")]:
        raise SystemExit("The release environment must be restricted to main.")


def configure(path):
    if not sys.stdin.isatty():
        raise SystemExit("Run this from an interactive terminal on your own Mac.")
    if path.suffix.lower() != ".p12" or not path.is_file():
        raise SystemExit("Choose the password-protected .p12 export of a Developer ID Application identity.")
    certificate = base64.b64encode(path.read_bytes())
    if not 0 < len(certificate) <= 48 * 1024:
        raise SystemExit("Export just one Developer ID Application identity and its private key.")
    check_environment()
    print(f"Configure Apple signing in the GitHub release environment for {REPO}.")
    team = input("Apple Team ID (10 characters) > ").strip()
    account = input("Apple Account email > ").strip()
    password = getpass("Password protecting the .p12 > ")
    apple_password = getpass("Apple app-specific password (never your account password) > ").strip()
    if not re.fullmatch("[A-Z0-9]{10}", team) or "@" not in account or not password or not apple_password:
        raise SystemExit("Missing or invalid signing details. No changes made.")
    if input(f"Type {REPO} to set or replace this environment's Apple credentials > ").strip() != REPO:
        raise SystemExit("No changes made.")
    # Enable mandatory signing before adding keys. Interrupted setup cannot publish an ad hoc build.
    subprocess.run(["gh", "variable", "set", "KAKAPO_APPLE_TEAM_ID", *TARGET, "--body", team], check=True)
    for name, value in [
        ("KAKAPO_MAC_P12_BASE64", certificate),
        ("KAKAPO_MAC_P12_PASSWORD", password.encode()),
        ("KAKAPO_APPLE_ID", account.encode()),
        ("KAKAPO_APPLE_APP_PASSWORD", apple_password.encode()),
    ]:
        subprocess.run(["gh", "secret", "set", name, *TARGET], input=value, check=True)
    print("Credentials configured. Test a private draft before publishing.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python3 scripts/mac/configure_signing.py /path/to/identity.p12")
    configure(Path(sys.argv[1]).expanduser())
