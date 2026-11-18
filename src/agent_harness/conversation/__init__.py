"""Declarative conversation definitions, independent of the review pipeline."""

from .specs import AgentSpec, ResolvedAgentSpec, ResolvedTeamSpec, TeamSpec

__all__ = ["AgentSpec", "TeamSpec", "ResolvedAgentSpec", "ResolvedTeamSpec"]
