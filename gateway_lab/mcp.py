"""Explicit grants for the isolated Gateway copy with the chat guard patch."""

import json
import time
from contextvars import ContextVar
from uuid import uuid4

from cynthia.tools import NAMES, SCHEMAS


class ReadDenied(Exception):
    """Authorization failed before dispatch."""


class McpReads:
    def __init__(self, client, registry, enabled):
        self.client = client
        self.registry = registry
        self.enabled = enabled
        self.grants = {}
        self.current = ContextVar("chat_mcp_call", default=None)

    async def authorize(self, name, *, url, auth_env_var=""):
        """Bind to this server instance and the exact discovered schema. Never auto-grant."""
        if name not in NAMES:
            raise ReadDenied
        _, server, _ = name.split(".")
        row = await self.client.get_server_by_name(server)
        if row is None or row["url"] != url or row["auth_env_var"] != auth_env_var:
            raise ReadDenied
        await self.client.register_server_tools(row, chat_guards={name: self._check})
        tool = self.registry.get(name)
        self.grants[name] = (row["id"], url, auth_env_var, tool, uuid4().hex)
        if not await self._active(name):
            self.revoke(name)
            raise ReadDenied

    def revoke(self, name):
        self.grants.pop(name, None)

    async def _active(self, name):
        grant = self.grants.get(name)
        if not grant:
            return False
        sid, url, auth, tool, _ = grant
        _, server, original = name.split(".")
        db = self.client.get_db()
        async with db.execute(
            """SELECT s.enabled,s.url,s.auth_env_var,s.tool_allowlist,c.risk,c.schema_json
               FROM mcp_servers s JOIN mcp_tools_cache c ON s.name=c.server
               WHERE s.id=? AND s.name=? AND c.original_name=? AND c.namespaced_name=?""",
            (sid, server, original, name),
        ) as cursor:
            row = await cursor.fetchone()
        if (not row or not row["enabled"] or not self.enabled()
                or row["url"] != url or row["auth_env_var"] != auth
                or row["risk"] != "readonly" or not tool or not tool.enabled
                or self.registry.get(name) is not tool or tool.risk != "readonly"
                or "chat" not in tool.allowed_sources or self.grants.get(name) is not grant):
            return False
        try:
            self.client._validate_url(url)
            allowed = json.loads(row["tool_allowlist"])
            return (isinstance(allowed, list) and original in allowed
                    and json.loads(row["schema_json"]) == tool.parameters
                    == SCHEMAS[name].model_json_schema())
        except (ValueError, self.client.McpConfigError):
            return False

    async def available(self):
        return {name for name in tuple(self.grants) if await self._active(name)}

    async def _check(self, row, original, args, trace_id):
        current = self.current.get()
        if current is None:
            raise ReadDenied
        call, audit_id, grant = current
        name = f"mcp.{row['name']}.{original}"
        if (trace_id != audit_id or call.name != name or call.args != args
                or (row["id"], row["url"], row["auth_env_var"]) != grant[:3]
                or not await self._active(name) or self.grants.get(name) is not grant
                or time.time() >= call.deadline):
            raise ReadDenied

    def epochs(self, names):
        if not set(names) <= self.grants.keys():
            raise ReadDenied
        return {name: self.grants[name][-1] for name in names}

    async def invoke(self, call, audit_id, epoch):
        if not await self._active(call.name) or self.grants[call.name][-1] != epoch:
            raise ReadDenied
        token = self.current.set((call, audit_id, self.grants[call.name]))
        try:
            result = await self.registry.invoke(call.name, dict(call.args), source="chat",
                                                trace_id=audit_id)
        except (self.registry.ToolDenied, self.registry.ToolNotFound) as exc:
            raise ReadDenied from exc
        except self.registry.ToolExecutionError as exc:
            if isinstance(exc.__cause__, ReadDenied):
                raise ReadDenied from exc
            raise
        finally:
            self.current.reset(token)
        return result["content_text"]
