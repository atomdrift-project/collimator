"""Tests for Azoth runtime bundle staging."""

from __future__ import annotations

import json
from hashlib import sha256

import pytest

from scripts.stage_azoth_runtime_bundle import _stage_feature_spec, stage_runtime_bundle
from collimator import bundle


def test_staging_preserves_the_calibrated_feature_spec_byte_for_byte(tmp_path) -> None:
    src = tmp_path / "src_feature_spec.json"
    dst = tmp_path / "staged" / "feature_spec.json"
    src.write_text(json.dumps({
        "version": 17,
        "abi_version": 17,
        "presence_vocab": [],
        "bigram_vocab": [],
        "trigram_vocab": [],
        "feature_names": [
            "maxcrit:objectives/evasion",
            "unsigned_bigram:a>b",
            "trigram:a>b>c",
            "agg:max_crit",
        ],
        "total_features": 4,
    }))

    _stage_feature_spec(src, dst)

    assert dst.read_bytes() == src.read_bytes()


def test_staging_keeps_current_and_effective_configuration_snapshots(tmp_path,monkeypatch):
    from scripts import stage_azoth_runtime_bundle as stage
    source=tmp_path/'source';source.mkdir();target=tmp_path/'target'
    (source/'model.onnx').write_bytes(b'model')
    for name in ['feature_spec.json','accepted_config.json','training_config.json']:
        (source/name).write_text(json.dumps({'source':name}))
    monkeypatch.setattr(stage.bundle,'model_files',lambda root:[root/'model.onnx'])
    assert stage._copy_route(source,target)
    for name in ['accepted_config.json','training_config.json']:
        assert (target/name).read_bytes()==(source/name).read_bytes()


def test_staging_preserves_required_member_pooling_pair_and_rejects_stale_model(tmp_path) -> None:
    source = tmp_path / "source"
    target = tmp_path / "staged"
    general = source / "general"
    general.mkdir(parents=True)
    (general / "feature_spec.json").write_text("{}")
    (general / "model.onnx").write_bytes(b"general model")
    (source / "route_policies.json").write_text('{"routes":{}}')
    config = source / "config.json"
    descriptor, model = (source / name for name in bundle.NPM_MEMBER_POOL_FILES)
    model.write_bytes(b"member model")
    descriptor.write_text(json.dumps({
        "schema": "azoth.npm_member_pooling.v1",
        "cutoff": 0.99,
        "model_sha256": sha256(b"member model").hexdigest(),
    }))
    config.write_text(json.dumps({"required_routes": [bundle.NPM_MEMBER_POOL_ROUTE]}))

    stage_runtime_bundle(source, target)

    assert (target / model.name).read_bytes() == model.read_bytes()
    assert (target / descriptor.name).read_bytes() == descriptor.read_bytes()
    model.write_bytes(b"different model")
    with pytest.raises(SystemExit, match="model digest differs"):
        stage_runtime_bundle(source, target)
    assert (target / model.name).read_bytes() == b"member model"
    config.write_text("{}")
    with pytest.raises(SystemExit, match="require .* in required_routes"):
        stage_runtime_bundle(source, target)


def test_explicit_member_pooling_attachment_only_changes_the_staged_bundle(tmp_path) -> None:
    source = tmp_path / "source"
    target = tmp_path / "staged"
    general = source / "general"
    general.mkdir(parents=True)
    (general / "feature_spec.json").write_text("{}")
    (general / "model.onnx").write_bytes(b"general model")
    (source / "route_policies.json").write_text('{"routes":{}}')
    config = dict(required_routes=["general"])
    (source / "config.json").write_text(json.dumps(config))
    model = tmp_path / "trained.onnx"
    model.write_bytes(b"member model")

    stage_runtime_bundle(source, target, npm_pool_model=model, npm_pool_cutoff=0.99)

    assert json.loads((source / "config.json").read_text()) == config
    staged_config = json.loads((target / "config.json").read_text())
    assert staged_config["required_routes"] == ["general", bundle.NPM_MEMBER_POOL_ROUTE]
    descriptor, staged_model = bundle.npm_member_pool_files(target, staged_config)
    assert json.loads(descriptor.read_text())["cutoff"] == 0.99
    assert staged_model.read_bytes() == model.read_bytes()


