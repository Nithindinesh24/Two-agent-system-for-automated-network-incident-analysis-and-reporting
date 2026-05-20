"""
cleanup.py — Remove all __pycache__ directories and .pyc / .pyo files
Usage:
    python cleanup.py              # cleans from current working directory
    python cleanup.py /path/to/dir # cleans from a specific directory
"""

import os
import shutil
import sys
import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)
log = logging.getLogger("cleanup")


def clean_pycache(root_dir: str) -> dict:
    stats = {
        "pycache_dirs_removed": 0,
        "pyc_files_removed":    0,
        "pyo_files_removed":    0,
        "errors":               [],
    }

    for dirpath, dirnames, filenames in os.walk(root_dir, topdown=True):

        # ── Remove __pycache__ directories ───────────────────────────────────
        if "__pycache__" in dirnames:
            pycache_path = os.path.join(dirpath, "__pycache__")
            try:
                shutil.rmtree(pycache_path)
                log.info("REMOVED dir  | %s", pycache_path)
                stats["pycache_dirs_removed"] += 1
                dirnames.remove("__pycache__")   # don't recurse into it
            except Exception as exc:
                log.error("FAILED  dir  | %s | %s", pycache_path, exc)
                stats["errors"].append(str(exc))

        # ── Remove stray .pyc / .pyo files (outside __pycache__) ─────────────
        for filename in filenames:
            if filename.endswith(".pyc"):
                filepath = os.path.join(dirpath, filename)
                try:
                    os.remove(filepath)
                    log.info("REMOVED file | %s", filepath)
                    stats["pyc_files_removed"] += 1
                except Exception as exc:
                    log.error("FAILED  file | %s | %s", filepath, exc)
                    stats["errors"].append(str(exc))

            elif filename.endswith(".pyo"):
                filepath = os.path.join(dirpath, filename)
                try:
                    os.remove(filepath)
                    log.info("REMOVED file | %s", filepath)
                    stats["pyo_files_removed"] += 1
                except Exception as exc:
                    log.error("FAILED  file | %s | %s", filepath, exc)
                    stats["errors"].append(str(exc))

    return stats


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()

    if not os.path.isdir(target):
        log.error("Directory not found: %s", target)
        sys.exit(1)

    log.info("━━━ Cleanup START | root=%s ━━━", target)
    result = clean_pycache(target)
    log.info("━━━ Cleanup DONE ━━━")
    log.info("  __pycache__ dirs removed : %d", result["pycache_dirs_removed"])
    log.info("  .pyc files removed       : %d", result["pyc_files_removed"])
    log.info("  .pyo files removed       : %d", result["pyo_files_removed"])

    if result["errors"]:
        log.warning("  Errors encountered       : %d", len(result["errors"]))
        for e in result["errors"]:
            log.warning("    → %s", e)
    else:
        log.info("  Errors                   : 0")