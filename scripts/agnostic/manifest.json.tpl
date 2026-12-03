{
  "manifest_version": "0.3",
  "name": "schemamarkup",
  "display_name": "Schema Markup",
  "version": "0.0.0",
  "description": "Validate and convert structured data (schema.org, JSON-LD, RDFa, Microdata).",
  "long_description": "The Schema Markup MCP server exposes two tools:\n\n- **validate_structured_data** – validate a local document against schema.org rules and optional SEO targets (Google, Yandex).\n- **convert_structured_data** – convert a local document between JSON-LD, N-Triples, and Turtle formats.\n\nBoth tools read and write files on the local filesystem; they do not embed file bytes in the model's context window. An API token for schemamarkup.app is required.\n\nOn first launch this bundle downloads the Schema Markup CLI for the current platform and caches it for later runs.",
  "author": {
    "name": "Schema Markup",
    "url": "https://schemamarkup.app"
  },
  "repository": {
    "type": "git",
    "url": "https://github.com/curiolane/schemamarkup-mcpb.git"
  },
  "homepage": "https://schemamarkup.app/agent-mcp",
  "documentation": "https://schemamarkup.app/agent-mcp",
  "license": "UNLICENSED",
  "privacy_policies": ["https://www.curiolane.com/legal/privacy-policy"],
  "keywords": ["structured data", "schema.org", "JSON-LD", "SEO", "RDFa", "Microdata"],
  "compatibility": {
    "platforms": ["darwin", "linux", "win32"],
    "runtimes": {
      "node": ">=18"
    }
  },
  "server": {
    "type": "node",
    "entry_point": "index.js",
    "mcp_config": {
      "command": "node",
      "args": ["${__dirname}/index.js"],
      "env": {
        "SCHEMAMARKUP_API_TOKEN": "${user_config.api_token}"
      }
    }
  },
  "user_config": {
    "api_token": {
      "type": "string",
      "title": "API Token",
      "description": "Authentication token for the Schema Markup API (schemamarkup.app). Set via SCHEMAMARKUP_API_TOKEN env var.",
      "sensitive": true,
      "required": false
    }
  },
  "_meta": {
    "app.schemamarkup": {
      "cliVersion": "",
      "artifacts": {}
    }
  }
}
