### Fixed — commit hook: fallback interpreter from the main working tree, not a fixed path

The pre-commit hook runs two Python scripts, the template-class check and the
scope review, with `python` from the PATH. Without one, it fell back to a path
written into the hook, which existed on one development machine only; anywhere
else, both checks were then skipped without a word. The hook now asks git for
the main working tree and takes `.venv/Scripts/python.exe` (the Windows
layout, as before) from there, also when it runs in a linked worktree.
`tests/test_hook_script_checks.py` runs the hook that way in a throwaway
repository.
