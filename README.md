# schemamarkup-mcpb

Artifacts for easier integration of [Schema Markup](https://schemamarkup.app/) via Model Context Protocol (MCP). The
MCPB artifacts are based on the [official CLI](https://schemamarkup.app/cli), use `stdio`, and rely on an API Token from
the environment for optional authentication.

Refer to [schemamarkup.app/agent-mcp](https://schemamarkup.app/agent-mcp) for additional documentation and alternative
configuration methods.

## Installation

Download the `*.mcpb` file for your platfrom from the
[latest release](https://github.com/curiolane/schemamarkup-mcpb/releases/latest) page. If you are unsure of your
platform, use `schemamarkup-mcpb-X.Y.Z.mcpb` which will automatically detect and download the correct dependencies from
`https://releases.curiolane.com`.

| Platform | Bundle |
|---|---|
| macOS (Apple Silicon) | `schemamarkup-mcpb-X.Y.Z-darwin-arm64.mcpb` |
| macOS (Intel) | `schemamarkup-mcpb-X.Y.Z-darwin-amd64.mcpb` |
| Linux (x86-64) | `schemamarkup-mcpb-X.Y.Z-linux-amd64.mcpb` |
| Linux (ARM64) | `schemamarkup-mcpb-X.Y.Z-linux-arm64.mcpb` |
| Windows (x86-64) | `schemamarkup-mcpb-X.Y.Z-windows-amd64.mcpb` |
