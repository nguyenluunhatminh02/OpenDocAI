"""Tests for the migrations module."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from opendoc_ai.db.migrations import Migration, MIGRATIONS, current_version, ensure_schema


@pytest.fixture
def temp_db():
    """Create a temporary SQLite database for testing."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        engine = create_engine(f"sqlite:///{db_path}", future=True)
        yield engine
        engine.dispose()


def test_ensure_schema_is_idempotent(temp_db):
    """Test that calling ensure_schema multiple times does not fail."""
    # First call should succeed
    ensure_schema(temp_db)

    # Second call should also succeed without errors
    ensure_schema(temp_db)

    # Third call for good measure
    ensure_schema(temp_db)

    # Verify the schema_migrations table exists
    with temp_db.connect() as conn:
        result = conn.execute(text("SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'"))
        assert result.fetchone() is not None


def test_current_version_returns_int(temp_db):
    """Test that current_version returns an integer >= 0."""
    # Before any migrations, should return 0
    version = current_version(temp_db)
    assert isinstance(version, int)
    assert version >= 0


def test_current_version_after_migration(temp_db):
    """Test that current_version returns >= 1 after a migration is applied."""
    # Add a test migration
    test_migration = Migration(
        version=1,
        description="Test migration",
        apply=lambda engine: None  # No-op migration
    )

    # Temporarily add to MIGRATIONS list
    original_migrations = MIGRATIONS.copy()
    MIGRATIONS.clear()
    MIGRATIONS.append(test_migration)

    try:
        # Apply schema with the migration
        ensure_schema(temp_db)

        # Current version should be >= 1
        version = current_version(temp_db)
        assert isinstance(version, int)
        assert version >= 1
        assert version == 1
    finally:
        # Restore original migrations
        MIGRATIONS.clear()
        MIGRATIONS.extend(original_migrations)


def test_migration_recorded_in_database(temp_db):
    """Test that migrations are recorded in the schema_migrations table."""
    # Add a test migration
    test_migration = Migration(
        version=99,
        description="Test migration for recording",
        apply=lambda engine: None
    )

    original_migrations = MIGRATIONS.copy()
    MIGRATIONS.clear()
    MIGRATIONS.append(test_migration)

    try:
        ensure_schema(temp_db)

        # Query the schema_migrations table directly
        with temp_db.connect() as conn:
            result = conn.execute(
                text("SELECT version, description FROM schema_migrations WHERE version = 99")
            )
            row = result.fetchone()
            assert row is not None
            assert row[0] == 99
            assert row[1] == "Test migration for recording"
    finally:
        MIGRATIONS.clear()
        MIGRATIONS.extend(original_migrations)


def test_migration_not_applied_twice(temp_db):
    """Test that a migration is only applied once even if ensure_schema is called multiple times."""
    apply_count = 0

    def counting_migration(engine):
        nonlocal apply_count
        apply_count += 1

    test_migration = Migration(
        version=42,
        description="Counting migration",
        apply=counting_migration
    )

    original_migrations = MIGRATIONS.copy()
    MIGRATIONS.clear()
    MIGRATIONS.append(test_migration)

    try:
        # Call ensure_schema multiple times
        ensure_schema(temp_db)
        ensure_schema(temp_db)
        ensure_schema(temp_db)

        # Migration should have been applied exactly once
        assert apply_count == 1

        # Version should be 42
        assert current_version(temp_db) == 42
    finally:
        MIGRATIONS.clear()
        MIGRATIONS.extend(original_migrations)
