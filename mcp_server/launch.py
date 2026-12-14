"""Read the exact demo's private database connection file after launcher checks."""

import os

from mcp_server.security import private_bytes, workspace_path

if __name__ == "__main__":
    os.environ["POSTGRES_PASSWORD"] = (
        private_bytes(workspace_path() / "db-password", 256).decode().strip()
    )
    from mcp_server.server import main

    raise SystemExit(main())
