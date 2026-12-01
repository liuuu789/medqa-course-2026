"""列出 pipeline.py 中 self._xxx 调用但没有定义的方法（用于恢复误删代码）。"""
import ast
import re
from pathlib import Path

src = Path("rag/pipeline.py").read_text(encoding="utf-8")
tree = ast.parse(src)
defined = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
called = set(re.findall(r"self\.(_[a-zA-Z_]\w*)\(", src))
print("missing:", sorted(called - defined))
