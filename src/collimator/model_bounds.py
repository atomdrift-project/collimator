"""Conservative probability bounds for exported binary LightGBM ensembles."""

from collections import defaultdict
from pathlib import Path

import numpy as np

from . import bundle


def logit_bounds(root: Path) -> tuple[float, float] | None:
    """Bound the route's log-odds over every possible input by summing independent per-tree leaf extrema.

    Some combinations of leaves may be impossible: bounds are conservative.
    Return None for unsupported graphs rather than guess their output semantics.
    """
    import onnx

    bounds = []
    for path in bundle.model_files(root):
        if path.suffix != ".onnx":
            return None
        graph = onnx.load(path)
        classifiers = [n for n in graph.graph.node if n.op_type == "TreeEnsembleClassifier"]
        if len(classifiers) != 1:
            return None
        classifier = classifiers[0]
        # Exporters may wrap probabilities in Identity and multiplication by 1.
        # Follow only proven no-op transformations through to the graph output.
        outputs = {classifier.output[1]}
        ones = {v.name for v in graph.graph.initializer if np.all(onnx.numpy_helper.to_array(v) == 1)}
        for node in graph.graph.node:
            if (node.op_type == "Identity" and node.input[0] in outputs
                    or node.op_type == "Mul" and len(node.input) == 2
                    and any(node.input[i] in outputs and node.input[1-i] in ones for i in (0, 1))):
                outputs.update(node.output)
        if not any(output.name in outputs for output in graph.graph.output):
            return None
        attrs = {a.name: onnx.helper.get_attribute_value(a) for a in classifier.attribute}
        if (attrs.get("post_transform") != b"LOGISTIC"
                or attrs.get("classlabels_int64s") != [0, 1]
                or set(attrs.get("class_ids", [])) != {0}
                or attrs.get("base_values")):
            return None
        trees = defaultdict(list)
        for tree, weight in zip(attrs["class_treeids"], attrs["class_weights"], strict=True):
            trees[tree].append(weight)
        bounds.append((sum(min(weights) for weights in trees.values()),
                       sum(max(weights) for weights in trees.values())))
    if not bounds:
        return None
    # A mean or median of the members' probabilities lies within the members' extremes, so the extreme
    # margins bound the ensemble's log-odds. Allow float32 accumulation differences at inference.
    low, high = min(b[0] for b in bounds), max(b[1] for b in bounds)
    return float(low) - 1e-4 - 1e-6 * abs(low), float(high) + 1e-4 + 1e-6 * abs(high)
