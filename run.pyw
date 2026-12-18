"""Double-click (or run with pythonw) to start Claude Buddy without a console window."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from claudebuddy.app import main  # noqa: E402

sys.exit(main())
