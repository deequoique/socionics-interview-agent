# Backend Development Guidelines

> Best practices for backend development in this project.

---

## Overview

This directory contains guidelines for backend development. Fill in each file with your project's specific conventions.

---

## Guidelines Index

| Guide | Description | Status |
|-------|-------------|--------|
| [Directory Structure](./directory-structure.md) | Module organization and file layout | Active |
| [Database Guidelines](./database-guidelines.md) | ORM patterns, queries, migrations | To fill |
| [Error Handling](./error-handling.md) | Error types, handling strategies | To fill |
| [Quality Guidelines](./quality-guidelines.md) | Code standards, forbidden patterns | To fill |
| [Logging Guidelines](./logging-guidelines.md) | Structured logging, log levels | To fill |
| [Assessment Policy Runtime](./assessment-policy-runtime.md) | Tool-loop policy, batch state, checkpoint and validation contract | Active |
| [Conversation-First Interview](./conversation-first-interview.md) | Draft, semantic routing, present-and-continue acceptance, provider-composed expression, and private resume boundaries | Active |
| [Element-Evidence Pipeline](./element-evidence-pipeline.md) | Element-observation ledger, sufficiency gate, probe bank, and deferred judge/convergence/planner | Active |
| [Web Service](./web-service.md) | FastAPI app factory, SQLite migrations, error contract, content-free request log, shared adapter factory | Active |
| [Context Document](./context-document.md) | Per-run document view: model, questionnaire/interview builders, deterministic render, masking | Active |
| [Theory Knowledge MCP](./theory-knowledge-mcp.md) | Allowlisted theory corpus, BM25 retrieval, four read-only tools, mcp 2.x stdio server | Active |
| [Review Panel](./review-panel.md) | Three-vendor report panel: slots, client repair, moderator rounds, verdict, fallback, panel.json, card v2 | Active |
| [Locale](./locale.md) | Per-request EN/中文: header → ContextVar → threads → reports.language → MCP env; where zh/en text lives; per-language limits | Active |

---

## How to Fill These Guidelines

For each guideline file:

1. Document your project's **actual conventions** (not ideals)
2. Include **code examples** from your codebase
3. List **forbidden patterns** and why
4. Add **common mistakes** your team has made

The goal is to help AI assistants and new team members understand how YOUR project works.

---

**Language**: All documentation should be written in **English**.
