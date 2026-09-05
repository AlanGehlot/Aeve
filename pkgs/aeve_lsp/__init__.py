# ──────────────────────────────────────────────────────────────────
# aeve_lsp/__init__.py — Drop-in LSP overlay for Aeve
# ──────────────────────────────────────────────────────────────────
"""
aeve_lsp — persistent language server overlay for Aeve.

Usage (in aeve_server.py startup):

    try:
        import aeve_lsp
        aeve_lsp.register(workspace_root)
    except ImportError:
        pass  # aeve_lsp not installed, Aeve works fine without it

Delete the entire aeve_lsp/ folder and Aeve is identical to before.
"""

from memory.logger import get_logger

logger = get_logger(__name__)

_registered = False
_original_check_syntax = None
_original_check_file = None


def register(workspace_root: str = None):
    """
    Monkey-patch check_syntax and check_file to query persistent
    LSP servers before falling back to existing CLI checkers.
    """
    global _registered, _original_check_syntax, _original_check_file

    if _registered:
        return

    from aeve_lsp.manager import LspManager
    from thinking import lsp_client, verify

    # Initialize the manager (but don't start any servers yet — lazy)
    if workspace_root:
        LspManager.init(workspace_root)

    # Save originals
    _original_check_syntax = lsp_client.check_syntax
    _original_check_file = verify.check_file

    def check_syntax_with_lsp(file_path, lang="python"):
        """LSP-enhanced check_syntax: tries persistent server first."""
        mgr = LspManager.instance()
        if mgr:
            result = mgr.get_diagnostics(file_path)
            if result is not None:
                return result
        return _original_check_syntax(file_path, lang)

    def check_file_with_lsp(path):
        """LSP-enhanced check_file: tries persistent server first."""
        mgr = LspManager.instance()
        if mgr:
            result = mgr.check_file(path)
            if result is not None:
                return result
        return _original_check_file(path)

    # Apply monkey-patches
    lsp_client.check_syntax = check_syntax_with_lsp
    verify.check_file = check_file_with_lsp

    _registered = True
    logger.info("aeve_lsp: registered — persistent LSP overlay active")


def update_workspace(workspace_root: str):
    """Update the workspace root (e.g. when user switches projects)."""
    from aeve_lsp.manager import LspManager
    mgr = LspManager.instance()
    if mgr:
        mgr.shutdown_all()
    LspManager.init(workspace_root)


def notify_change(file_path: str, content: str = None):
    """Notify LSP that a file was edited (call after writing to disk)."""
    from aeve_lsp.manager import LspManager
    mgr = LspManager.instance()
    if mgr:
        if content is None:
            try:
                with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read()
            except Exception:
                return
        mgr.notify_change(file_path, content)


def shutdown():
    """Clean shutdown of all LSP server subprocesses."""
    global _registered, _original_check_syntax, _original_check_file

    from aeve_lsp.manager import LspManager
    mgr = LspManager.instance()
    if mgr:
        mgr.shutdown_all()

    # Restore original functions
    if _original_check_syntax:
        from thinking import lsp_client
        lsp_client.check_syntax = _original_check_syntax
    if _original_check_file:
        from thinking import verify
        verify.check_file = _original_check_file

    _registered = False
    logger.info("aeve_lsp: shutdown — restored original check functions")
