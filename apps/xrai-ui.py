"""Launch the desktop shell: python apps/xrai-ui.py"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from xraienhance.ui import main

if __name__ == "__main__":
    main()
