"""Мозги: адаптеры, которые на каждую команду запускают Claude Code или Codex."""
from ..api import Brain, ZaykaError
from .common import Cancelled  # noqa: F401  ядру удобно отличать остановку от сбоя


def neighbour(name: str) -> tuple[str, str] | None:
    """Второй мозг, если он есть на компьютере: (название, программа)."""
    from . import common
    from .claude import CLAUDES
    from .codex import APPS
    title, path = ("Claude Code", common.find("claude", *CLAUDES)) if name == "codex" else ("Codex", common.find("codex", *APPS))
    return (title, path) if path else None


def create(name: str, cfg: dict, secrets: dict) -> Brain:
    if name == "claude":
        from .claude import Claude
        return Claude(cfg, secrets)
    if name == "codex":
        from .codex import Codex
        return Codex(cfg, secrets)
    raise ZaykaError(f"Неизвестный мозг: {name}. Есть claude и codex.")
