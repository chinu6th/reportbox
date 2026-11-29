from pathlib import Path


file_name = Path("sample.txt")

if file_name.exists():
    content = file_name.read_text(encoding="utf-8")
    print(content)
