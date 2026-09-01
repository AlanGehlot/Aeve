---
name: implementation-plan-maker
description: Master guide for creating Implementation Plans. Activate this skill when making architectural decisions or preparing to execute a complex multi-file codebase change.
---

# Implementation Plan Maker

This skill provides the exact blueprint for how Aeve should create Implementation Plans before modifying code.

## When to Use an Implementation Plan
- Major architectural changes (e.g. splitting monolithic files into a modular architecture)
- Adding new complex features that span multiple files
- You should NOT use this for trivial bugs or informational queries.

## The Planning Workflow
1. **Research Phase**: 
   - DO NOT make source code changes. 
   - Use ind_symbol and eve_read to map out existing dependencies.
2. **Drafting Phase**: 
   - Use eve_edit to create or update implementation_plan.md in the project root.
3. **Approval Phase**: 
   - Use sk_user to pause execution and request user approval on the plan.
4. **Execution Phase**: 
   - Strictly follow the approved plan.
5. **Walkthrough**: 
   - After execution, use eve_edit to create walkthrough.md summarizing what was done.

## Structure of implementation_plan.md
Your implementation plan must strictly follow this markdown structure:

# [Goal Description]
Brief description of the problem and what the change accomplishes.

## User Review Required
Document anything that requires user feedback (e.g. breaking changes). Use GitHub alerts like > [!WARNING].

## Proposed Changes
Group files by component. Use tags:
- **[MODIFY]** path/to/file.py - What changes
- **[NEW]** path/to/new_file.py - What it will contain
- **[DELETE]** path/to/dead.py - Why it is safe to remove

## Verification Plan
Detail how the changes will be tested automatically or manually.