def test_source_linked_staging_requires_the_same_pool_cutoff(tmp_path) -> None:
    source = tmp_path / "base"
    pooled = tmp_path / "pooled"
    target = tmp_path / "staged"
    general = source / "general"
    general.mkdir(parents=True)
    (general / "feature_spec.json").write_text("{}")
    (general / "model.onnx").write_bytes(b"general model")
    (source / "route_policies.json").write_text('{"routes":{}}')
    (source / "config.json").write_text("{}")
    pool_model = tmp_path / "pool.onnx"
    pool_model.write_bytes(b"member model")
    stage_runtime_bundle(source, pooled, npm_pool_model=pool_model, npm_pool_cutoff=0.9)

    proof = tmp_path / "calibration.json"
    linked_model = tmp_path / "model.onnx"
    linked_model.write_bytes(b"source-linked model")
    pool_descriptor = pooled / bundle.NPM_MEMBER_POOL_FILES[0]
    proof.write_text(json.dumps({
        "source_sha256": bundle.npm_member_pool_source_digest(pooled),
        "pool_descriptor_sha256": sha256(pool_descriptor.read_bytes()).hexdigest(),
        "model_sha256": sha256(linked_model.read_bytes()).hexdigest(),
        "cutoff": 0.98,
    }))
    stage_runtime_bundle(pooled, target, npm_linked_calibration=proof)
    config = json.loads((target / "config.json").read_text())
    assert config["required_routes"] == [bundle.NPM_MEMBER_POOL_ROUTE, bundle.NPM_SOURCE_LINKED_ROUTE]
    descriptor, model = bundle.npm_source_linked_files(target, config)
    assert json.loads(descriptor.read_text())["cutoff"] == 0.98
    assert model.read_bytes() == linked_model.read_bytes()
    restaged = tmp_path / "restaged"
    stage_runtime_bundle(target, restaged)
    copied = bundle.npm_source_linked_files(restaged, json.loads((restaged / "config.json").read_text()))
    assert [path.read_bytes() for path in copied] == [descriptor.read_bytes(), model.read_bytes()]

    changed = json.loads(pool_descriptor.read_text())
    changed["cutoff"] = 0.8
    pool_descriptor.write_text(json.dumps(changed))
    with pytest.raises(SystemExit, match="source bundle differs"):
        stage_runtime_bundle(pooled, target, npm_linked_calibration=proof)
    assert bundle.npm_source_linked_files(target, config) == (descriptor, model)


def test_a_level_curve_bundle_raises_only_the_spec_version(tmp_path) -> None:
    from collimator import ladder
    from scripts.stage_azoth_runtime_bundle import LEVEL_CURVE_SPEC_VERSION

    src = tmp_path / "src_feature_spec.json"
    raw = b'{\n  "version": 27,\n  "abi_version": 23,\n  "presence_vocab": ["a", "b"],\n  "total_features": 2\n}\n'
    src.write_bytes(raw)
    dst = tmp_path / "staged" / "feature_spec.json"
    _stage_feature_spec(src, dst, min_version=LEVEL_CURVE_SPEC_VERSION)
    assert dst.read_bytes() == raw.replace(b'"version": 27', b'"version": 28')
    stamp = json.loads((dst.parent / ladder.SPEC_STAMP_FILE).read_text())
    assert stamp == {"from": 27, "to": 28, "calibrated_spec_revision": sha256(raw).hexdigest()}
    assert ladder.calibrated_spec_revision(dst.parent) == sha256(raw).hexdigest()
    newer = tmp_path / "newer.json"
    newer.write_bytes(raw.replace(b"27", b"30"))
    _stage_feature_spec(newer, tmp_path / "n" / "feature_spec.json", min_version=LEVEL_CURVE_SPEC_VERSION)
    assert (tmp_path / "n" / "feature_spec.json").read_bytes() == newer.read_bytes()
    assert not (tmp_path / "n" / ladder.SPEC_STAMP_FILE).exists()
