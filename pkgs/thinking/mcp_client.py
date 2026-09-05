import asyncio
import json
import os
from typing import List, Dict, Any
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from memory.logger import get_logger

logger = get_logger(__name__)

class MCPClientManager:
    """
    Manages connections to dynamic Model Context Protocol (MCP) servers using the official SDK.
    Bridges the async SDK to Aeve's synchronous orchestration loop.
    """
    def __init__(self):
        self.server_configs: List[StdioServerParameters] = []
        self.tool_map: Dict[str, StdioServerParameters] = {}

    def load_config(self, filepath: str = "mcp_config.json"):
        """Loads standard MCP server configurations from a JSON file."""
        if not os.path.exists(filepath):
            # Fallback to the package root directory
            package_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            fallback_path = os.path.join(package_root, filepath)
            if not os.path.exists(fallback_path):
                logger.warning(f"MCP config file {filepath} not found in cwd or package root.")
                return
            filepath = fallback_path

        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                config_data = json.load(f)
            
            servers = config_data.get("mcpServers", {})
            for name, config in servers.items():
                command = config.get("command")
                args = config.get("args", [])
                env = config.get("env", {})
                
                if command:
                    merged_env = os.environ.copy()
                    
                    # If mcp_config specifies env vars, apply them only if not already provided by settings.json
                    for k, v in env.items():
                        if k not in merged_env or not merged_env[k]:
                            merged_env[k] = v
                            
                    # If any required API keys are still placeholders, skip the server gracefully
                    if "your_api_key_here" in str(merged_env.values()):
                        logger.warning(f"Skipping MCP server '{name}' due to placeholder API key in settings.")
                        continue
                    
                    self.connect(command, args, merged_env)
                    logger.info(f"Loaded MCP server config: {name}")
        except Exception as e:
            logger.error(f"Failed to load MCP config: {e}")

    def connect(self, command: str, args: List[str] = None, env: Dict[str, str] = None):
        """
        Registers an MCP server via stdio.
        Example: connect("npx", ["-y", "@modelcontextprotocol/server-postgres", "..."])
        """
        import shutil
        import sys as _sys
        if _sys.platform == "win32":
            resolved = shutil.which(command)
            if resolved:
                command = resolved
        args = args or []
        # De-dupe: load_config can run more than once in a process (cwd + package-
        # root discovery, or a re-init on reconnect), and re-registering the same
        # server just spawns a second identical child that fails/duplicates and
        # doubles the startup cost. Key on command + args.
        sig = (command, tuple(args))
        for existing in self.server_configs:
            if (getattr(existing, "command", None), tuple(getattr(existing, "args", []) or [])) == sig:
                logger.info(f"[MCP] Skipping already-registered server: {command} {' '.join(args)}")
                return
        logger.info(f"[MCP] Registering server: {command} {' '.join(args)}")
        server_params = StdioServerParameters(command=command, args=args, env=env)
        self.server_configs.append(server_params)

    #: Servers whose fetch already failed this process. `get_dynamic_tools` is
    #: called on EVERY tool-list rebuild -- once per ReAct step, and again inside
    #: every subagent -- and it BLOCKS on a thread join. A server that cannot
    #: start (a config pointing at an npm package that does not resolve, say)
    #: therefore paid a full `npx` cold start plus a registry lookup before
    #: failing, over and over: 6 times in an 8-minute run, seconds each, all
    #: invisible except as unexplained latency. Fail it once, remember, move on.
    _dead_servers: set = set()

    @staticmethod
    def _server_key(server_params) -> str:
        return f"{getattr(server_params, 'command', '?')} " \
               f"{' '.join(getattr(server_params, 'args', ()) or ())}"

    @classmethod
    def reset_dead_servers(cls) -> None:
        """Forget the failures, so a fixed config is retried without a restart."""
        cls._dead_servers.clear()

    async def _fetch_tools_from_server(self, server_params: StdioServerParameters) -> tuple[List[Dict[str, Any]], Dict[str, StdioServerParameters]]:
        tools = []
        tool_map_updates = {}
        key = self._server_key(server_params)
        if key in self._dead_servers:
            return tools, tool_map_updates      # already known bad; no dial
        try:
            async with stdio_client(server_params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    response = await session.list_tools()
                    
                    # Convert MCP tool definitions to Claude JSON format
                    for tool in response.tools:
                        tool_map_updates[tool.name] = server_params
                        tools.append({
                            "name": tool.name,
                            "description": tool.description,
                            "input_schema": tool.inputSchema
                        })
        except Exception as e:
            msg = str(e)
            if hasattr(e, 'exceptions'):
                msg = " | ".join(str(se) for se in e.exceptions)
            self._dead_servers.add(key)
            logger.error(
                f"[MCP] Failed to fetch tools from {server_params.command}: {msg}. "
                f"Not retrying this server for the rest of the process — fix "
                f"mcp_config.json and restart, or call "
                f"MCPClient.reset_dead_servers().")
        return tools, tool_map_updates

    async def _get_all_dynamic_tools(self) -> tuple[List[Dict[str, Any]], Dict[str, StdioServerParameters]]:
        all_tools = []
        all_tool_map_updates = {}
        # Run all server connections concurrently to fetch tools quickly
        tasks = [self._fetch_tools_from_server(params) for params in self.server_configs]
        results = await asyncio.gather(*tasks)
        for tool_list, tool_map_updates in results:
            all_tools.extend(tool_list)
            all_tool_map_updates.update(tool_map_updates)
        return all_tools, all_tool_map_updates

    def get_dynamic_tools(self) -> List[Dict[str, Any]]:
        """
        Synchronously fetches tool schemas from all connected MCP servers.
        This bridges the async MCP library so Aeve's synchronous pipeline isn't blocked.
        """
        if not self.server_configs:
            return []
        
        import threading
        
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            tools, updates = asyncio.run(self._get_all_dynamic_tools())
            self.tool_map.update(updates)
            return tools
            
        # If an event loop is already running, run in a new thread
        result = []
        def _thread_target():
            result.append(asyncio.run(self._get_all_dynamic_tools()))
            
        t = threading.Thread(target=_thread_target)
        t.start()
        t.join()
        
        tools, updates = result[0]
        self.tool_map.update(updates)
        return tools

    async def call_tool(self, name: str, args: dict) -> str:
        """Executes a tool on the corresponding MCP server."""
        server_params = self.tool_map.get(name)
        if not server_params:
            return f"Error: Tool '{name}' is not recognized by any MCP server. Was it loaded?"
            
        try:
            async with stdio_client(server_params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool(name, arguments=args)
                    
                    if getattr(result, "isError", False):
                        return f"MCP Tool Error: {result.content}"
                    
                    # Convert content blocks to a single string
                    content_texts = []
                    for block in result.content:
                        if block.type == "text":
                            content_texts.append(block.text)
                        else:
                            content_texts.append(str(block))
                    return "\n".join(content_texts)[:10000] # Safe truncation
        except Exception as e:
            logger.error(f"[MCP] Failed to execute {name}: {e}")
            return f"MCP Execution Error: {str(e)}"
