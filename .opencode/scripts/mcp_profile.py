"""Pure profiling of MCP servers in an opencode V2 configuration.

``disable_all_except`` builds an independent copy of a configuration dict in
which every declared MCP server carries ``disabled`` set by an exact-name
allowlist. It does no I/O, never mutates its input, never adds ``update``
or sandbox stubs, and never invents declarations.

Accepted shape (anything else raises :class:`McpProfileError`):

- ``config`` is a mapping; ``mcp`` (when present) is a mapping;
- ``mcp.servers`` (when present) is a mapping of V2 declarations;
- legacy flat declarations ``mcp.<name>`` may sit next to ``mcp.servers``
  while the name sets do not intersect: in the returned copy they are
  normalised into ``mcp.servers`` (their legacy ``enabled`` flag is dropped,
  ``disabled`` is added); a name present in both forms is a collision;
- a declaration is complete when it is a mapping with ``type`` ``"local"``
  (non-empty ``command`` list of strings, no ``url``) or ``"remote"``
  (non-empty ``url`` string, no ``command``); other ``type`` values are
  unsupported.

Flag rules:

- every server gets ``disabled = name not in allowlist``;
- servers-form declarations that already carry a legacy ``enabled`` get it
  synced inversely (``enabled = not disabled``); ``enabled`` is never added
  where absent;
- error messages never quote configuration values.
"""
import copy

__all__ = ["McpProfileError", "disable_all_except"]

_COLLECTIONS = (list, tuple, set, frozenset)


class McpProfileError(ValueError):
    """Raised on an unsupported or ambiguous MCP configuration shape."""


def _reject(reason):
    """Raise without echoing any configuration value."""
    raise McpProfileError(reason)


def _check_allowlist(allowlist):
    if isinstance(allowlist, (str, bytes)) or not isinstance(allowlist, _COLLECTIONS):
        _reject("allowlist must be a collection of names, not a string or scalar")
    if not all(isinstance(name, str) for name in allowlist):
        _reject("allowlist must contain only names")
    return set(allowlist)


def _check_complete(decl):
    """A declaration must be a typed local/remote form with a matching transport."""
    if not isinstance(decl, dict):
        _reject("server declaration must be a mapping")
    kind = decl.get("type")
    if not isinstance(kind, str) or kind not in ("local", "remote"):
        _reject("server declaration has an unsupported or missing type")
    command = decl.get("command")
    url = decl.get("url")
    if kind == "local":
        if not (isinstance(command, list) and command and all(isinstance(part, str) for part in command)):
            _reject("local server declaration needs a non-empty command list of strings")
        if "url" in decl:
            _reject("local server declaration must not carry a url")
    else:
        if not (isinstance(url, str) and url):
            _reject("remote server declaration needs a non-empty url string")
        if "command" in decl:
            _reject("remote server declaration must not carry a command")


def disable_all_except(config, allowlist=()):
    """Return an independent copy of *config* with MCP servers disabled by allowlist."""
    if not isinstance(config, dict):
        _reject("configuration must be a mapping")
    allowed = _check_allowlist(allowlist)

    mcp = config.get("mcp")
    flat = {}
    servers = {}
    if "mcp" in config:
        if not isinstance(mcp, dict):
            _reject("mcp must be a mapping")
        servers = mcp.get("servers", {})
        if not isinstance(servers, dict):
            _reject("mcp.servers must be a mapping")
        flat = {name: decl for name, decl in mcp.items() if name != "servers"}
        for name, decl in flat.items():
            if not isinstance(decl, dict):
                _reject("flat MCP declaration must be a mapping")
            if "disabled" in decl:
                _reject("flat MCP declaration must not carry the disabled flag")
        if set(flat) & set(servers):
            _reject("server declared twice in flat and servers form")

    unknown = allowed - (set(flat) | set(servers))
    if unknown:
        _reject(f"allowlist has {len(unknown)} name(s) missing from declared servers")
    if mcp is None:
        return copy.deepcopy(config)
    for decl in list(flat.values()) + list(servers.values()):
        _check_complete(decl)

    out = copy.deepcopy(config)
    out_mcp = out["mcp"]
    out_servers = out_mcp.setdefault("servers", {}) if flat else out_mcp.get("servers", {})
    for name, decl in flat.items():
        moved = copy.deepcopy(decl)
        moved.pop("enabled", None)
        moved["disabled"] = name not in allowed
        out_servers[name] = moved
        del out_mcp[name]
    for name, decl in out_servers.items():
        decl["disabled"] = name not in allowed
        if "enabled" in decl:
            decl["enabled"] = not decl["disabled"]
    return out
