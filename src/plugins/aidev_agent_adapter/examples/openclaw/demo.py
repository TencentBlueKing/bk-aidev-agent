"""Compatibility entrypoint for existing OpenClaw demo images."""

from aidev_agent_adapter.runtimes.openclaw.runner import main, run

__all__ = ["main", "run"]

if __name__ == "__main__":
    main()
