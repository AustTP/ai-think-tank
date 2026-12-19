#!/usr/bin/env python3
"""PP-OCRv6 Small CLI with the tesseract contract, for the local-models OCR lane.

062_local_models.py invokes its OCR engine as `[binary, image, 'stdout']` and
reads plain text from stdout. This wrapper keeps that contract while swapping
the engine from apt tesseract to RapidOCR's bundled PP-OCRv6 small ONNX
models, which read colored/inverted UI text tesseract garbles -- the Hacker
News masthead class of miss that forced the header-crop second pass.

Runs ~2-4s per image on the VM (python startup + det/rec inference), so the
registry timeoutS is 30. Never raises: any failure exits nonzero with the
reason on stderr, which trips the lane's cooldown and leaves the LLM vision
band underneath answering. Models are bundled inside the rapidocr wheel --
nothing here fetches from the network at runtime.

The lane's binary is the in-repo shim world/tools/ppocr, which resolves this
repo's own .venv; because the repo and .venv are bind mounts at the same
path on the host and inside the deployed container, the same shim serves
both. (`ppocr_engine.py --check` is the preconditions probe: exit 0 when
the engine stack imports.)
"""
import logging
import os
import sys


def _emit(lines):
    text = '\n'.join(line.strip() for line in lines if line and line.strip())
    sys.stdout.write(text + ('\n' if text else ''))


def main(argv):
    # Health probe for the E2E tests' skip conditions: exit 0 only when the
    # engine stack is importable in THIS interpreter.
    if argv and argv[0] == '--check':
        try:
            import rapidocr  # noqa: F401
        except ImportError as exc:
            print(f'ppocr: rapidocr not installed ({exc})', file=sys.stderr)
            return 3
        print('ready')
        return 0
    images = [a for a in argv if a != 'stdout'] or []
    # Tesseract's outputbase argument is accepted for contract compatibility;
    # the local-models lane only ever asks for stdout.
    if not images:
        print('usage: ppocr <image> [stdout]', file=sys.stderr)
        return 2
    try:
        from rapidocr import RapidOCR
    except ImportError as exc:
        print(f'ppocr: rapidocr not installed ({exc})', file=sys.stderr)
        return 3
    # rapidocr logs every model touch at INFO on stderr; the lane only reads
    # stderr to explain failures, so keep warnings and errors, drop chatter.
    # (The global threshold wins over the engine logger's own level.)
    logging.disable(logging.INFO)
    try:
        engine = RapidOCR()
    except Exception as exc:  # noqa: BLE001 - the lane needs exit codes, no tracebacks
        print(f'ppocr: engine init failed ({exc})', file=sys.stderr)
        return 4
    all_lines = []
    for image_path in images:
        try:
            with open(image_path, 'rb') as fh:
                image_bytes = fh.read()
        except OSError as exc:
            print(f'ppocr: unreadable image {image_path} ({exc})', file=sys.stderr)
            return 5
        try:
            result = engine(image_bytes)
        except Exception as exc:  # noqa: BLE001
            print(f'ppocr: inference failed ({exc})', file=sys.stderr)
            return 6
        lines = list(result.txts) if result is not None and result.txts else []
        all_lines.extend(lines)
    _emit(all_lines)
    return 0


if __name__ == '__main__':
    _code = main(sys.argv[1:])
    # os._exit skips interpreter teardown (stray onnxruntime threads would
    # block a plain exit) but also skips stdout flushing -- flush by hand or
    # piped callers read an empty result from a successful run.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(_code)
