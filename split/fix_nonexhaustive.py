#!/usr/bin/env python3
"""Add the wildcard arm a match needs once the enum it matches is
`#[non_exhaustive]` in another crate (E0004 "`_` not covered").

Inside the monolith those matches were exhaustive: `#[non_exhaustive]` does not
bind the defining crate. Split, it does. The arm added keeps today's behaviour
— every variant that exists is matched above it — and says so.

Usage (in a crate checkout): fix_nonexhaustive.py [cargo args...]
Runs `cargo check --message-format=json` with the given args and edits files.
"""
import json
import subprocess
import sys

ARM = '_ => panic!("every variant of this enum is matched above"),'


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
        if not msg.get('code') or msg['code']['code'] != 'E0004':
            continue
        if '`_` not covered' not in msg['message'] and '`&_` not covered' not in msg['message'] \
                and '_` not covered' not in msg['message']:
            continue
        sp = [s for s in msg['spans'] if s['is_primary']][0]
        edits.setdefault(sp['file_name'], set()).add(sp['byte_end'])
    n = 0
    for f, ends in edits.items():
        src = open(f, encoding='utf-8').read()
        b = src.encode('utf-8')
        for end in sorted(ends, reverse=True):
            # the `{` opening the match body after the scrutinee, and its `}`
            i = b.index(b'{', end)
            depth = 0
            j = i
            while j < len(b):
                ch = b[j:j + 1]
                if ch == b'{':
                    depth += 1
                elif ch == b'}':
                    depth -= 1
                    if depth == 0:
                        break
                elif ch == b'"':
                    j += 1
                    while b[j:j + 1] != b'"':
                        j += 2 if b[j:j + 1] == b'\\' else 1
                elif b[j:j + 2] == b'//':
                    j = b.index(b'\n', j)
                j += 1
            # indentation of the closing brace's line
            ls = b.rfind(b'\n', 0, j) + 1
            indent = b[ls:j]
            if indent.strip():
                ins = b' ' + ARM.encode() + b' '
            else:
                ins = b'    ' + ARM.encode() + b'\n' + indent
            # ensure the previous arm ends with a comma
            k = ls - 1 if not indent.strip() else j - 1
            while k > i and b[k:k + 1] in b' \t\n':
                k -= 1
            prefix = b''
            if b[k:k + 1] not in (b',', b'}', b'{'):
                prefix = b','
            b = b[:k + 1] + prefix + b[k + 1:j] + ins + b[j:] if not indent.strip() else b[:j] + ins + b[j:]
            n += 1
        open(f, 'w', encoding='utf-8').write(b.decode('utf-8'))
    print(f'{n} wildcard arms added')
    return 0 if n else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
