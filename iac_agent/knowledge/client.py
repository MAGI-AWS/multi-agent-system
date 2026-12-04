"""Optional MCP protocol adapter. Only explicitly allowed read tools are callable."""

from ..tracing import observe
from ..budget import limited, timeout as budget_timeout

import asyncio
from datetime import timedelta
from urllib.parse import urlsplit


class KnowledgeError(Exception):
    def __init__(self, code="MCP_UNAVAILABLE"):
        super().__init__("The knowledge service could not complete this request.")
        self.code = code


class McpEndpoint:
    def __init__(self, name, url, *, timeout=12):
        parsed = urlsplit(url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "MCP endpoints must be configured HTTP(S) URLs without embedded credentials."
            )
        self.name, self.url, self.timeout = name, url, timeout

    async def _request(self, operation, arguments=None):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client
        import httpx

        def client_factory(headers=None, timeout=None, auth=None):
            return httpx.AsyncClient(
                headers=headers, timeout=timeout, auth=auth, follow_redirects=False
            )

        async with asyncio.timeout(budget_timeout(self.timeout)):
            async with streamablehttp_client(
                self.url,
                timeout=self.timeout,
                sse_read_timeout=self.timeout,
                httpx_client_factory=client_factory,
            ) as (read, write, _):
                async with ClientSession(
                    read, write, read_timeout_seconds=timedelta(seconds=self.timeout)
                ) as session:
                    await session.initialize()
                    tools = (await session.list_tools()).tools
                    if operation == "list":
                        return [
                            {"name": tool.name, "input_schema": tool.inputSchema}
                            for tool in tools[:100]
                        ]
                    tool = next(
                        (
                            item
                            for item in tools
                            if item.name == operation
                            or item.name.endswith("___" + operation)
                        ),
                        None,
                    )
                    if not tool:
                        raise KnowledgeError("MCP_TOOL_UNAVAILABLE")
                    result = await session.call_tool(tool.name, arguments or {})
                    if result.isError:
                        raise KnowledgeError("MCP_TOOL_FAILED")
                    content = [
                        block.text
                        for block in result.content
                        if getattr(block, "type", None) == "text"
                    ]
                    text = "\n".join(content)
                    if len(text.encode()) > 256 * 1024:
                        raise KnowledgeError("MCP_RESPONSE_TOO_LARGE")
                    return {
                        "text": text[:24000],
                        "structured": result.structuredContent,
                    }

    @observe('mcp.call', 'tool')
    @limited('tool')
    def request(self, operation="list", arguments=None):
        allowed = {
            "terraform": {"list", "search_provider_docs", "get_provider_details"},
            "aws-knowledge": {
                "list",
                "search_documentation",
                "read_documentation",
                "list_regions",
            },
            "aws-api": {"list", "call_aws"},
        }
        if operation not in allowed.get(self.name, set()):
            raise KnowledgeError("MCP_TOOL_NOT_ALLOWED")
        if (
            self.name == "aws-api"
            and operation == "call_aws"
            and arguments != {"cli_command": "aws sts get-caller-identity"}
        ):
            raise KnowledgeError("MCP_TOOL_NOT_ALLOWED")
        try:
            return asyncio.run(self._request(operation, arguments))
        except KnowledgeError:
            raise
        except Exception:
            raise KnowledgeError() from None

    def probe(self):
        try:
            tools = self.request()
            return {
                "id": self.name,
                "configured": True,
                "status": "up",
                "tool_count": len(tools),
                "account_verified": False,
            }
        except KnowledgeError as error:
            return {
                "id": self.name,
                "configured": True,
                "status": "down",
                "error_code": error.code,
                "account_verified": False,
            }
