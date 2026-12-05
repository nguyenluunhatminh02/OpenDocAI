"""Repository governance checks.

Asserts that required governance files exist and are well-formed:
- LICENSE, CONTRIBUTING.md, CODE_OF_CONDUCT.md, SECURITY.md,
  THIRD_PARTY_NOTICES.md at the repository root.
- .github/ISSUE_TEMPLATE has at least 2 files.
- .github/PULL_REQUEST_TEMPLATE.md exists.
- .github/labels.yml parses and contains at least 5 labels.
- CHANGELOG.md mentions version 0.1.0.

These checks ensure the project meets open-source governance standards
and that release artifacts are properly documented.
"""

from __future__ import annotations

from pathlib import Path

import pytest

# Repository root is two levels up from this test file.︍
REPO_ROOT = Path(__file__).resolve().parent.parent


def _read_text(path: Path) -> str:
    """Read a file as UTF-8 text."""
    return path.read_text(encoding="utf-8")


class TestGovernanceFiles:
    """Governance file existence and content checks."""

    def test_license_exists(self) -> None:
        """LICENSE file must exist at the repository root."""
        license_path = REPO_ROOT / "LICENSE"
        assert license_path.exists(), "LICENSE file is missing"
        assert license_path.is_file(), "LICENSE is not a regular file"
        content = _read_text(license_path)
        assert len(content) > 100, "LICENSE file is suspiciously short"

    def test_contributing_exists(self) -> None:
        """CONTRIBUTING.md must exist at the repository root."""
        contributing_path = REPO_ROOT / "CONTRIBUTING.md"
        assert contributing_path.exists(), "CONTRIBUTING.md is missing"
        assert contributing_path.is_file(), "CONTRIBUTING.md is not a regular file"
        content = _read_text(contributing_path)
        assert len(content) > 100, "CONTRIBUTING.md is suspiciously short"

    def test_code_of_conduct_exists(self) -> None:
        """CODE_OF_CONDUCT.md must exist at the repository root."""
        coc_path = REPO_ROOT / "CODE_OF_CONDUCT.md"
        assert coc_path.exists(), "CODE_OF_CONDUCT.md is missing"
        assert coc_path.is_file(), "CODE_OF_CONDUCT.md is not a regular file"
        content = _read_text(coc_path)
        assert len(content) > 100, "CODE_OF_CONDUCT.md is suspiciously short"

    def test_security_exists(self) -> None:
        """SECURITY.md must exist at the repository root."""
        security_path = REPO_ROOT / "SECURITY.md"
        assert security_path.exists(), "SECURITY.md is missing"
        assert security_path.is_file(), "SECURITY.md is not a regular file"
        content = _read_text(security_path)
        assert len(content) > 100, "SECURITY.md is suspiciously short"

    def test_third_party_notices_exists(self) -> None:
        """THIRD_PARTY_NOTICES.md must exist at the repository root."""
        notices_path = REPO_ROOT / "THIRD_PARTY_NOTICES.md"
        assert notices_path.exists(), "THIRD_PARTY_NOTICES.md is missing"
        assert notices_path.is_file(), "THIRD_PARTY_NOTICES.md is not a regular file"
        content = _read_text(notices_path)
        assert len(content) > 100, "THIRD_PARTY_NOTICES.md is suspiciously short"

    def test_issue_templates_exist(self) -> None:
        """At least 2 issue templates must exist in .github/ISSUE_TEMPLATE."""
        templates_dir = REPO_ROOT / ".github" / "ISSUE_TEMPLATE"
        assert templates_dir.exists(), ".github/ISSUE_TEMPLATE directory is missing"
        assert templates_dir.is_dir(), ".github/ISSUE_TEMPLATE is not a directory"

        template_files = [f for f in templates_dir.iterdir() if f.is_file()]
        assert len(template_files) >= 2, (
            f"Expected at least 2 issue templates, found {len(template_files)}"
        )

        # Verify they are Markdown or YAML files (GitHub's supported formats).
        for template_file in template_files:
            suffix = template_file.suffix.lower()
            assert suffix in {".md", ".yml", ".yaml"}, (
                f"Issue template {template_file.name} has unsupported extension {suffix}"
            )

    def test_pull_request_template_exists(self) -> None:
        """PULL_REQUEST_TEMPLATE.md must exist in .github/."""
        pr_template_path = REPO_ROOT / ".github" / "PULL_REQUEST_TEMPLATE.md"
        assert pr_template_path.exists(), "PULL_REQUEST_TEMPLATE.md is missing"
        assert pr_template_path.is_file(), (
            "PULL_REQUEST_TEMPLATE.md is not a regular file"
        )
        content = _read_text(pr_template_path)
        assert len(content) > 50, "PULL_REQUEST_TEMPLATE.md is suspiciously short"

    def test_labels_yml_parses(self) -> None:
        """labels.yml must parse and contain at least 5 labels."""
        pytest.importorskip("yaml")
        import yaml

        labels_path = REPO_ROOT / ".github" / "labels.yml"
        assert labels_path.exists(), ".github/labels.yml is missing"
        assert labels_path.is_file(), ".github/labels.yml is not a regular file"

        content = _read_text(labels_path)
        labels = yaml.safe_load(content)

        assert isinstance(labels, list), "labels.yml must contain a YAML list"
        assert len(labels) >= 5, (
            f"Expected at least 5 labels in labels.yml, found {len(labels)}"
        )

        # Verify each label has the required fields.
        for idx, label in enumerate(labels):
            assert isinstance(label, dict), (
                f"Label at index {idx} is not a dictionary"
            )
            assert "name" in label, f"Label at index {idx} is missing 'name' field"
            assert "color" in label, f"Label at index {idx} is missing 'color' field"
            assert isinstance(label["name"], str), (
                f"Label at index {idx} has non-string 'name'"
            )
            assert isinstance(label["color"], str), (
                f"Label at index {idx} has non-string 'color'"
            )

    def test_changelog_mentions_0_1_0(self) -> None:
        """CHANGELOG.md must mention version 0.1.0."""
        changelog_path = REPO_ROOT / "CHANGELOG.md"
        assert changelog_path.exists(), "CHANGELOG.md is missing"
        assert changelog_path.is_file(), "CHANGELOG.md is not a regular file"

        content = _read_text(changelog_path)
        assert "0.1.0" in content, "CHANGELOG.md does not mention version 0.1.0"

        # Verify it follows Keep-a-Changelog format.
        assert "# Changelog" in content, (
            "CHANGELOG.md must start with '# Changelog'"
        )
        assert "Keep a Changelog" in content, (
            "CHANGELOG.md must reference the Keep a Changelog format"
        )
        assert "## [0.1.0]" in content, (
            "CHANGELOG.md must have a '## [0.1.0]' section header"
        )

    def test_changelog_has_unreleased_section(self) -> None:
        """CHANGELOG.md should have an Unreleased section."""
        changelog_path = REPO_ROOT / "CHANGELOG.md"
        content = _read_text(changelog_path)

        # The Unreleased section is optional but recommended.
        # If present, verify it comes before the first versioned release.
        if "## [Unreleased]" in content:
            unreleased_pos = content.find("## [Unreleased]")
            first_version_pos = content.find("## [0.")
            if first_version_pos != -1:
                assert unreleased_pos < first_version_pos, (
                    "Unreleased section must come before versioned releases"
                )