"""One-off script to fix the misplaced guard code in knowledge_base.py docstring."""
import pathlib

p = pathlib.Path("model_harness/domains/knowledge_base.py")
text = p.read_text()

old_block = (
    '        """Ingest all supported files in a directory recursively.\n'
    '        # Guard: overlap must be < chunk_size to avoid infinite loops\n'
    '        if self.chunk_overlap >= self.chunk_size:\n'
    '            self.chunk_overlap = max(0, self.chunk_size - 1)\n'
    '            pattern: Glob pattern (default ``**/*``).\n'
    '            progress_callback: Optional callback(filepath, file_count).\n'
    '\n'
    '        Returns:\n'
    '            List of all chunks from all files.\n'
    '        """'
)

new_block = (
    '        """Ingest all supported files in a directory recursively.\n'
    '\n'
    '        Args:\n'
    '            directory: Root directory to scan.\n'
    '            pattern: Glob pattern (default ``**/*``).\n'
    '            progress_callback: Optional callback(filepath, file_count).\n'
    '\n'
    '        Returns:\n'
    '            List of all chunks from all files.\n'
    '        """'
)

# Try LF first, then CRLF
for nl in ("\n", "\r\n"):
    old = old_block.replace("\n", nl)
    new = new_block.replace("\n", nl)
    if old in text:
        text = text.replace(old, new, 1)
        p.write_text(text)
        print(f"FIXED with {repr(nl)} line endings")
        break
else:
    print("PATTERN NOT FOUND")
    # Show the actual area
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if "Ingest all supported" in line:
            for j in range(i, min(i + 12, len(lines))):
                print(f"{j+1:4d}| {lines[j]}")
            break
