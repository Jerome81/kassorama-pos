"""Package entrypoint: python3 -m kassorama_pos"""

import sys
from .app import main

if __name__ == "__main__":
    sys.exit(main())

