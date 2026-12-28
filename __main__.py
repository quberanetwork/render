"""Runs the tool straight from this folder: python3 render check SCENE"""

import sys

from qubera_render import cli

cli.PROGRAM = "python3 render"
sys.exit(cli.main())
