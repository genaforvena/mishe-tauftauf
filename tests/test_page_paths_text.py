from mishe_tauftauf import page_paths_text
from mishe_tauftauf import release_promotion as p


def test_referenced_modules_read_a_bare_module_used_with_an_attribute():
    # Measured on release a722fd1e51bc: docs/claude-quota.md names
    # `engine_router.has_free_route` and the reviewer answered unknown for want
    # of src/mishe_tauftauf/engine_router.py. A page that does not spell the
    # dotted package name must still resolve the module file.
    groups = page_paths_text.referenced_modules(
        "the router checks `engine_router.has_free_route` before choosing")
    assert any("src/mishe_tauftauf/engine_router.py" in group for group in groups)


def test_referenced_modules_do_not_read_a_path_suffix_as_a_bare_module():
    # `engine/routes.json` is a path token, not a module named `routes` with an
    # attribute; its `routes.json` tail must not produce module candidates.
    groups = page_paths_text.referenced_modules(
        "a candidate in `engine/routes.json` can override the default")
    assert not any(name.endswith("routes.py") or name.endswith("routes/__init__.py")
                   for group in groups for name in group)


def test_described_paths_include_a_bare_module_named_by_a_page(tmp_path):
    source = tmp_path / "release"
    (source / "docs").mkdir(parents=True)
    (source / "src" / "mishe_tauftauf").mkdir(parents=True)
    (source / "src" / "mishe_tauftauf" / "engine_router.py").write_text(
        "def has_free_route():\n    return True\n")
    (source / "docs" / "claude-quota.md").write_text(
        "the router calls `engine_router.has_free_route` with `require_slot=True`\n")
    got = p._described_paths(source, ["docs/claude-quota.md"], [])
    assert "src/mishe_tauftauf/engine_router.py" in got


def test_described_paths_do_not_turn_a_dotted_package_name_into_a_bare_root(tmp_path):
    # `mishe_tauftauf.wall_patch.review` is already resolved by the dotted rule;
    # its first part must not also match as a bare module and pull the package
    # __init__.py into the request.
    source = tmp_path / "release"
    (source / "docs").mkdir(parents=True)
    (source / "src" / "mishe_tauftauf").mkdir(parents=True)
    (source / "src" / "mishe_tauftauf" / "__init__.py").write_text("")
    (source / "src" / "mishe_tauftauf" / "wall_patch.py").write_text(
        "def review():\n    pass\n")
    (source / "docs" / "mesh.md").write_text(
        "see `mishe_tauftauf.wall_patch.review` for the gate\n")
    got = p._described_paths(source, ["docs/mesh.md"], [])
    assert "src/mishe_tauftauf/wall_patch.py" in got
    assert "src/mishe_tauftauf/__init__.py" not in got
