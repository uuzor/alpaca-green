---
name: alpaca-mcp
description: Alpaca MCP server integration — tools documentation for the alpacahq/alpaca-mcp-server project. Use when wiring an MCP client, or as a reference for Alpaca options/stock tools, account config, and toolsets. Portions of the README here were copied from the official repo (github.com/alpacahq/alpaca-mcp-server, Apache-2.0/MIT — see README in repo).
---

# Alpaca MCP Server

Source: https://github.com/alpacahq/alpaca-mcp-server (official Alpaca repo).

Because the repo is a uvx-packaged MCP server (no SKILL.md upstream), this skill carries the trimmed README. Its full docs, server.json, and source live under this directory (see `references/`).

## What you get

A `uvx`-launchable MCP server exposing Alpaca Trading/Market Data API tools over stdio/HTTP. Toolsets include (see README.md for the definitive list): `account`, `market-data`, `trading`, `options`, `journal`, `reconciliation`, `streams`, `recos`. Options on Alpaca require Level 2 data add-on.

## Install

```json
{"mcpServers": {"alpaca": {
  "command": "uvx",
  "args": ["alpaca-mcp-server"],
  "env": {"ALPACA_API_KEY": "…", "ALPACA_SECRET_KEY": "…", "ALPACA_PAPER_TRADE": "true"}
}}}
```

Env vars: `ALPACA_PAPER_TRADE` (default `true`), `ALPACA_TOOLSETS` (comma-separated; default all).

## In this repo

This workspace's bot (`bot/…`) hard-integrates with the Alpaca python SDK; treat this skill as a
spec/reference for Alpaca tooling rather than something the bot itself launches. See
`references/README.md` for the full upstream README, and `references/AGENTS.md` for the upstream
maintainer guide. Full repo snapshot lives in `.agents/skills/alpaca-mcp-server/reference-repo/`
(gitignored? check `.gitignore`).

## Options checklists (repo-relevant for alpaca-green)

- LONG signal → ATM/ITM calls lean; SHORT disabled by default → no puts until ENABLE_SHORTS=true.
- Paper accounts need an options data entitlements upgrade on Alpaca before options bars/chain
  requests succeed — check account onboarding skill `account-onboarding/SKILL.md`.
- Use `account`, `trading` toolsets for live; `market-data` for the underlying bars. In this repo the
  bot calls SDK methods directly (bot/alpaca_clients.py) instead of MCP tools.
