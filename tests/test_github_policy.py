"""Check the configuration that will be imported when GitHub is enabled."""

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1] / ".github"
ACTIONS = 15368
CI = {"test", "plugins", "windows-launcher", "mac-install"}


def workflow(name):
    # BaseLoader keeps keys such as 'on' and boolean-like strings intact.
    return yaml.load((ROOT / f"workflows/{name}.yml").read_text(), Loader=yaml.BaseLoader)


def policy(name, target, ref):
    data = json.loads((ROOT / f"rulesets/{name}.json").read_text())
    assert data["target"] == target and data["enforcement"] == "active"
    assert data["conditions"] == {"ref_name": {"include": [ref], "exclude": []}}
    rules = {r["type"]: r.get("parameters", {}) for r in data["rules"]}
    assert len(rules) == len(data["rules"])
    return rules, data["bypass_actors"]


def test_main_requires_pull_requests_and_checks_matching_real_jobs():
    rules, bypass = policy("main", "branch", "refs/heads/main")
    assert bypass == []
    assert set(rules) == {"pull_request", "required_status_checks", "deletion", "non_fast_forward"}
    pr = rules["pull_request"]
    assert pr["required_review_thread_resolution"] and pr["dismiss_stale_reviews_on_push"]
    assert pr["required_approving_review_count"] == 0  # owner review is conditional and checked separately
    required = rules["required_status_checks"]
    assert required["strict_required_status_checks_policy"] is True
    checks = required["required_status_checks"]
    assert {c["context"] for c in checks} == CI | {"kakapo/cla", "kakapo/owner-review"}
    assert len(checks) == len(CI) + 2 and all(c["integration_id"] == ACTIONS for c in checks)
    ci = workflow("ci")
    assert "pull_request" in ci["on"] and "pull_request_target" not in ci["on"]
    assert ci["on"]["push"]["branches"] == ["main"]
    for key in CI:
        assert ci["jobs"][key].get("name", key) == key
        assert "if" not in ci["jobs"][key] and "continue-on-error" not in ci["jobs"][key]
    assert "kakapo/cla" in (ROOT.parent / "scripts/cla_gate.py").read_text()


def test_version_tags_have_separate_creation_and_immutability_rules():
    rules, bypass = policy("tags", "tag", "refs/tags/v*")
    assert not bypass and set(rules) == {"update", "deletion"}
    create, admins = policy("tag-creation", "tag", "refs/tags/v*")
    assert set(create) == {"creation"}
    assert admins == [{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}]


def test_restricted_repository_defaults():
    settings = json.loads((ROOT / "repository.json").read_text())
    assert settings["repository"]["allow_auto_merge"] is False
    assert settings["actions"] == {"enabled": True, "allowed_actions": "selected", "sha_pinning_required": True}
    assert settings["workflow"] == {"default_workflow_permissions": "read", "can_approve_pull_request_reviews": False}
    assert settings["fork_approval"] == {"approval_policy": "all_external_contributors"}
    assert settings["release"]["deployment_branch_policy"] == {"protected_branches": False, "custom_branch_policies": True}
    assert settings["release_branch"] == {"name": "main", "type": "branch"}


def test_workflow_permissions_runners_and_pins():
    settings = json.loads((ROOT / "repository.json").read_text())["selected_actions"]
    assert not settings["github_owned_allowed"] and not settings["verified_allowed"]
    allowed = {"actions/checkout", "actions/setup-python", "actions/setup-node"}
    assert set(settings["patterns_allowed"]) == {f"{action}@*" for action in allowed}
    files = [p for p in (ROOT / "workflows").iterdir() if p.suffix in (".yml", ".yaml")]
    assert {p.name for p in files} == {"ci.yml", "cla.yml", "desktop-preview.yml", "release.yml", "release-published.yml", "owner-review.yml", "review-signal.yml"}
    for file in files:
        doc = workflow(file.stem)
        for key, job in doc["jobs"].items():
            assert job.get("name", key) != "kakapo/cla"
            if file.stem == "desktop-preview":
                assert job["runs-on"] == "${{ matrix.os }}"
                assert job["strategy"]["matrix"] == {"os": ["windows-2025", "ubuntu-22.04", "ubuntu-24.04"]}
                assert doc["permissions"] == {"contents": "read"}
                assert doc["on"]["push"]["branches"] == ["feature/desktop-preview"]
                assert set(doc["on"]) == {"workflow_dispatch", "push"}
            elif (file.stem, key) == ("release", "desktop"):
                assert job["runs-on"] == "${{ matrix.os }}"
                assert job["strategy"]["matrix"] == {"os": ["windows-2025", "ubuntu-22.04"]}
            else:
                assert re.fullmatch(r"(ubuntu|macos|windows)-(latest|[0-9.]+(?:-arm)?)", job["runs-on"])
            rights = job.get("permissions", doc.get("permissions"))
            assert isinstance(rights, dict)
            writes = {k for k, v in rights.items() if v == "write"}
            expected = {"ci": set(), "desktop-preview": set(), "cla": {"statuses"}, "owner-review": {"statuses"}, "review-signal": set(),
                        "release-published": {"actions"}, "release": {"contents"} if key in ("release", "desktop", "updates") else set()}
            assert writes == expected[file.stem]
            if "contents" in writes:
                assert job["environment"] == "release"
                assert set(doc["on"]) == {"workflow_dispatch"}
                assert "github.ref_protected" in job["if"] and "refs/heads/main" in job["if"]
            for step in job["steps"]:
                if "uses" not in step:
                    continue
                action, pin = step["uses"].split("@")
                assert action in allowed and re.fullmatch("[0-9a-f]{40}", pin)
                if action == "actions/checkout":
                    assert step["with"]["persist-credentials"] == "false"


