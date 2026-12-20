# Changelog

## Unreleased

- IlluGen 2.x support (tested with 2.1.2): `bool3` values in project files, presets from
  `presets_2_0_0`, version and shortcut bindings in the private `config.ini`, dialog detection at any
  position and UI scale. Rebuild the catalog after installing 2.x (204 node types in 2.1.2).
- Engine waits fail fast with a screenshot when a dialog blocks IlluGen or it exits, instead of
  waiting out long timeouts. The catalog builder only bisects batches that really crashed IlluGen.

## 0.1.1 - 2026-10-15

- Clearer tool definitions: each tool says what it does, when to use it, what it changes and what it
  returns, and every argument is documented.
- Tool hints (read-only, destructive, idempotent) and titles for MCP clients.
- `glama.json` for the Glama directory.

## 0.1.0 - 2026-10-15

First public release.

- 25 MCP tools to create, edit, validate and render IlluGen projects.
- Node tables for IlluGen 1.2.1: 157 node types, parameters, enums, typed pins.
- Curves, gradients, splines, subgraphs, parameter modulation, annotations.
- Invisible, isolated rendering through the installed IlluGen.
- `build_catalog` to refresh the node tables after an IlluGen update.
- One-click MCP Bundle (`.mcpb`) for Claude Desktop, attached to the release.
- Demo GIF, showcase renders and `examples/demo_scenes.py`.
