"""Check the configuration that will be imported when GitHub is enabled."""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1] / ".github"
ACTIONS = 15368
CLA_ASSISTANT = 128106
CI = {"test", "plugins", "windows-launcher", "mac-install"}
SKIPPED = {"STUDIO": "skipped", "UNIT": "skipped", "BROWSER": "skipped"}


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
    # A change to main alone should not invalidate a PR's passing checks.
    assert required["strict_required_status_checks_policy"] is False
    checks = required["required_status_checks"]
    # Each check counts only from the app that owns it, so no workflow can report the CLA as signed.
    assert len(checks) == len(CI) + 2
    assert {c["context"]: c["integration_id"] for c in checks} == dict.fromkeys(CI | {"kakapo/owner-review"}, ACTIONS) | {"license/cla": CLA_ASSISTANT}
    ci = workflow("ci")
    assert "pull_request" in ci["on"] and "pull_request_target" not in ci["on"]
    assert ci["on"]["push"]["branches"] == ["main"]
    for key in CI:
        assert ci["jobs"][key].get("name", key) == key
        assert "continue-on-error" not in ci["jobs"][key]
        # A skipped job counts as passed. `test` always runs and fails if the plan did, so only the plan can skip the others.
        assert ci["jobs"][key]["if"] == ("always()" if key == "test" else "needs.plan.outputs.docs_only != 'true'")


def test_the_required_test_job_covers_every_other_part_of_ci():
    jobs = workflow("ci")["jobs"]
    parts = {"plan", "studio", "unit", "browser"}
    assert set(jobs) == CI | parts and set(jobs["test"]["needs"]) == parts
    for name in parts:
        assert not any("continue-on-error" in x for x in [jobs[name], *jobs[name]["steps"]])
    assert "if" not in jobs["plan"] and "needs" not in jobs["plan"]
    for name in set(jobs) - {"plan", "test"}:
        assert jobs[name]["needs"] == "plan" and jobs[name]["if"] == "needs.plan.outputs.docs_only != 'true'"
    for name in ("unit", "browser"):
        shards = jobs[name]["strategy"]["matrix"]["shard"]
        assert shards == [f"{i}/{len(shards)}" for i in range(1, len(shards) + 1)]


@pytest.mark.skipif(os.name == "nt", reason="the job runs on Linux")
@pytest.mark.parametrize("change, passes", [
    ({}, True),
    (SKIPPED | {"DOCS_ONLY": "true"}, True),
    (SKIPPED, False),
    (SKIPPED | {"DOCS_ONLY": "", "PLAN": "failure"}, False),
    (SKIPPED | {"DOCS_ONLY": "", "PLAN": "cancelled"}, False),
    (SKIPPED | {"DOCS_ONLY": "true", "PLAN": "failure"}, False),
    *[({part: result}, False) for part in ("PLAN", "STUDIO", "UNIT", "BROWSER") for result in ("failure", "cancelled")],
    *[({part: "skipped"}, False) for part in ("PLAN", "STUDIO", "UNIT", "BROWSER")],
    *[(SKIPPED | {"DOCS_ONLY": "true", part: "failure"}, False) for part in SKIPPED],
])
def test_the_required_test_job_fails_unless_every_part_passed(change, passes):
    step, = workflow("ci")["jobs"]["test"]["steps"]
    env = dict(PLAN="success", STUDIO="success", UNIT="success", BROWSER="success", DOCS_ONLY="false")
    assert set(step["env"]) == set(env)
    run = subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], env={**os.environ, **env, **change}, capture_output=True)
    assert (run.returncode == 0) is passes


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
    assert settings["fork_approval"] == {"approval_policy": "first_time_contributors_new_to_github"}
    assert settings["release"]["deployment_branch_policy"] == {"protected_branches": False, "custom_branch_policies": True}
    assert settings["release_branch"] == {"name": "main", "type": "branch"}


def test_workflow_permissions_runners_and_pins():
    settings = json.loads((ROOT / "repository.json").read_text())["selected_actions"]
    assert not settings["github_owned_allowed"] and not settings["verified_allowed"]
    allowed = {"actions/checkout", "actions/setup-python", "actions/setup-node"}
    assert set(settings["patterns_allowed"]) == {f"{action}@*" for action in allowed}
    files = [p for p in (ROOT / "workflows").iterdir() if p.suffix in (".yml", ".yaml")]
    assert {p.name for p in files} == {"ci.yml", "desktop-preview.yml", "release.yml", "release-published.yml", "owner-review.yml", "review-signal.yml", "retry-mac.yml"}
    for file in files:
        doc = workflow(file.stem)
        for key, job in doc["jobs"].items():
            assert job.get("name", key) not in ("license/cla", "kakapo/owner-review")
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
            expected = {"ci": set(), "desktop-preview": set(), "owner-review": {"statuses"}, "review-signal": set(),
                        "retry-mac": {"actions"}, "release-published": {"actions"},
                        "release": {"contents"} if key in ("prepare", "mac", "setup", "desktop", "updates") else set()}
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


