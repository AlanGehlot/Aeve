import sys
import asyncio
import os
import re

sys.path.insert(0, r"d:\Aeve")
from thinking.executor import _execute_aeve_read, _execute_aeve_edit

async def main():
    print("=== READING WITH AEVE_READ ===")
    read_args = {
        "file": r"bench_repos\django_stress_test\django\db\models\base.py",
        "lang": "python",
        "marker": "Model.save"
    }
    read_result = await _execute_aeve_read(read_args)
    
    print("\n[RESULT OF AEVE_READ]:\n")
    print(read_result)
    
    # Write the result to a log file for review
    with open("read_log.txt", "w", encoding="utf-8") as f:
        f.write(read_result)

if __name__ == "__main__":
    asyncio.run(main())
