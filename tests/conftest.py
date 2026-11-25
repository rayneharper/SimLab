import sys
from pathlib import Path

# 让 `pytest` 在项目根目录下也能 import core/
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
