#!/usr/bin/env python3
"""Rewrite struct literals of another crate's `#[non_exhaustive]` structs
(E0639) into builder calls: `T { a: x, ..BASE }` becomes `BASE.with_a(x)`,
and a literal that names every field starts from the type's `ANY`/`DEFAULT`
constant.

Inside the monolith `#[non_exhaustive]` bound nothing; split, a dependent
crate can no longer use a literal or the struct-update syntax. The defining
crate gets `with_<field>` const builders (gen_builders.py), which keep the
struct extensible.

Usage (in a crate checkout): fix_literals.py [cargo args...]
Prints the `Type field` pairs it used, for gen_builders.py.
"""
import json
import re
import subprocess
import sys

BASES = {'AccessConstraints': 'ANY', 'MemAttrs': 'DEFAULT'}


def split_top(body):
    parts, depth, cur, i = [], 0, '', 0
    while i < len(body):
        ch = body[i]
        if ch in '([{':
            depth += 1
        elif ch in ')]}':
            depth -= 1
        elif ch == '"':
            j = i + 1
            while body[j] != '"':
                j += 2 if body[j] == '\\' else 1
            cur += body[i:j + 1]
            i = j + 1
            continue
        if ch == ',' and depth == 0:
            parts.append(cur)
            cur = ''
        else:
            cur += ch
        i += 1
    if cur.strip():
        parts.append(cur)
    return [p.strip() for p in parts if p.strip()]


def rewrite(text):
    """`text` is the literal `Path { … }`; return the builder chain and the
    (type, fields) it used, or None."""
    m = re.match(r'(?s)\s*((?:[\w$]+::)*)(\w+)\s*\{(.*)\}\s*$', text)
    if not m:
        return None
    prefix, ty, body = m.group(1), m.group(2), m.group(3)
    # strip comments
    body = re.sub(r'//[^\n]*', '', body)
    parts = split_top(body)
    base = None
    fields = []
    for p in parts:
        if p.startswith('..'):
            base = p[2:].strip()
            continue
        if ':' in p and not p.startswith('::'):
            k, v = p.split(':', 1)
            fields.append((k.strip(), v.strip()))
        else:
            fields.append((p, p))
    if base is None:
        if ty not in BASES:
            return None
        base = f'{prefix}{ty}::{BASES[ty]}'
    if not re.fullmatch(r'[\w:]+', base) and not re.fullmatch(r'[\w:]+\([^()]*\)', base):
        base = f'({base})'
    out = base + ''.join(f'.with_{k}({v})' for k, v in fields)
    return out, ty, [k for k, _ in fields]


def main(args):
    out = subprocess.run(['cargo', 'check', '--message-format=json', '-q'] + args,
                         capture_output=True, text=True).stdout
    edits = {}
    for ln in out.splitlines():
        try:
            m = json.loads(ln)
        except ValueError:
            continue
        if m.get('reason') != 'compiler-message':
            continue
        msg = m['message']
        if not msg.get('code') or msg['code']['code'] != 'E0639':
            continue
        sp = [s for s in msg['spans'] if s['is_primary']][0]
        edits.setdefault(sp['file_name'], set()).add((sp['byte_start'], sp['byte_end']))
    used = set()
    n = bad = 0
    for f, spans in edits.items():
        b = open(f, 'rb').read()
        for a, e in sorted(spans, reverse=True):
            r = rewrite(b[a:e].decode('utf-8'))
            if r is None:
                print(f'MANUAL {f}:{b[:a].count(chr(10).encode()) + 1}: {b[a:e][:80]!r}', file=sys.stderr)
                bad += 1
                continue
            new, ty, fields = r
            used.update((ty, k) for k in fields)
            b = b[:a] + new.encode('utf-8') + b[e:]
            n += 1
        open(f, 'wb').write(b)
    for ty, k in sorted(used):
        print(ty, k)
    print(f'{n} literals rewritten, {bad} left for hand', file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
