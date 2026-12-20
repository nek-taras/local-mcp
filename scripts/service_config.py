"""Update account IDs while preserving the operator's service configuration."""

import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
settings = json.loads(path.read_text()) if path.exists() else {}
settings.update(operator=int(sys.argv[2]), agents=list(map(int, sys.argv[3:])))
settings.setdefault("LOCAL_MCP_TOOLS_DIR", "")
print(json.dumps(settings, indent=2))
