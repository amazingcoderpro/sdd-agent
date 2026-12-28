"""User-facing error type, kept distinct from SDK and network exceptions.

Subclassing ValueError is deliberate: the startup block in `agent.main()` catches
configuration problems with `except (OSError, ValueError)`, and the tool layer has
always raised ValueError. Keeping that inheritance lets the new type slot in
without widening any existing except clause.

@changelog
| Version | Change | Links |
| v5.0.0 | Separate user-readable errors from transport failures | REQ: v5 error routing TECH: AgentError subclasses ValueError |
/@changelog

@author charleswwu
"""


class AgentError(ValueError):
    """An error whose message is meaningful enough to show verbatim.

    Everything else - SDK, network and programming errors - gets a generic hint
    instead, with the detail left to the traceback under SDD_DEBUG=1.
    """
