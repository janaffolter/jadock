"""The GHCR publish workflow: guard its key properties so an edit cannot silently weaken them."""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORKFLOW = (ROOT / ".github" / "workflows" / "publish-image.yml").read_text(encoding="utf-8")


def test_runs_only_on_version_tags():
    on_block = WORKFLOW.split("\non:\n", 1)[1].split("\nconcurrency:", 1)[0]
    assert "tags:" in on_block and "branches" not in on_block and "pull_request" not in on_block
    assert '"v[0-9]+.[0-9]+.[0-9]+"' in on_block


def test_publishes_both_architectures_to_ghcr():
    assert "platforms: linux/amd64,linux/arm64" in WORKFLOW
    assert "push: true" in WORKFLOW
    assert "images: ghcr.io/${{ github.repository }}" in WORKFLOW


def test_uses_the_builtin_token_and_no_personal_access_token():
    assert "secrets.GITHUB_TOKEN" in WORKFLOW
    for forbidden in ("GHCR_TOKEN", "ghp_", "github_pat_", "secrets.GHCR"):
        assert forbidden not in WORKFLOW


def test_write_permission_is_limited_to_the_publish_job():
    top = WORKFLOW.split("\njobs:\n", 1)[0]
    assert "packages: write" not in top          # not granted to the whole workflow (or the test job)
    publish = WORKFLOW.split("\n  publish:\n", 1)[1]
    assert "packages: write" in publish and "needs: test" in publish


def test_tag_must_match_the_code_version():
    assert "does not match __version__" in WORKFLOW
    version = re.search(r'__version__ = "([^"]+)"', (ROOT / "napdock" / "__init__.py").read_text()).group(1)
    assert re.fullmatch(r"\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?", version), version  # a version a tag can match


def test_checkout_supports_sha256_repositories():
    # This repository uses SHA-256 object ids; checkout@v4 cannot fetch them (it always inits a SHA-1 repo).
    assert "actions/checkout@v6" in WORKFLOW
    assert "actions/checkout@v4" not in WORKFLOW
