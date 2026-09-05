import os
import sys

# put the Aeve_Flow root on the path so the flat modules import in tests
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
