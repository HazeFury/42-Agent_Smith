"""Tests for the sandbox import allowlist rule.

The rule in src.core.allowlist is the single source of truth applied by both
sandbox checkpoints (static AST analysis and the guarded __import__), so its
edge cases are pinned here rather than on any one caller.

If the module moves to src/sandbox/ (see its docstring), only the import
below changes.
"""

from src.core.allowlist import is_import_authorized


class TestImportAuthorization:
    """Test suite for src.core.allowlist.is_import_authorized."""

    def test_empty_allowlist_rejects_all(self) -> None:
        """Ensure an empty allowlist denies any import attempt."""
        assert not is_import_authorized("math", [])
        assert not is_import_authorized("os", [])
        assert not is_import_authorized("sys", [])

    def test_exact_module_match(self) -> None:
        """Ensure exact matches are accepted and non-matches rejected."""
        patterns = ["math", "json"]
        assert is_import_authorized("math", patterns)
        assert is_import_authorized("json", patterns)
        assert not is_import_authorized("cmath", patterns)
        assert not is_import_authorized("os", patterns)

    def test_wildcard_authorizes_submodules_and_base(self) -> None:
        """Ensure pattern.* authorizes both submodules and the base package."""
        patterns = ["collections.*"]
        assert is_import_authorized("collections", patterns)
        assert is_import_authorized("collections.abc", patterns)
        assert is_import_authorized("collections.abc.Mapping", patterns)
        assert not is_import_authorized("os", patterns)

    def test_wildcard_does_not_match_module_prefix_collision(self) -> None:
        """Ensure collections.* does not match collections_extended."""
        patterns = ["collections.*"]
        assert not is_import_authorized("collections_extended", patterns)
        assert not is_import_authorized("collections_utils", patterns)

    def test_mixed_rules_allowlist(self) -> None:
        """Ensure mixed exact and wildcard rules work simultaneously."""
        patterns = ["math", "collections.*", "typing"]
        assert is_import_authorized("math", patterns)
        assert is_import_authorized("collections", patterns)
        assert is_import_authorized("collections.defaultdict", patterns)
        assert is_import_authorized("typing", patterns)
        assert not is_import_authorized("subprocess", patterns)

    def test_bare_wildcard_is_not_a_catch_all(self) -> None:
        """Ensure a lone '.*' pattern does not authorize everything."""
        assert not is_import_authorized("os", [".*"])
        assert not is_import_authorized("subprocess", [".*"])

    def test_module_matching_is_case_sensitive(self) -> None:
        """Ensure casing is not normalised away."""
        assert not is_import_authorized("Math", ["math"])
        assert not is_import_authorized("OS", ["os"])

    def test_empty_module_name_is_rejected(self) -> None:
        """Ensure an empty module name never slips through."""
        assert not is_import_authorized("", ["math", "collections.*"])


class TestImportAuthorizationAgainstSubjectDefaults:
    """Pin the allowlist from the subject (Section V.2)."""

    #: Valeur exacte du sujet pour authorized_imports.
    SUBJECT_DEFAULTS = [
        "math", "math.*",
        "collections", "collections.*",
        "itertools", "re", "json",
        "typing", "typing.*",
        "functools", "operator",
        "heapq", "bisect", "copy",
        "string", "random",
        "datetime", "datetime.*",
        "array", "cmath",
    ]

    def test_subject_defaults_allow_expected_modules(self) -> None:
        """Ensure the documented stdlib surface is reachable."""
        for module_name in (
            "math", "collections.abc", "itertools", "re", "json",
            "typing", "functools", "operator", "heapq", "bisect",
            "copy", "string", "random", "datetime.timezone", "array",
            "cmath",
        ):
            assert is_import_authorized(module_name, self.SUBJECT_DEFAULTS)

    def test_subject_defaults_block_dangerous_modules(self) -> None:
        """Ensure the escape-prone modules stay out."""
        for module_name in (
            "os", "os.path", "sys", "subprocess", "socket", "shutil",
            "importlib", "ctypes", "pickle", "builtins", "multiprocessing",
            "pty", "signal", "resource", "threading", "http.client",
            "urllib.request",
        ):
            assert not is_import_authorized(
                module_name, self.SUBJECT_DEFAULTS
            )
