"""Write tests/fixtures/v3/operations.txt from the firmware's OpenAPI description.

    python scripts/v3_operations.py <slzb-06-fw>/docs/design/web-api-v3.openapi.yaml

One line per operation, ``METHOD PATH operationId``: tests/test_v3_operations.py checks that the
client has a method for every one of them. Needs PyYAML (not a dependency of pysmlight).
"""

from pathlib import Path
import sys

import yaml

METHODS = ("get", "post", "put", "patch", "delete")
OUT = Path(__file__).parent.parent / "tests" / "fixtures" / "v3" / "operations.txt"


def main(spec_path: str) -> None:
    spec = yaml.safe_load(Path(spec_path).read_text(encoding="utf-8"))
    lines = [
        f"{method.upper()} {path} {op['operationId']}"
        for path, item in spec["paths"].items()
        for method, op in item.items()
        if method in METHODS
    ]
    OUT.write_text("\n".join(sorted(lines)) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(lines)} operations -> {OUT}")


if __name__ == "__main__":
    main(sys.argv[1])