def test_every_installer_is_built_from_the_tag_of_the_release():
    release = workflow("release")
    assert release["env"]["TAG"] == release["env"]["KAKAPO_UPDATE_TAG"] == "${{ inputs.tag }}"
    runs = {name: "\n".join(step.get("run", "") for step in job["steps"]) for name, job in release["jobs"].items()}
    assert 'bash scripts/make_dmg.sh "$TAG"' in runs["mac"] and 'bash scripts/make_installers.sh "$TAG"' in runs["setup"]
    # The desktop app reads KAKAPO_UPDATE_TAG (desktop/builder.cjs), so no step may set another one.
    assert "npm run package" in runs["desktop"]
    for job in release["jobs"].values():
        assert not any("KAKAPO_UPDATE_TAG" in x.get("env", {}) for x in [job, *job["steps"]])
    package = json.loads((ROOT.parent / "desktop/package.json").read_text())
    assert "electron-builder --config builder.cjs " in package["scripts"]["package"]


def test_release_publication_only_dispatches_a_protected_build():
    trigger = workflow("release-published")
    assert trigger["on"] == {"release": {"types": ["published"]}}
    job = trigger["jobs"]["dispatch"]
    assert "github.ref_protected" in job["if"] and "refs/tags/v" in job["if"]
    assert job["permissions"] == {"actions": "write"}
    step, = job["steps"]
    assert step["run"] == 'gh workflow run release.yml --ref main -f tag="$TAG" -f release_id="$RELEASE_ID" -f reuse_draft=true'
    assert step["env"]["RELEASE_ID"] == "${{ github.event.release.id }}"
    assert step["env"]["TAG"] == "${{ github.event.release.tag_name }}"
    release = workflow("release")
    assert release["on"]["workflow_dispatch"]["inputs"]["reuse_draft"]["default"] == "false"
    prepare = release["jobs"]["prepare"]
    assert prepare["needs"] == "verify"
    assert prepare["steps"][-1]["run"] == "node .github/scripts/release_plan.mjs"
    assert prepare["steps"][-1]["env"]["BUILD_SHA"] == "${{ needs.verify.outputs.sha }}"
    assert prepare["steps"][0]["with"]["sparse-checkout"] == ".github/scripts"


@pytest.mark.parametrize("name", ["mac", "setup", "desktop"])
def test_installers_build_independently_from_the_tag_without_a_token(name):
    job = workflow("release")["jobs"][name]
    assert job["needs"] == ["verify", "prepare"]
    assert "needs.prepare.outputs.reuse == 'false'" in job["if"]
    assert job["env"]["BUILD_SHA"] == "${{ needs.verify.outputs.sha }}"
    assert job["steps"][1]["with"]["ref"] == "${{ env.BUILD_SHA }}"
    *build, attach = job["steps"]
    assert attach["env"]["TARGET_ID"] == "${{ needs.prepare.outputs.id }}"
    assert "GH_TOKEN" in attach["env"] and "release_guard.py" in attach["run"] and f"release_assets.py {name}" in attach["run"]
    assert "github.token" not in json.dumps([*build, job["env"]])


def test_only_the_isolated_job_can_sign_build_receipts_and_updates():
    release = workflow("release")
    job = release["jobs"]["updates"]
    assert job["needs"] == ["verify", "prepare", "mac", "setup", "desktop"]
    for name in job["needs"]:
        assert f"needs.{name}.result == 'success'" in job["if"]
    assert "needs.prepare.outputs.reuse == 'true'" in job["if"] and "vars.KAKAPO_UPDATE_PUBLIC_KEY != ''" in job["if"]
    assert job["permissions"] == {"actions": "read", "contents": "write"}
    checkout, node, guard, sign = job["steps"]
    assert checkout["uses"].startswith("actions/checkout@") and "ref" not in checkout["with"]
    assert checkout["with"]["sparse-checkout"] == ".github/scripts"
    assert node["uses"].startswith("actions/setup-node@")
    assert guard["run"] == "python3 -I .github/scripts/release_guard.py"
    assert guard["env"]["BUILD_SHA"] == "${{ needs.verify.outputs.sha }}"
    assert sign["run"] == "node .github/scripts/sign_updates.mjs"
    for name, output in {"MAC": "mac.outputs.mac", "SETUP": "setup.outputs.setup", "REUSE": "prepare.outputs.reuse", "WINDOWS": "desktop.outputs.win32", "LINUX": "desktop.outputs.linux"}.items():
        assert sign["env"][name] == "${{ needs." + output + " }}"
    assert sign["env"].pop("KAKAPO_UPDATE_PRIVATE_KEY") == "${{ secrets.KAKAPO_UPDATE_PRIVATE_KEY }}"
    assert "KAKAPO_UPDATE_PRIVATE_KEY" not in json.dumps(release)


def test_linux_setup_provisions_the_compiler_required_by_the_installers():
    steps = workflow("release")["jobs"]["setup"]["steps"]
    version = re.search(r"export GOTOOLCHAIN=(go[0-9.]+)", (ROOT.parent / "scripts/make_installers.sh").read_text())[1]
    build = next(i for i, step in enumerate(steps) if "bash scripts/make_installers.sh" in step.get("run", ""))
    prepare = steps[build - 1]
    assert prepare["working-directory"] == "${{ runner.temp }}"
    run = prepare["run"]
    assert f"https://go.dev/dl/{version}.linux-amd64.tar.gz" in run
    assert re.search(r'[a-f0-9]{64}  go.tar.gz" \| shasum -a 256 -c -', run)
    assert run.index("shasum") < run.index("tar -xzf") < run.index("$GITHUB_PATH")
