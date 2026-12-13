"""Locate _extract_written_python_files and dump its real source (JUNE-153)."""
import ast
import pathlib

SKIP = {'.git', 'node_modules', '.venv', 'venv', '__pycache__', '.mypy_cache'}
TARGET = '_extract_written_python_files'


def iter_py(root='.'):
    for path in pathlib.Path(root).rglob('*.py'):
        if SKIP.intersection(path.parts):
            continue
        try:
            yield path, path.read_text(encoding='utf-8')
        except (OSError, UnicodeDecodeError):
            continue


def main():
    for path, text in iter_py():
        if 'def ' + TARGET not in text:
            continue
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name != TARGET:
                continue
            print('=' * 30, path, 'lines', node.lineno, '-', node.end_lineno)
            print(ast.get_source_segment(text, node))
    print('=' * 30, 'CALLERS')
    for path, text in iter_py():
        for num, line in enumerate(text.splitlines(), 1):
            if TARGET + '(' in line and 'def ' + TARGET not in line:
                print(f'{path}:{num}: {line.strip()}')
    print('=' * 30, 'TEST FILES')
    for path, text in iter_py():
        if TARGET in text and ('test' in path.name or 'tests' in path.parts):
            print(path)


if __name__ == '__main__':
    main()
