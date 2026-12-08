#!/usr/bin/env python3
"""Give `#[non_exhaustive]` structs `with_<field>` const builders, one per
public field, so a dependent crate can build one from a base value
(fix_literals.py rewrites the literals). Run in the defining crate:

    gen_builders.py TYPE [TYPE...]
"""
import os
import re
import sys


def find(ty):
    for dp, dn, fn in os.walk('src'):
        for f in fn:
            if f.endswith('.rs'):
                p = os.path.join(dp, f)
                s = open(p, encoding='utf-8').read()
                m = re.search(r'(?m)^pub struct ' + ty + r'(<[^>{]*>)?\s*\{', s)
                if m:
                    return p, s, m
    return None


def main(types):
    for ty in types:
        r = find(ty)
        if not r:
            print(f'{ty}: not found', file=sys.stderr)
            continue
        p, s, m = r
        gen = m.group(1) or ''
        i = s.index('{', m.start())
        d, j = 0, i
        while True:
            if s[j] == '{':
                d += 1
            elif s[j] == '}':
                d -= 1
                if d == 0:
                    break
            j += 1
        body = s[i + 1:j]
        fields = re.findall(r'(?m)^\s*pub\s+(\w+)\s*:\s*([^\n]+?),?\s*$', body)
        existing = set(re.findall(r'fn with_(\w+)\(', s))
        fns = []
        for name, t in fields:
            if name in existing:
                continue
            t = t.rstrip(',')
            fns.append(f'    /// `self` with [`{name}`](Self::{name}) set: how another crate builds\n'
                       f'    /// one of these, the struct being `#[non_exhaustive]`.\n'
                       f'    #[must_use]\n'
                       f'    pub const fn with_{name}(mut self, {name}: {t}) -> Self {{\n'
                       f'        self.{name} = {name};\n        self\n    }}\n')
        if not fns:
            continue
        params = gen
        impl = f'\nimpl{params} {ty}{re.sub(r":[^,>]*", "", params)} {{\n' + '\n'.join(fns) + '}\n'
        s = s[:j + 1] + '\n' + impl + s[j + 1:]
        open(p, 'w', encoding='utf-8').write(s)
        print(f'{ty}: {len(fns)} builders in {p}')


if __name__ == '__main__':
    main(sys.argv[1:])
