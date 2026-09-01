import pathlib
content = pathlib.Path('thinking/mcp_client.py').read_text(encoding='utf-8')
old_err = '''        except Exception as e:
            logger.error(f"[MCP] Failed to fetch tools from {server_params.command}: {e}")'''
new_err = '''        except Exception as e:
            msg = str(e)
            if hasattr(e, 'exceptions'):
                msg = " | ".join(str(se) for se in e.exceptions)
            logger.error(f"[MCP] Failed to fetch tools from {server_params.command}: {msg}")'''
content = content.replace(old_err, new_err)
pathlib.Path('thinking/mcp_client.py').write_text(content, encoding='utf-8')
