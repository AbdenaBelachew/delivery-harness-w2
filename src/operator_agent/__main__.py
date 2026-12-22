"""python -m operator_agent  (needs PYTHONPATH=src): same as scripts/run_operator.py, reading ./.env"""
import sys

from operator_agent.launcher import main

sys.exit(main())
