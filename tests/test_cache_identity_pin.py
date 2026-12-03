"""Pinned-run score caches survive restarts and code edits; a version bump discards them."""
from collimator import cache_identity


def test_pipeline_version_comes_from_the_version_file_and_is_never_empty():
    version = cache_identity.pipeline_version()
    assert version and not version.isspace()
    assert version == (cache_identity.Path(cache_identity.__file__).resolve().parents[2]
                       / "PIPELINE_VERSION").read_text().split()[0]


def test_pinned_corpus_identity_ignores_what_the_database_has_committed_since(tmp_path):
    db = tmp_path / "corpus.sqlite"
    db.write_bytes(b"one")
    before = cache_identity.pinned_corpus_identity(db)
    db.write_bytes(b"two, after more writes")
    assert cache_identity.pinned_corpus_identity(db) == before
    assert cache_identity.pinned_corpus_identity(tmp_path / "other.sqlite") != before
