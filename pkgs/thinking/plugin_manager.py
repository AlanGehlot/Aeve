"""
Aeve Plugin Manager.
Discovers and dynamically loads external plugins (tools, modules) at startup
so B2B and enterprise users can extend the agent without modifying core code.
"""

import os
import sys
import importlib.util
from memory.logger import get_logger

logger = get_logger(__name__)

def get_plugins_dir(workspace_root: str = None) -> str:
    """Returns the absolute path to the plugins directory."""
    if workspace_root:
        return os.path.join(workspace_root, ".aeve", "plugins")
    
    # Fallback to global plugins if no workspace is active
    from config import DEFAULT_CONFIG
    active = getattr(DEFAULT_CONFIG, "active_project_id", None)
    proj = next((p for p in getattr(DEFAULT_CONFIG, "projects", []) if p.get("id") == active), None)
    if proj:
        roots = proj.get("paths") or ([proj.get("path")] if proj.get("path") else [])
        if roots:
            return os.path.join(roots[0], ".aeve", "plugins")
            
    # Default to home directory if absolutely necessary
    return os.path.expanduser("~/.aeve/plugins")

def load_plugins():
    """
    Scans the plugins directory and dynamically loads any .py files or packages.
    Plugin developers can use `@register("tool_name")` from `thinking.tool_registry`
    to inject new capabilities directly into the agent.
    """
    plugins_dir = get_plugins_dir()
    logger.info(f"Scanning for plugins in: {plugins_dir}")
    if not os.path.exists(plugins_dir):
        try:
            os.makedirs(plugins_dir, exist_ok=True)
        except OSError:
            pass
        return

    sys.path.insert(0, plugins_dir)

    for item in os.listdir(plugins_dir):
        if item.startswith("__") or item.startswith("."):
            continue
            
        full_path = os.path.join(plugins_dir, item)
        mod_name = None
        mod_file = None
        
        if os.path.isfile(full_path) and item.endswith(".py"):
            mod_name = item[:-3]
            mod_file = full_path
        elif os.path.isdir(full_path) and os.path.isfile(os.path.join(full_path, "__init__.py")):
            mod_name = item
            mod_file = os.path.join(full_path, "__init__.py")
            
        if not mod_name:
            continue

        try:
            logger.info(f"Loading Aeve plugin: {mod_name}")
            spec = importlib.util.spec_from_file_location(mod_name, mod_file)
            if spec and spec.loader:
                module = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = module
                spec.loader.exec_module(module)
                
                # Check if it has an async setup() function (optional)
                if hasattr(module, "setup"):
                    # We can't await here synchronously, so we expect plugins
                    # to do sync setup or provide a way to hook into the event loop.
                    pass
        except Exception as e:
            logger.error(f"Failed to load plugin {mod_name}: {e}")
            
    # Remove from sys.path to avoid pollution
    if sys.path[0] == plugins_dir:
        sys.path.pop(0)

# We can call this early in server startup so tools are registered
