{
  "manifest_version": "0.3",
  "name": "schemamarkup",
  "display_name": "Schema Markup",
  "version": "0.0.0",
  "description": "Validate and convert structured data (schema.org, JSON-LD, RDFa, Microdata).",
  "icon": "favicon.png",
  "author": {
    "name": "Schema Markup",
    "url": "https://schemamarkup.app"
  },
  "repository": {
    "type": "git",
    "url": "https://github.com/curiolane/schemamarkup-mcpb.git"
  },
  "homepage": "https://schemamarkup.app/",
  "documentation": "https://schemamarkup.app/agent-mcp",
  "license": "UNLICENSED",
  "privacy_policies": ["https://www.curiolane.com/legal/privacy-policy"],
  "keywords": ["structured data", "schema.org", "json-ld", "seo", "rdfa", "microdata"],
  "compatibility": {
    "platforms": ["darwin", "linux", "win32"]
  },
  "server": {
    "type": "binary",
    "entry_point": "schemamarkup",
    "mcp_config": {
      "command": "${__dirname}/schemamarkup",
      "args": ["mcp"],
      "env": {
        "SCHEMAMARKUP_API_TOKEN": "${user_config.api_token}"
      }
    }
  },
  "user_config": {
    "api_token": {
      "type": "string",
      "title": "Access Token",
      "default": "",
      "description": "Optional authentication for paid features (see https://schemamarkup.app/api).",
      "sensitive": true,
      "required": false
    }
  }
}
