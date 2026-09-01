import sys
sys.path.insert(0, r'd:\Aeve')
from thinking.executor import _execute_aeve_flow
import asyncio

intent = {
    'description': "Implement rebase(input_base, digits, output_base). Convert digits in base input_base to output_base. Raise ValueError('input base must be >= 2') if input_base < 2. Raise ValueError('output base must be >= 2') if output_base < 2. Raise ValueError('all digits must satisfy 0 <= d < input base') if any digit < 0 or >= input_base. If value is 0 return [0]."
}
file_path = r'D:\Aeve\bench_repos\benchmark\tmp.benchmarks\exercism\python\exercises\practice\all-your-base\all_your_base.py'
res = asyncio.run(_execute_aeve_flow({'file': file_path, 'intent': intent}))
print(res)
