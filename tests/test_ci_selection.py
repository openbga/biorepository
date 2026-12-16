"""The fast PR path must not hide a change that needs integration tests."""

import pytest

from scripts.select_pr_tests import BASE_TESTS, PAGE_TESTS, UI_TESTS, select


@pytest.mark.parametrize(
    "path",
    [
        "accounts/views.py",
        "config/settings.py",
        "core/permissions.py",
        "storage/models.py",
        "storage/migrations/0001_initial.py",
        "storage/views_release.py",
        "storage/services.py",
        "storage/tests/conftest.py",
        "tests/test_removed.py",
        "e2e/test_review.py",
        ".github/workflows/checks.yml",
        "uv.lock",
        "Dockerfile",
        "unrecognized",
    ],
)
def test_unknown_or_sensitive_path_wins_over_docs(path):
    assert select(["README.md", path]) is None


def test_no_truncated_or_empty_selection():
    assert select([]) is None
    assert select([f"docs/{i}.md" for i in range(101)]) is None


def test_focus_on_affected_checks():
    assert set(select(["README.md"])) == BASE_TESTS
    assert PAGE_TESTS <= set(select(["docs/pages/home.md"]))
    assert UI_TESTS <= set(select(["static/css/app.css"]))
    assert "tests/test_css_tokens.py" in select(["tests/test_css_tokens.py"])


def test_app_view_requires_a_matching_test(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    tests = tmp_path / "storage/tests"
    tests.mkdir(parents=True)
    (tests / "test_views.py").touch()
    assert select(["storage/views.py"]) is None
    changed = ["storage/views.py", "storage/tests/test_views.py"]
    assert "storage/tests/test_views.py" in select(changed)
    assert select([*changed, "storage/migrations/001.py"]) is None
