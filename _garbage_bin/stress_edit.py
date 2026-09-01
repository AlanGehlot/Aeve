import sys
import asyncio
import os
import re

sys.path.insert(0, r"d:\Aeve")
from thinking.executor import _execute_aeve_edit

async def main():
    print("=== EDITING WITH AEVE_EDIT ===")
    
    search_block = """        self.save_base(
            using=using,
            force_insert=force_insert,
            force_update=force_update,
            update_fields=update_fields,
        )"""
        
    replace_block = """        print("STRESS TEST INJECTED")
        self.save_base(
            using=using,
            force_insert=force_insert,
            force_update=force_update,
            update_fields=update_fields,
        )"""
    
    edit_args = {
        "file": r"bench_repos\django_stress_test\django\db\models\base.py",
        "batches": [17, 18, 19],
        "search_block": search_block,
        "replace_block": replace_block
    }
    
    edit_result = await _execute_aeve_edit(edit_args)
    print("\n[RESULT OF AEVE_EDIT]:\n")
    print(edit_result)
    
if __name__ == "__main__":
    asyncio.run(main())
