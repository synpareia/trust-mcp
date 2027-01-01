"""Entry point for the Synpareia Trust Toolkit MCP server."""

# Importing tools and resources registers them with the MCP server (side-effect)
import synpareia_trust_mcp.resources  # noqa: F401, E402
import synpareia_trust_mcp.tools  # noqa: F401, E402
from synpareia_trust_mcp.app import mcp

#: `server` is the entry-point module, and `mcp` is half of what it exists to expose: the
#: in-tree consumers of the server object import it from here (`grep -rn
#: 'synpareia_trust_mcp.server import' trust-toolkit sdk tests scripts src`). Under
#: `no_implicit_reexport` that intent has to be stated rather than inferred from the
#: import above, which mypy reads as private.
#:
#: This narrows `from … import *`, which is a runtime effect in a published package. No
#: star-import of this module exists in the roots grepped above; a downstream consumer of
#: the wheel is outside what this repo can observe.
__all__ = ["main", "mcp"]


def main() -> None:
    """Run the MCP server (stdio transport)."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
