"""filefacts' file groups: the partition every filegroup route trains on.

`data/file_groups.json` is filefacts' `docs/file-groups.json`, vendored so a
route's membership is exactly the grouping filefacts reports at runtime.
Refresh it with `make sync-file-groups` when filefacts adds or regroups a type.
Labels are canonical filefacts labels; `data.expand_filetype_aliases` widens
them to the spellings older catalog rows were stored under.
"""

import json
import os
from pathlib import Path
import re

_TABLE = Path(__file__).parent / "data" / "file_groups.json"

FILE_GROUPS: dict[str, tuple[str, ...]] = {
    group: tuple(types)
    for group, types in json.loads(_TABLE.read_text(encoding="utf-8"))["groups"].items()
}

# Groups that never get a specialist. Single-stream compression is unwrapped
# by litmus and the inner file routed instead, so the wrapper has no signal
# of its own; `unknown` names no format at all.
UNTRAINED_GROUPS: frozenset[str] = frozenset({"compressed", "unknown"})

TRAINED_GROUPS: dict[str, tuple[str, ...]] = {
    group: types for group, types in FILE_GROUPS.items() if group not in UNTRAINED_GROUPS
}

# Canonical filefacts label → its group.
GROUP_OF: dict[str, str] = {ft: group for group, types in FILE_GROUPS.items() for ft in types}


def load_scoped_filegroup_routes(path: Path | str | None = None) -> dict[str, list[str]]:
    """Read explicitly registered filegroup routes keyed by canonical filetype."""
    from .data import route_filetype

    path = path or os.environ.get("AZOTH_SCOPED_FILEGROUP_ROUTES")
    if not path:
        return {}
    scopes = json.loads(Path(path).read_text())
    if (not isinstance(scopes, dict)
            or any(not filetype or route_filetype(filetype) != filetype
                   or not isinstance(routes, list) or not routes
                   or any(not isinstance(route, str) or not re.fullmatch(r"filegroups/[a-z0-9][a-z0-9_.-]*", route)
                          or route.endswith("_frozen") or route.split("/", 1)[1] in FILE_GROUPS
                          for route in routes)
                   or len(set(routes)) != len(routes) for filetype, routes in scopes.items())):
        raise ValueError(f"{path}: scoped filegroup routes must be distinct custom filegroups by canonical filetype, "
                         "with frozen routes excluded")
    return scopes


def scoped_filegroup_filetypes() -> dict[str, tuple[str, ...]]:
    """Invert the registry and expand stored spellings for corpus selection."""
    from .data import expand_route_filetypes

    routes: dict[str, list[str]] = {}
    for filetype, names in load_scoped_filegroup_routes().items():
        for name in names:
            routes.setdefault(name, []).append(filetype)
    return {route: expand_route_filetypes(tuple(filetypes)) for route, filetypes in routes.items()}
