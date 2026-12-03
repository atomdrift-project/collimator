"""In-place nightly cleanup clears regenerable models and score caches, nothing else."""

from scripts import clean_azoth_bundle as cleaner


def test_cleanup_clears_models_and_scores_but_keeps_cached_matrices(tmp_path):
    for route in ("general", "filegroups/native", "filetypes/pe"):
        directory = tmp_path / route
        (directory / "models").mkdir(parents=True)
        for name in ("model.onnx", "feature_spec.json", "training_provenance.json",
                     "calibration_scores.npz", "threshold_scores.npz", "calibrator.json"):
            (directory / name).write_text("regenerable")
        (directory / "models/seed_42.onnx").write_text("regenerable")
    cache = tmp_path / "general/cache/matrix.npz"
    cache.parent.mkdir()
    cache.write_bytes(b"expensive cached input")
    (tmp_path / "config.json").write_text("{}")
    (tmp_path / "specialists.json").write_text("{}")
    sibling = tmp_path / "notes/keep.txt"
    sibling.parent.mkdir()
    sibling.write_text("kept")

    assert cleaner.clean(tmp_path) == {"status": "cleaned"}

    assert cache.read_bytes() == b"expensive cached input"
    assert sibling.read_text() == "kept"
    assert not (tmp_path / "config.json").exists()
    assert not (tmp_path / "specialists.json").exists()
    for route in ("general", "filegroups/native", "filetypes/pe"):
        directory = tmp_path / route
        assert not (directory / "models").exists()
        assert [p.name for p in directory.iterdir() if p.is_file()] == []
    # A resumed rebuild can clean again once everything is already gone.
    assert cleaner.clean(tmp_path) == {"status": "cleaned"}


def test_cleanup_drops_a_frozen_auxiliary_manifest_left_by_older_bundles(tmp_path):
    manifest = tmp_path / ".retained_components/manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("{}")
    cleaner.clean(tmp_path)
    assert not manifest.parent.exists()


def test_first_build_cleanup_does_not_create_missing_directory(tmp_path):
    root = tmp_path / "absent"
    assert cleaner.clean(root) == {"status": "absent"}
    assert not root.exists()


def test_cleanup_unlinks_model_directory_symlink_without_deleting_its_target(tmp_path):
    external = tmp_path / "external"
    external.mkdir()
    (external / "model.onnx").write_bytes(b"preserve")
    root = tmp_path / "bundle"
    (root / "general").mkdir(parents=True)
    (root / "general/models").symlink_to(external, target_is_directory=True)
    cleaner.clean(root)
    assert not (root / "general/models").exists()
    assert (external / "model.onnx").read_bytes() == b"preserve"