def test_release_publication_only_dispatches_a_protected_build():
    trigger = workflow("release-published")
    assert trigger["on"] == {"release": {"types": ["published"]}}
    job = trigger["jobs"]["dispatch"]
    assert "github.ref_protected" in job["if"] and "refs/tags/v" in job["if"]
    assert job["permissions"] == {"actions": "write"}
    step, = job["steps"]
    assert step["run"] == 'gh workflow run release.yml --ref main -f tag="$TAG" -f release_id="$RELEASE_ID"'
    assert step["env"]["RELEASE_ID"] == "${{ github.event.release.id }}"
    assert step["env"]["TAG"] == "${{ github.event.release.tag_name }}"
    jobs = workflow("release")["jobs"]
    assert jobs["release"]["needs"] == "verify"
    assert jobs["release"]["env"]["BUILD_SHA"] == "${{ needs.verify.outputs.sha }}"
    assert jobs["release"]["steps"][1]["with"]["ref"] == "${{ env.BUILD_SHA }}"


def test_the_desktop_app_is_added_after_the_installers_and_its_build_has_no_token():
    job = workflow("release")["jobs"]["desktop"]
    assert job["needs"] == ["verify", "release"]
    assert job["env"]["BUILD_SHA"] == "${{ needs.verify.outputs.sha }}"
    assert job["steps"][1]["with"]["ref"] == "${{ env.BUILD_SHA }}"
    *build, attach = job["steps"]
    assert "GH_TOKEN" in attach["env"] and "release_guard.py" in attach["run"] and "release_assets.py desktop" in attach["run"]
    assert "github.token" not in json.dumps([*build, job["env"]])


def test_update_signing_only_receives_the_secret_after_all_published_installers_are_verified():
    release = workflow("release")
    job = release["jobs"]["updates"]
    assert job["needs"] == ["verify", "release", "desktop"]
    assert "inputs.release_id != ''" in job["if"] and "vars.KAKAPO_UPDATE_PUBLIC_KEY != ''" in job["if"]
    assert job["permissions"] == {"actions": "read", "contents": "write"}
    checkout, node, guard, sign = job["steps"]
    assert checkout["uses"].startswith("actions/checkout@") and "ref" not in checkout["with"]
    assert checkout["with"]["sparse-checkout"] == ".github/scripts"
    assert node["uses"].startswith("actions/setup-node@")
    assert guard["run"] == "python3 -I .github/scripts/release_guard.py"
    assert guard["env"]["BUILD_SHA"] == "${{ needs.verify.outputs.sha }}"
    assert sign["run"] == "node .github/scripts/sign_updates.mjs"
    for name, output in {"MAC": "release.outputs.mac", "WINDOWS": "desktop.outputs.win32", "LINUX": "desktop.outputs.linux"}.items():
        assert sign["env"][name] == "${{ needs." + output + " }}"
    assert sign["env"].pop("KAKAPO_UPDATE_PRIVATE_KEY") == "${{ secrets.KAKAPO_UPDATE_PRIVATE_KEY }}"
    assert "KAKAPO_UPDATE_PRIVATE_KEY" not in json.dumps(release)


def test_mac_release_provisions_the_compiler_required_by_the_installers():
    steps = workflow("release")["jobs"]["release"]["steps"]
    version = re.search(r"export GOTOOLCHAIN=(go[0-9.]+)", (ROOT.parent / "scripts/make_installers.sh").read_text())[1]
    build = next(i for i, step in enumerate(steps) if "bash scripts/make_installers.sh" in step.get("run", ""))
    prepare = steps[build - 1]
    assert prepare["working-directory"] == "${{ runner.temp }}"
    run = prepare["run"]
    assert f"https://go.dev/dl/{version}.darwin-arm64.tar.gz" in run
    assert re.search(r'[a-f0-9]{64}  go.tar.gz" \| shasum -a 256 -c -', run)
    assert run.index("shasum") < run.index("tar -xzf") < run.index("$GITHUB_PATH")
