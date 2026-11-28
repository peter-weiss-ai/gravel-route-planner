"""Allow ``python3 -m route_planner``."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
