#!/usr/bin/env python3
"""Dump every cross-crate reference of the monolith as JSON, by pair and kind.

Reuses rsemu's own `scripts/crate-boundaries.py` (loaded as a module) so the
classification (code / test / doc) is exactly the one the boundary check uses.
Usage: edges.py MONOLITH_DIR > edges.json
"""
import collections, importlib.util, json, os, sys

mono = os.path.abspath(sys.argv[1])
spec = importlib.util.spec_from_file_location('cb', os.path.join(mono, 'scripts', 'crate-boundaries.py'))
cb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cb)

files = []
for dp, dn, fn in os.walk(cb.SRC):
    for f in fn:
        if f.endswith('.rs'):
            files.append(os.path.join(dp, f))
test_files, children, scanned = set(), {}, {}
for p in files:
    rel = os.path.relpath(p, cb.SRC)
    refs, ct, ca, wt = cb.scan_file(p, rel, False)
    scanned[p] = refs
    for _, kind, segs in refs:
        if kind == 'reexport' and len(segs) > 1:
            cb.REEXPORTS[tuple(cb.file_module(rel))].setdefault(segs[-1], segs)
    children[p] = ca
    test_files.update(os.path.normpath(c) for c in ct)
    if wt:
        test_files.add(os.path.normpath(p))
stack = list(test_files)
while stack:
    p = stack.pop()
    for c in children.get(p, []):
        c = os.path.normpath(c)
        if c not in test_files:
            test_files.add(c); stack.append(c)
out = collections.defaultdict(collections.Counter)
for p in files:
    rel = os.path.relpath(p, cb.SRC)
    s = cb.crate_of(rel)
    is_test = os.path.normpath(p) in test_files
    for line, kind, segs in scanned[p]:
        if is_test and kind != 'doc':
            kind = 'test'
        d = cb.target_crate(segs)
        if d is None or d == s:
            continue
        if kind == 'reexport':
            kind = 'code' if d != 'umbrella' else 'reexport'
        out[f'{s}|{d}'][kind] += 1
json.dump({'edges': out, 'test_files': sorted(os.path.relpath(t, cb.SRC) for t in test_files)}, sys.stdout, indent=1, sort_keys=True)
