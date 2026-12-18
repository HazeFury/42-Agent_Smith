def resolve_path(filepath: str, testbed_path: str) -> str:
    """Turn a path the model gave into a real path inside the repository.

    The prompt always says /testbed, in both modes. Here that prefix
    becomes the real root. The result is normalised, so that '..' is
    resolved before the path is checked, and refused if it leaves the
    repository.

    Args:
        filepath: Path as the model wrote it: under /testbed, or
            relative to the repository.
        testbed_path: The real root. Must be absolute and normalised
            already.

    Returns:
        An absolute path inside the repository.

    Raises:
        ToolError: If the path leaves the repository.
    """
