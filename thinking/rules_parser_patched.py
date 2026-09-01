import os
from memory.logger import get_logger

logger = get_logger(__name__)

def get_project_rules(base_dir: str) -> str:
    """
    Scans the project root for common convention/rule files (CLAUDE.md, .cursorrules, .env.example)
    and returns them as a compiled string to inject into the LLM system prompt.
    """
    target_files = [".cursorrules", "CLAUDE.md", ".env.example"]
    compiled_rules = []

    # Rules Aeve learned from the user in earlier sessions. Kept in a plain
    # markdown file the user can edit or delete by hand - see memory/directives.py
    try:
        from memory.directives import DirectiveStore
        learned = DirectiveStore(base_dir).render_for_prompt()
        if learned:
            compiled_rules.append(learned)
            logger.info("Loaded learned directives from AEVE_RULES.md")
    except Exception as e:
        logger.warning(f"Could not load learned directives: {e}")

    for filename in target_files:
        filepath = os.path.join(base_dir, filename)
        if os.path.exists(filepath):
        from memory.directives import DirectiveStore
        learned = DirectiveStore(base_dir).render_for_prompt()
        if learned:
            compiled_rules.append(learned)
            logger.info("Loaded learned directives from AEVE_RULES.md")
    except Exception as e:
        logger.warning(f"Could not load learned directives: {e}")

    for filename in target_files:
        filepath = os.path.join(base_dir, filename)
        if os.path.exists(filepath):
            try:
                with open(filepath, 'r', encoding='utf-8') as f:
                    content = f.read()
                    if content.strip():
                        compiled_rules.append(f"--- PROJECT RULES FROM {filename} ---\n{content}\n")
                        logger.info(f"Loaded project rules from {filename}")
            except Exception as e:
                logger.warning(f"Failed to read project rule file {filename}: {e}")

    if not compiled_rules:
        return ""

    return "\n" + "\n".join(compiled_rules) + "\n"
