"""python scripts/run_operator.py [--check] [--env-file PATH] [--host H] [--port P]   (see operator_agent/launcher.py)"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from operator_agent.launcher import main

if __name__ == "__main__":
    sys.exit(main(default_env=ROOT / ".env"))
