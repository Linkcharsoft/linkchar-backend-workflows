"""What dependabot-review.yml merges: runs its real scripts with a fake `gh` and real git repos.

    docker build -q -t merge-rule tests && docker run --rm -v "$PWD:/repo:ro" merge-rule
"""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

WORKFLOW = yaml.safe_load((Path(__file__).parents[1] / ".github/workflows/dependabot-review.yml").read_text())
INPUTS = WORKFLOW[True]["workflow_call"]["inputs"]
GH = """#!/bin/bash
echo "$*" >> "$FAKE/calls"
case "$*" in
  *"/commits --paginate"*) cat "$FAKE/api-commits" ;;
  *actions/runs*) cat "$FAKE/running" ;;
esac
"""


def script(job, name):
    return next(s["run"] for s in WORKFLOW["jobs"][job]["steps"] if s.get("name", "").startswith(name))


def message(*updates):
    return "Bump\n\n---\nupdated-dependencies:\n" + "\n".join(
        f"- dependency-name: {name}\n  dependency-version: '1'\n  dependency-type: direct:production\n"
        f"  update-type: version-update:semver-{size}" for name, size in updates) + "\n...\n"


class MergeRule(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        (self.dir / "gh").write_text(GH)
        (self.dir / "gh").chmod(0o755)
        (self.dir / "calls").touch()
        (self.dir / "running").write_text("")
        self.repo = self.dir / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.commits = []
        self.commit({"app.py": "1", "test_old.py": "1"}, "start", None)

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@x", *args], cwd=self.repo,
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files, text, login, remove=()):
        for name, content in files.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(content)
        for name in remove:
            (self.repo / name).unlink()
        self.git("add", "-A")
        self.git("commit", "-q", "-m", text)
        if login:
            self.commits.append({"sha": self.git("rev-parse", "HEAD"), "author": {"login": login},
                                 "commit": {"message": text, "verification": {"verified": True}}})

    def bump(self, *updates, text=None):
        self.commit({"uv.lock": "2"}, text or message(*updates), "dependabot[bot]")

    def fix(self, files, **kwargs):
        self.commit(files, "Fix", "inferencia-runner[bot]", **kwargs)

    def run_step(self, job, name, **env):
        output = self.dir / "output"
        output.write_text("")
        done = subprocess.run(["bash", "-e", "-c", script(job, name)], cwd=self.repo, capture_output=True, text=True,
                              env={**os.environ, "PATH": f"{self.dir}:{os.environ['PATH']}", "FAKE": str(self.dir),
                                   "GITHUB_OUTPUT": str(output), "GITHUB_REPOSITORY": "o/r", "PR": "7",
                                   "RUNNER_TEMP": str(self.dir), **env})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return dict(line.split("=", 1) for line in output.read_text().splitlines() if "=" in line)

    def merge(self, ci="success"):
        """(merged, comment) for a PR the review cleared."""
        (self.dir / "api-commits").write_text("\n".join(map(json.dumps, self.commits)))
        found = self.run_step("review", "Inspect the commits", TRUSTED=INPUTS["trusted-actors"]["default"],
                              HAND_MERGE_DEPS=INPUTS["hand-merge-deps"]["default"], METADATA_UPDATE_TYPE="",
                              METADATA_DEPENDENCIES="")
        self.run_step("merge", "Merge patch/minor", SHA="abc", TITLE="Bump", UPDATE_TYPE=found["update-type"],
                      FOREIGN=found["foreign"], CI_RESULT=ci, HAND_MERGE=found["hand-merge"],
                      FIX_FILES=found["fix-files"], BASE_REF="main", POLL_S="0")
        calls = (self.dir / "calls").read_text()
        return "pr merge" in calls, calls.partition("--body ")[2].strip()

    def assertLeft(self, *expected):
        merged, comment = self.merge()
        self.assertFalse(merged)
        self.assertTrue(comment.startswith("Not auto-merged"), comment)
        for text in expected:
            self.assertIn(text, comment)

    def test_a_common_minor_merges(self):
        self.bump(("ruff", "minor"), ("django-filter", "minor"))
        self.assertEqual(self.merge(), (True, ""))

    def test_a_framework_patch_merges(self):
        self.bump(("django", "patch"), ("next", "patch"), ("ruff", "minor"))
        self.assertTrue(self.merge()[0])

    def test_a_django_minor_is_left(self):
        self.bump(("Django", "minor"))
        self.assertLeft("Django (minor)")

    def test_a_group_with_a_mercadopago_minor_is_left(self):
        self.bump(("ruff", "minor"), ("mercadopago", "minor"), ("django", "patch"))
        self.assertLeft("mercadopago (minor) is")

    def test_login_by_scope_and_underscores_is_left(self):
        self.bump(('"@supabase/ssr"', "minor"), ("dj_rest_auth", "minor"))
        self.assertLeft("@supabase/ssr (minor)", "dj_rest_auth (minor)")

    def test_a_major_is_left_to_the_runner(self):
        self.bump(("pillow", "major"), ("ruff", "minor"))
        self.assertLeft("`version-update:semver-major` updates are left to be tested before merging.")

    def test_unreadable_metadata_is_left(self):
        self.bump(text="Bump something")
        self.assertLeft("`unknown`")

    def test_a_fix_in_the_app_is_left(self):
        self.bump(("ruff", "patch"))
        self.fix({"app.py": "2", "test_a.py": "1"})
        self.assertLeft("(app.py)")

    def test_a_fix_only_in_tests_lint_and_lockfiles_merges(self):
        self.bump(("ruff", "minor"))
        self.fix({"users/test_a.py": "1", "src/cypress/e2e/a.cy.ts": "1", "ruff.toml": "1", "eslint.config.mjs": "1",
                  "pnpm-lock.yaml": "1"})
        self.assertTrue(self.merge()[0])

    def test_a_removed_or_skipped_test_is_left(self):
        self.bump(("ruff", "minor"))
        self.fix({"test_b.py": "@pytest.mark.skip\n" + "x\n" * 50000}, remove=["test_old.py"])
        self.assertLeft("test_b.py", "test_old.py")

    def test_it_never_merges_during_a_deploy(self):
        self.bump(("ruff", "minor"))
        (self.dir / "running").write_text("Deploy")
        self.assertLeft("still running on `main` (Deploy)")

    def test_a_red_ci_never_merges(self):
        self.bump(("ruff", "minor"))
        self.assertFalse(self.merge(ci="failure")[0])


if __name__ == "__main__":
    unittest.main()
