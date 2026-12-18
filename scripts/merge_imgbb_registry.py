#!/usr/bin/env python3
"""Merge new image registrations without discarding concurrent uploads."""

import argparse
import json
from pathlib import Path


def merge_registry(base, current, generated):
    if not all(isinstance(value, list) for value in (base, current, generated)):
        raise ValueError("Registo de imagens inválido.")
    def key(entry):
        if not isinstance(entry, dict):
            raise ValueError("Entrada de imagem inválida.")
        return entry.get("delete_url") or entry.get("image_url") or json.dumps(entry, sort_keys=True, ensure_ascii=False)
    original = {key(entry): entry for entry in base}
    incoming = {key(entry): entry for entry in generated}
    merged = [incoming.get(key(entry), entry) if original.get(key(entry)) == entry else entry for entry in current]
    seen = {key(entry) for entry in current}
    merged.extend(entry for entry in generated if key(entry) not in original and key(entry) not in seen)
    return merged


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("base", "current", "generated", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    base, current, generated = (json.loads(path.read_text(encoding="utf-8-sig"))
                                for path in (args.base, args.current, args.generated))
    merged = merge_registry(base, current, generated)
    if merged == current:
        args.output.write_bytes(args.current.read_bytes())
    else:
        args.output.write_text(json.dumps(merged, ensure_ascii=False, indent=4), encoding="utf-8")


if __name__ == "__main__":
    main()
