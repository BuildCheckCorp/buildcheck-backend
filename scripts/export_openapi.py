"""Print the OpenAPI schema of the API as JSON (no database needed).

    python -m scripts.export_openapi > ../buildcheck-infra/docs/openapi.json
"""

import json
import sys

from app.main import app


def main() -> None:
    json.dump(app.openapi(), sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
