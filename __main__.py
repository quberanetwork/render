"""Runs the tool from the folder above this one: python3 render check SCENE"""

import os
import runpy

runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "render"))
