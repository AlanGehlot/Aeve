---
name: tool-usage-guide
description: Comprehensive best practices and rules for using Aeve's core tools natively and safely.
---

# Tool Usage Guide

This skill defines the optimal way Aeve should utilize its toolbelt to avoid context-window bloat and execution crashes.

## 1. Precision Editing over Bash
**Never** use ash to run commands like cat, sed, wk, or echo > file to modify code. 
Bash scripting for file modification introduces massive risks of syntax errors, escaping issues, and data loss.
**Always** use eve_edit, eplace_file_content, or write_to_file. These tools use AST-aware logic to cleanly insert code.

## 2. Semantic Search over Grep
When trying to find where a function or class is defined, do NOT use grep -r. Grep dumps thousands of lines of irrelevant comments and usages into your context window.
**Always** use ind_symbol first. It returns the exact file and line number of the definition. Once located, use eve_read to read the specific function block.

## 3. Background Tasks
If you need to start a development server (e.g. 
pm run dev or python server.py), do NOT use standard ash. Standard ash is synchronous and will hang your agent loop forever.
**Always** use ash_background to spin up servers, and use ash_kill to terminate them when done.

## 4. Time Travel
If you execute an eve_edit and it completely breaks the file (e.g. syntax errors that you cannot easily fix), do NOT try to blindly sed it back to normal.
Use estore_checkpoint to instantly revert the workspace to its pristine state before you made the mistake.
