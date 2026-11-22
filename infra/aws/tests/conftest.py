import sys
from pathlib import Path

AWS_DIR = Path(__file__).resolve().parents[1]
ROOT = AWS_DIR.parents[1]
for p in (str(AWS_DIR), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)
