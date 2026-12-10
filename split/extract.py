#!/usr/bin/env python3
"""Extract one rsemu crate from the monolith into its own repository
(docs/split/design.md §5, Phase B).

    extract.py CRATE [CRATE...]   # e.g. core dev-stm32
    extract.py --plan CRATE       # print the feature/dependency plan only

For each crate: a fresh `git clone --no-local` of the monolith, `git
filter-repo` down to the crate's files (plus their pre-rename paths, so
history follows a file across Phase A's moves), each renamed to where it sits
in the new crate; then one commit that makes it a standalone crate: the root
shim of §1.1, `Cargo.toml` with the same feature names (§3), and the
repository files (README, LICENSE, CI, release-plz). The result is in
`$SPLIT/rsemu-<crate>`, which must not exist yet.

Python 3 standard library and git-filter-repo only.
"""

import collections
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import model as M  # noqa: E402

SPLIT = os.environ.get('RSEMU_SPLIT', os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
MONO = M.MONO
TEMPLATES = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'templates')

# ---------------------------------------------------------------------------
# Feature plan
# ---------------------------------------------------------------------------


def declared(c):
    d = {f for f, o in M.OWNER.items() if o == c}
    d |= M.referenced(c)
    d |= M.module_gate_features(c)
    d |= {'std'}
    d -= {'default'}
    d = {f for f in d if f in M.FEATURES}
    return d


_decl_cache = {}


def decl(c):
    if c not in _decl_cache:
        _decl_cache[c] = declared(c)
    return _decl_cache[c]


def plan(c):
    """The crate's features, dependencies and dev-dependencies."""
    D = decl(c)
    allowed = set(M.DEPS[c])
    code, test = M.code_deps(c)
    normal = set(code) & allowed
    problems = []
    for d in code - allowed:
        problems.append(f'code reference to {d}, not an allowed dependency')
    for f in D:
        o = M.OWNER[f]
        if o and o not in (c, 'umbrella') and o in allowed:
            normal.add(o)
    for f in D:
        if M.OWNER[f] != c:
            continue
        for g in M.FEATURES[f]:
            if g.startswith('dep:') or '/' in g or g in D:
                continue
            o = M.OWNER[g]
            if o in allowed:
                normal.add(o)
            elif o not in (None, 'umbrella', c):
                problems.append(f'{f} needs {g} of {o}, not an allowed dependency')
    mandatory = M.MANDATORY[c] & (normal | M.MANDATORY[c])
    normal |= mandatory
    optional = normal - mandatory
    dev = ((set(test) | set(M.EXTRA_DEV.get(c, []))) - normal) & (set(M.SPEC) - {c})
    ext = M.external_deps(c)

    def enable(d):
        return [M.pkg(d)] if d in optional else []

    defs = collections.OrderedDict()
    for f in sorted(D):
        items = []
        o = M.OWNER[f]
        if f == 'std':
            for d in sorted(normal):
                items.append(f'{M.pkg(d)}{"?" if d in optional else ""}/std')
            defs[f] = items
            continue
        if o in (c, None, 'umbrella') or o not in allowed:
            if o in (c, None, 'umbrella'):
                for g in M.FEATURES[f]:
                    if g.startswith('dep:'):
                        if g[4:] in ext:
                            items.append(g)
                    elif '/' in g:
                        if g.split('/')[0] in ext:
                            items.append(g)
                    elif g in D:
                        items.append(g)
                    else:
                        og = M.OWNER[g]
                        if og in normal:
                            items += enable(og) + [f'{M.pkg(og)}/{g}']
        else:
            items += enable(o) + [f'{M.pkg(o)}/{f}']
        for h in sorted(M.closure(f)):
            if h in D and h != f and h not in items:
                items.append(h)
        # Foreign features the monolith's closure reaches and this crate does
        # not declare: the crate that owns them must turn them on here too
        # (`jit` reaching `ir` must enable this crate's own rsemu-ir).
        for h in sorted(M.closure(f)):
            oh = M.OWNER.get(h)
            if h in D or oh in (c, None, 'umbrella') or oh not in normal:
                continue
            for x in enable(oh) + [f'{M.pkg(oh)}/{h}']:
                if x not in items:
                    items.append(x)
        # Propagate the name to every dependency that declares it too.
        for d in sorted(normal):
            if d == o:
                continue
            if f in decl(d):
                strong = (o == c and f in M.module_gate_features(d))
                if strong:
                    items += [x for x in enable(d) if x not in items] + [f'{M.pkg(d)}/{f}']
                else:
                    items.append(f'{M.pkg(d)}{"?" if d in optional else ""}/{f}')
        # dedupe keep order
        seen, out = set(), []
        for x in items:
            if x not in seen:
                seen.add(x)
                out.append(x)
        defs[f] = out
    for d in sorted(optional):
        defs[M.pkg(d)] = [f'dep:{M.pkg(d)}']
    # External deps no feature turns on are test-only.
    ext_feat = set()
    for f, items in defs.items():
        for x in items:
            if x.startswith('dep:'):
                ext_feat.add(x[4:])
    ext_dev = {e for e in ext if e not in ext_feat}
    ext_norm = ext & ext_feat
    gate = M.crate_gate(c)
    default = ['std']
    if gate:
        fs = M.FEAT_RE.findall(gate)
        if gate.startswith('feature =') or gate.startswith('all('):
            default += [x for x in fs]
    return dict(declared=D, defs=defs, normal=normal, mandatory=mandatory, optional=optional, dev=dev,
                ext=ext_norm, ext_dev=ext_dev, default=default, problems=problems, gate=gate)


# ---------------------------------------------------------------------------
# Files: what goes in, where, and the history behind it
# ---------------------------------------------------------------------------

INCLUDE_RE = re.compile(r'include_(str|bytes)!\(\s*"([^"]+)"\s*\)')

EXTRA = {
    # §1.3: docs, scripts and other non-source files, by crate.
    'core': ['docs/design.md', 'docs/execution.md', 'docs/system/'],
    'float': [],
    'ir': [], 'jit': [],
    'bus': ['docs/buses/'],
    'host': [],
    'cpu-mos6502': ['docs/cpu/6502.md'], 'cpu-w65c816': ['docs/cpu/65816.md'], 'cpu-z80': ['docs/cpu/z80-sm83.md'],
    'cpu-sm83': ['docs/cpu/z80-sm83.md'], 'cpu-spc700': ['docs/cpu/spc700.md'], 'cpu-mips': ['docs/cpu/mips.md'],
    'cpu-sh4a': ['docs/cpu/other.md'], 'cpu-xtensa': ['docs/cpu/other.md'], 'cpu-m68k': ['docs/cpu/m68k.md'],
    'cpu-riscv': ['docs/cpu/riscv.md', 'scripts/riscv-arch-test/'], 'cpu-x86': ['docs/cpu/x86.md'],
    'cpu-arm': ['docs/cpu/arm.md', 'scripts/gen-tztests.sh'],
    'dev-stm32': ['docs/devices/stm32-', 'docs/platforms/stm32', 'scripts/gen-stm32'],
    'dev-rp2': ['docs/platforms/rp2350', 'scripts/rp2350-state-hash.sh'],
    'dev-esp32': ['docs/platforms/esp32', 'scripts/gen-esp32-romsyms.py', 'scripts/build-esp-idf-images.sh'],
    'dev-k210': ['docs/platforms/k210'], 'dev-samd51': ['docs/platforms/samd51', 'scripts/bitbox02-image.py'],
    'dev-nrf52': ['docs/platforms/nrf52'], 'dev-bcm2835': ['docs/platforms/raspi0', 'scripts/gen-raspi0-tests.sh'],
    'dev-rcar': ['docs/platforms/alphard-navi', 'docs/devices/sgx-'],
    'dev-pc': ['docs/platforms/ibm-pc', 'docs/platforms/pc-at', 'docs/platforms/pc64', 'docs/platforms/q35',
               'docs/devices/pc-video.md'],
    'dev-amiga': ['docs/platforms/amiga'], 'dev-mac': ['docs/platforms/mac-'],
    'dev-nes': ['docs/platforms/nes'], 'dev-snes': ['docs/platforms/snes', 'docs/devices/snes-'],
    'dev-gb': ['docs/platforms/game-boy'], 'dev-sms': ['docs/platforms/master-system'],
    'dev-apple': ['docs/platforms/apple1'], 'dev-secure': ['docs/platforms/st31', 'scripts/st31-nescheck.py'],
    'dev-platform': ['docs/platforms/riscv-virt', 'docs/platforms/arm64-virt'],
    'ffi': ['include/rsemu.h'],
}


def renames():
    """new path -> [older paths], from the monolith's history."""
    out = subprocess.run(['git', '-C', MONO, 'log', '--format=', '--name-status', '-M30%', '--diff-filter=R', 'HEAD'],
                         capture_output=True, text=True, check=True).stdout
    back = collections.defaultdict(set)
    for ln in out.split('\n'):
        p = ln.split('\t')
        if len(p) == 3 and p[0].startswith('R'):
            back[p[2]].add(p[1])
    return back


RENAMES = None


def history_of(path):
    global RENAMES
    if RENAMES is None:
        RENAMES = renames()
    seen, stack = set(), [path]
    while stack:
        p = stack.pop()
        for o in RENAMES.get(p, ()):
            if o not in seen and o != path:
                seen.add(o)
                stack.append(o)
    return sorted(seen)


UNPLACED = []


def layout(c):
    """old path -> new path for everything the crate's repository carries."""
    out = collections.OrderedDict()
    for f in M.files_of(c):
        try:
            out[f] = M.new_path(c, f)
        except ValueError:
            # The crate map gives the file to `c`, but no unit of the crate
            # table holds it: a new module model.py must learn about.
            UNPLACED.append((c, f))
    # include_str!/include_bytes! targets, transitively for .rs targets.
    stack = [f for f in out if f.endswith('.rs')]
    while stack:
        f = stack.pop()
        src = open(os.path.join(MONO, f), encoding='utf-8', errors='replace').read()
        for m in INCLUDE_RE.finditer(src):
            t = os.path.normpath(os.path.join(os.path.dirname(f), m.group(2)))
            if t in out:
                continue
            if not os.path.exists(os.path.join(MONO, t)):
                continue
            if t.startswith('src/'):
                out[t] = 'tests/fixtures/' + t
            else:
                out[t] = t
            if t.endswith('.rs'):
                stack.append(t)
    for pref in EXTRA.get(c, []) + ['.gitattributes']:
        for f in M.FILES:
            if f.startswith(pref) and f not in out:
                out[f] = f
    # Machine descriptions that include chip templates of the same family.
    changed = True
    while changed:
        changed = False
        for f in list(out):
            if f.endswith('.machine'):
                txt = open(os.path.join(MONO, f), encoding='utf-8', errors='replace').read()
                for m in re.finditer(r'^\s*include\s+"([^"]+)"', txt, re.M):
                    for cand in ('machines/' + m.group(1), os.path.join(os.path.dirname(f), m.group(1))):
                        cand = os.path.normpath(cand)
                        if cand in M.FILES and cand not in out:
                            out[cand] = cand
                            changed = True
    return out


FILESET = set(M.FILES)


def filter_repo(c, lay, dest):
    tmp = dest + '.tmp'
    if os.path.exists(tmp):
        shutil.rmtree(tmp)
    subprocess.run(['git', 'clone', '-q', '--no-local', MONO, tmp], check=True)
    lines = []
    for old, new in lay.items():
        lines.append(old)
        lines.append(f'{old}==>{new}')
        for h in history_of(old):
            if h not in lay and h not in FILESET:
                lines.append(h)
                lines.append(f'{h}==>{new}')
    pf = os.path.join(tmp, '..', f'.paths-{c}.txt')
    open(pf, 'w').write('\n'.join(lines) + '\n')
    subprocess.run(['git', 'filter-repo', '--quiet', '--force', '--paths-from-file', os.path.abspath(pf)],
                   cwd=tmp, check=True)
    os.remove(pf)
    # filter-repo occasionally loses a file (seen with src/dev/sms/sdsc.rs);
    # whatever HEAD does not carry exactly is copied from the monolith, so the
    # tree is always the monolith's content even when a file's history is not.
    for old, new in lay.items():
        want = open(os.path.join(MONO, old), 'rb').read()
        p = os.path.join(tmp, new)
        if not os.path.exists(p) or open(p, 'rb').read() != want:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, 'wb').write(want)
            print(f'  {c}: {new} copied from the monolith (history not carried)')
    os.rename(tmp, dest)


# ---------------------------------------------------------------------------
# Source rewriting
# ---------------------------------------------------------------------------

def sanitize(src):
    """`src` with comments and string literals blanked (offsets kept)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location('cb', os.path.join(MONO, 'scripts', 'crate-boundaries.py'))
    global _cb
    if _cb is None:
        _cb = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_cb)
    return _cb.sanitize(src)


_cb = None


def inline_modules(code):
    out = []
    for m in re.finditer(r'(?<![A-Za-z0-9_])mod\s+([A-Za-z_][A-Za-z0-9_]*)\s*\{', code):
        lb = code.index('{', m.start())
        d = 0
        for j in range(lb, len(code)):
            if code[j] == '{':
                d += 1
            elif code[j] == '}':
                d -= 1
                if d == 0:
                    out.append((lb, j, m.group(1)))
                    break
    return out


def rewrite_super(c, old, src):
    """`super::` chains that climb out of the unit become `crate::<old path>::`,
    which the root shim resolves; `pub(super)`/`pub(in …)` that would name a
    module the crate no longer has become `pub(crate)`."""
    code, _ = sanitize(src)
    base = M.old_module(old)
    unit = M.unit_module(c, old)
    inl = inline_modules(code)
    edits = []
    for m in re.finditer(r'(?<![A-Za-z0-9_:$.])((?:super\s*::\s*)+)', code):
        k = m.group(1).count('super')
        here = list(base)
        for a, b, name in inl:
            if a <= m.start() < b:
                here.append(name)
        depth = len(here) - len(unit)
        if k <= depth:
            continue
        # Is it inside a visibility `pub(in super::…)`? Handled below.
        pre = code[max(0, m.start() - 12):m.start()]
        if re.search(r'pub\s*\(\s*in\s*$', pre):
            continue
        target = here[:len(here) - k]
        rep = 'crate::' + ''.join(t + '::' for t in target)
        edits.append((m.start(), m.end(), rep))
    for m in re.finditer(r'pub\s*\(\s*super\s*\)', code):
        here = list(base)
        for a, b, name in inl:
            if a <= m.start() < b:
                here.append(name)
        if len(here) - len(unit) < 1:
            edits.append((m.start(), m.end(), 'pub(crate)'))
    for m in re.finditer(r'pub\s*\(\s*in\s+[^)]*\)', code):
        edits.append((m.start(), m.end(), 'pub(crate)'))
    for a, b, r in sorted(edits, reverse=True):
        src = src[:a] + r + src[b:]
    return src


CORE_HOST = {'chardev', 'clock', 'signal', 'display', 'audio', 'input'}


def unit_crate(ns, name):
    """The crate and its path prefix for monolith module `ns::name`."""
    for c, s in M.SPEC.items():
        if s['root'] == f'{ns}/{name}':
            return M.ident(c), ''
        if f'{ns}/{name}' in s['units']:
            return M.ident(c), name + '::'
    return None, None


def doc_path(m):
    """`rsemu::a::b…` (the monolith's public paths, in doctests and docs)
    to the crate that holds the item now."""
    segs = m.group(1).split('::')
    a = segs[0]
    rest = segs[1:]
    if a == 'core':
        return 'rsemu_core::' + '::'.join(rest) if rest else 'rsemu_core'
    if a in ('Error', 'Result', 'machine'):
        return 'rsemu_core::' + '::'.join(segs)
    if a == 'host' and rest:
        if rest[0] == 'display' and len(rest) > 1 and rest[1] == 'png':
            return 'rsemu_host::' + '::'.join(rest)
        if rest[0] in CORE_HOST:
            return 'rsemu_core::host::' + '::'.join(rest)
        return 'rsemu_host::' + '::'.join(rest)
    if a == 'dev' and rest:
        if rest[0] == 'medium':
            return 'rsemu_core::dev::' + '::'.join(rest)
        k, pre = unit_crate('dev', rest[0])
        if k:
            return '::'.join([k] + ([pre[:-2]] if pre else []) + rest[1:])
    if a in ('cpu', 'bus') and rest:
        if a == 'bus':
            return 'rsemu_bus::' + '::'.join(rest)
        k, pre = unit_crate('cpu', rest[0])
        if k:
            return k + ('::' + '::'.join(rest[1:]) if rest[1:] else '')
    if a in ('jit', 'ir', 'float', 'usermode', 'accel', 'ffi'):
        return 'rsemu_' + a + ('::' + '::'.join(rest) if rest else '')
    if a == 'fw':
        return 'rsemu_fw_pcbios' + ('::' + '::'.join(rest) if rest else '')
    return m.group(0)


def rewrite_paths(src):
    src = re.sub(r'\bcrate::bus::family::', 'crate::bus::', src)
    src = re.sub(r'\bcrate::host::display::png\b', 'rsemu_host::display::png', src)
    src = re.sub(r'(?<![\w:])(\$?crate)::(Error|Result)\b', r'\1::core::\2', src)
    src = re.sub(r'(?<![\w:])rsemu::((?:[A-Za-z_0-9]+::)*[A-Za-z_0-9]+)', doc_path, src)
    return src


def rewrite_includes(old, new, src, lay):
    def rep(m):
        t = os.path.normpath(os.path.join(os.path.dirname(old), m.group(2)))
        if t not in lay:
            return m.group(0)
        nt = lay[t]
        rel = os.path.relpath(nt, os.path.dirname(new))
        return f'include_{m.group(1)}!("{rel}")'
    return INCLUDE_RE.sub(rep, src)


def root_core_paths(src):
    """In the crate root, `core` is the shim's `rsemu_core`; a bare `core::`
    that meant libcore must say `::core::`."""
    code, _ = sanitize(src)
    edits = []
    for m in re.finditer(r'(?<![\w:$])core\s*::', code):
        edits.append((m.start(), m.start(), '::'))
    for a, b, r in sorted(edits, reverse=True):
        src = src[:a] + r + src[b:]
    return src


def attr_start(lines, i):
    """Index of the first line of the attribute/doc/comment run that ends just
    above line i."""
    j = i
    while j > 0:
        s = lines[j - 1].strip()
        if s.startswith('#[') or s.startswith('///') or (s.startswith('//') and not s.startswith('//!')):
            j -= 1
            continue
        # The tail of a multi-line attribute: walk up to its `#[`.
        if s.endswith(')]') or s.endswith(']') or s.endswith(',') or s.endswith('('):
            k = j - 1
            depth = 0
            found = False
            while k >= 0:
                t = lines[k]
                depth += t.count(']') - t.count('[')
                if lines[k].strip().startswith('#[') and depth <= 0:
                    found = True
                    break
                k -= 1
            if found and k < j - 1:
                j = k
                continue
        break
    return j


def strip_missing_mods(path_new, src, root, exists=None):
    """Remove `mod x;` declarations whose file the crate does not carry, and
    `use` items naming them. `exists(path)` says whether the crate carries a
    path; by default, whether it is on disk under `root`."""
    if exists is None:
        def exists(x):
            return os.path.exists(os.path.join(root, x))
    code, _ = sanitize(src)
    d = os.path.dirname(path_new)
    base = os.path.basename(path_new)
    if base in ('mod.rs', 'lib.rs'):
        child_dir = d
    else:
        child_dir = os.path.join(d, base[:-3])
    removed = []
    lines = src.split('\n')
    # brace depth per line start
    depth_at = []
    depth = 0
    pos = 0
    for ln in code.split('\n'):
        depth_at.append(depth)
        depth += ln.count('{') - ln.count('}')
        pos += len(ln) + 1
    kill = set()
    code_lines = code.split('\n')
    for i, ln in enumerate(code_lines):
        m = re.match(r'\s*(pub(\([^)]*\))?\s+)?mod\s+(\w+)\s*;', ln)
        if not m or depth_at[i] != 0:
            continue
        name = m.group(3)
        j = attr_start(lines, i)
        block = '\n'.join(lines[j:i])
        pm = re.search(r'#\[path\s*=\s*"([^"]+)"\]', block)
        if pm:
            cands = [os.path.join(d, pm.group(1))]
        else:
            cands = [os.path.join(child_dir, name + '.rs'), os.path.join(child_dir, name, 'mod.rs')]
        if any(exists(os.path.normpath(x)) for x in cands):
            continue
        removed.append(name)
        kill.update(range(j, i + 1))
    if not removed:
        return src, []
    # `use` items naming a removed module.
    text = '\n'.join(lines)
    for name in removed:
        for m in re.finditer(r'(?m)^[ \t]*(pub(\([^)]*\))?\s+)?use\s+[^;]*;', code):
            stmt = m.group(0)
            if re.search(r'(^|[\s{,:])' + name + r'\s*::', stmt) or re.search(r'::\s*' + name + r'\s*;', stmt):
                a = code.count('\n', 0, m.start())
                b = code.count('\n', 0, m.end())
                j = attr_start(lines, a)
                kill.update(range(j, b + 1))
    out = [ln for i, ln in enumerate(lines) if i not in kill]
    return '\n'.join(out), removed


# ---------------------------------------------------------------------------
# The crate root
# ---------------------------------------------------------------------------

def split_inner(src):
    """(leading inner attributes and docs, rest)."""
    lines = src.split('\n')
    i = 0
    depth = 0
    last = 0
    while i < len(lines):
        s = lines[i].strip()
        if depth > 0:
            depth += s.count('[') - s.count(']')
            i += 1
            if depth <= 0:
                last = i
            continue
        if s.startswith('//!') or s == '' or (s.startswith('//') and not s.startswith('///')):
            i += 1
            if s.startswith('//!'):
                last = i
            continue
        if s.startswith('#!['):
            depth = s.count('[') - s.count(']')
            i += 1
            if depth <= 0:
                last = i
            continue
        break
    return '\n'.join(lines[:last]), '\n'.join(lines[last:])


def unit_name(u):
    return u.split('/')[1]


def dep_kind(d):
    s = M.SPEC[d]
    if s['kind'] in ('generated', 'host', 'core'):
        return 'glob'
    r = s['root']
    if s['units']:
        return 'primary' if r.endswith(tuple('/' + n for n in [r.split('/')[1]])) and os.path.isdir(
            os.path.join(MONO, 'src', r)) and os.path.exists(os.path.join(MONO, 'src', r, 'mod.rs')) else 'regmod'
    return 'flat'


def is_regmod(c):
    s = M.SPEC[c]
    r = s['root']
    return bool(r) and os.path.exists(os.path.join(MONO, 'src', r + '.rs'))


def shim(c, p, src_text, taken=frozenset()):
    """The path-preserving imports at the crate root (§1.1)."""
    s = M.SPEC[c]
    L = []
    L.append('// Path-preserving imports (rsemu docs/split/design.md §1.1). The code here')
    L.append('// moved out of the rsemu monolith and still names `crate::core::…`,')
    L.append('// `crate::dev::…` and so on; these resolve those paths to the crates that')
    L.append('// hold them now. Transitional: the paths can be rewritten to the direct form')
    L.append('// at leisure.')

    def gate(d):
        if d in p['mandatory']:
            return ''
        if d in p['dev'] and d not in p['normal']:
            return '#[cfg(test)]\n'
        if d in p['optional']:
            return f'#[cfg(feature = "{M.pkg(d)}")]\n'
        return ''

    def uses(d):
        return d == c or d in p['normal'] or d in p['dev']

    def add(line):
        name = re.search(r'(?:as|::)\s*(\w+);\s*$', line)
        if name and name.group(1) in taken:
            return
        L.append(line)

    # core / machine / host
    if c == 'core':
        L.append('#[allow(unused_imports)]\nuse crate as core;')
    elif uses('core'):
        add('#[allow(unused_imports)]\nuse rsemu_core as core;')
        add('#[allow(unused_imports)]\nuse rsemu_core::machine;')
        if c != 'host':
            add('#[allow(unused_imports)]\nuse rsemu_core::host;')
    for d, alias in (('bus', 'bus'), ('jit', 'jit'), ('ir', 'ir'), ('float', 'float'), ('fw-pcbios', 'fw'),
                     ('usermode', 'usermode'), ('accel', 'accel'), ('ffi', 'ffi')):
        if d == c:
            if c != 'float':
                add(f'#[allow(unused_imports)]\nuse crate as {alias};')
        elif uses(d):
            add(f'{gate(d)}#[allow(unused_imports)]\nuse {M.ident(d)} as {alias};')
    if c == 'bus':
        L.append('#[allow(unused_imports)]\nuse crate as family;')
    # cpu
    cpus = []
    for cc in M.CPUS:
        d = 'cpu-' + cc
        if d == c:
            cpus.append(f'    pub(crate) use crate as {cc};')
        elif uses(d):
            g = gate(d).replace('\n', '\n    ')
            cpus.append(f'    {g}pub(crate) use {M.ident(d)} as {cc};')
    if cpus and 'cpu' not in taken:
        L.append('#[allow(unused_imports)]\npub(crate) mod cpu {')
        L += cpus
        L.append('}')
    # dev
    devs = []
    if c != 'core':
        devs.append('    pub(crate) use rsemu_core::dev::*;')
        devs.append('    pub(crate) use rsemu_core::dt::fdt;')
    own_units = []
    if s['root'] and s['root'].startswith('dev/'):
        devs.append(f'    pub(crate) use crate as {unit_name(s["root"])};')
    for u in s['units']:
        if u.startswith('dev/'):
            own_units.append(u)
    for u in own_units:
        g = M.unit_gate(u)
        ga = f'#[cfg({g})]\n    ' if g else ''
        devs.append(f'    {ga}pub(crate) use crate::{unit_name(u)};')
    if uses('bus') and c != 'bus' and re.search(r'\bapb_bridge\b', src_text):
        g = gate('bus').strip()
        cond = 'feature = "dev-apb-bridge"'
        if g:
            cond = f'all({g[7:-2]}, {cond})'
        devs.append(f'    #[cfg({cond})]\n    pub(crate) use rsemu_bus::apb_bridge;')
    for d in M.ORDER:
        if not d.startswith('dev-') or d == c or not uses(d):
            continue
        sd = M.SPEC[d]
        g = gate(d).replace('\n', '\n    ')
        if sd['kind'] == 'generated' or is_regmod(d):
            devs.append(f'    {g}pub(crate) use {M.ident(d)}::*;')
            if is_regmod(d):
                devs.append(f'    {g}pub(crate) use {M.ident(d)} as {unit_name(sd["root"])};')
        else:
            devs.append(f'    {g}pub(crate) use {M.ident(d)} as {unit_name(sd["root"])};')
            if sd['units']:
                devs.append(f'    {g}pub(crate) use {M.ident(d)}::*;')
    if c not in ('core', 'float') and devs:
        L.append('#[allow(unused_imports)]\npub(crate) mod dev {')
        L += devs
        L.append('}')
    return '\n'.join(L) + '\n'


def unit_decl(u, newname=None):
    """The `pub mod` declaration of a unit, with its docs and gates."""
    block = M.unit_block(u)
    return block


def generated_register(c):
    s = M.SPEC[c]
    calls = []
    for u in s['units']:
        f = os.path.join(MONO, 'src', u, 'mod.rs')
        if not os.path.exists(f):
            f = os.path.join(MONO, 'src', u + '.rs')
        if 'pub fn register(c: &mut' not in open(f, encoding='utf-8').read():
            continue
        g = M.unit_gate(u)
        ga = f'#[cfg({g})]\n    ' if g else ''
        calls.append(f'    {ga}{unit_name(u)}::register(c)?;')
    return ('\n/// Register every family this crate holds with a\n'
            '/// [`Catalog`](rsemu_core::machine::Catalog): each module\'s own `register`,\n'
            '/// under the feature that compiles it. A second call is a no-op.\n'
            '///\n/// # Errors\n///\n/// If another family already claimed one of the classes or migration steps.\n'
            '#[allow(unused_variables)]\n'
            'pub fn register(c: &mut rsemu_core::machine::Catalog) -> rsemu_core::Result<()> {\n'
            + '\n'.join(calls) + '\n    Ok(())\n}\n')


TAKEN_RE = r'(?m)^\s*(?:pub(?:\([^)]*\))?\s+)?(?:use\s+[^;]*?\s+as\s+|mod\s+|use\s+[\w:]*::)(\w+)\s*[;{]'


def root_taken(c):
    """Names the root file defines itself, which the shim must not shadow."""
    s = M.SPEC[c]
    if not s['root']:
        return set()
    for f in (s['root'] + '/mod.rs', s['root'] + '.rs'):
        p = os.path.join(MONO, 'src', f)
        if os.path.exists(p):
            return set(re.findall(TAKEN_RE, open(p, encoding='utf-8').read()))
    return set()


def build_root(c, p, root_src, all_text):
    s = M.SPEC[c]
    head = []
    gate = p['gate']
    if gate:
        head.append(f'#![cfg({gate})]')
    head.append('#![cfg_attr(not(feature = "std"), no_std)]')
    head.append('#![cfg_attr(docsrs, feature(doc_cfg))]')
    if root_src is not None:
        inner, rest = split_inner(root_src)
    else:
        inner = f'//! {s["desc"]}.\n//!\n//! Part of [rsemu](https://github.com/rsemu/rsemu); see its README for the\n//! crate map.'
        rest = ''
    taken = set(re.findall(TAKEN_RE, rest))
    body = [inner, '', '\n'.join(head), '', 'extern crate alloc;', '', shim(c, p, all_text, taken)]
    if c == 'core':
        body.append(core_modules())
    elif c == 'host':
        body.append(host_modules())
    else:
        for u in s['units']:
            body.append(unit_decl(u))
            body.append('')
        if s['kind'] == 'generated':
            body.append(generated_register(c))
    body.append(rest)
    return '\n'.join(body)


def core_modules():
    lib = M.GLUE['']
    host = M.GLUE['host']
    out = []
    out.append(lib['machine'][0])
    out.append('')
    blk = re.sub(r'pub mod host;\s*$', '', lib['host'][0].rstrip())
    out.append(blk + '\n/// The host seams devices implement or call: character devices, the host\n'
               '/// clock, the signal disposition, and the display, audio and input traits\n'
               '/// with their hook types. The frontends that drive them are `rsemu-host`.\npub mod host {')
    for n in ('audio', 'chardev', 'clock', 'display', 'input', 'signal'):
        b = host[n][0]
        out.append('\n'.join('    ' + x if x.strip() else x for x in b.split('\n')))
    out.append('}')
    out.append('')
    out.append('/// Devices whose code is the framework\'s: the removable-medium seam.')
    out.append('pub mod dev {')
    b = M.GLUE['dev']['medium'][0]
    out.append('\n'.join('    ' + x if x.strip() else x for x in b.split('\n')))
    out.append('}')
    return '\n'.join(out) + '\n'


def host_modules():
    host = M.GLUE['host']
    out = []
    # The host units the monolith has at this commit (`nvram` came later).
    names = [u.split('/')[1] for u in M.SPEC['host']['units']]
    for n in names:
        out.append(host[n][0])
        out.append('')
    out.append(re.sub(r'pub mod display;\s*$', '', host['display'][0].rstrip()))
    out.append('pub mod display {')
    out.append('    //! Display output: the seam (`rsemu_core::host::display`), re-exported, plus')
    out.append('    //! the PNG writer.')
    out.append('    pub use rsemu_core::host::display::*;')
    out.append('')
    out.append('    #[cfg(feature = "display-png")]')
    out.append('    #[cfg_attr(docsrs, doc(cfg(feature = "display-png")))]')
    out.append('    pub mod png;')
    out.append('}')
    out.append('')
    out.append('/// The host seams from `rsemu-core`, beside the frontends that implement them,')
    out.append('/// under the paths the frontends\' code names.')
    out.append('#[allow(unused_imports)]')
    out.append('pub(crate) mod host {')
    out.append('    pub(crate) use rsemu_core::host::*;')
    for n in names + ['display']:
        b = host[n]
        g = b[1]
        ga = f'#[cfg({g})]\n    ' if g else ''
        out.append(f'    {ga}pub(crate) use crate::{n};')
    out.append('}')
    return '\n'.join(out) + '\n'


# ---------------------------------------------------------------------------
# Cargo.toml
# ---------------------------------------------------------------------------

def feature_comments():
    """Comment block in front of every feature in the monolith's manifest."""
    text = open(os.path.join(MONO, 'Cargo.toml'), encoding='utf-8').read()
    sec = text[text.index('\n[features]\n'):]
    sec = sec[:sec.index('\n[[bench]]')]
    out = {}
    pending = []
    for ln in sec.split('\n'):
        s = ln.strip()
        if s.startswith('#'):
            pending.append(ln)
            continue
        m = re.match(r'([a-z0-9-]+)\s*=', s)
        if m:
            out[m.group(1)] = pending
            pending = []
            continue
        if s == '':
            pending = []
    return out


FEATURE_COMMENTS = None

EXT_SPEC = {
    'oxideav-png': '{ version = "0.1.12", default-features = false',
    'minifb': '{ version = "0.28", default-features = false, features = ["x11"]',
    'fstool': '{ version = ">=0.4.26, <0.4.28", default-features = false, features = ["gzip", "zstd"]',
    'pktkit': '{ version = "0.1.3", default-features = false',
    'purecrypto': '{ version = "0.10", default-features = false, features = ["hash", "ec", "cipher"]',
    'oscall': '{ version = "0.1", default-features = false',
}

# External dependencies that only one target reaches, as rsemu declares them
# (`oscall` is the KVM backend's, which compiles on Linux x86-64 alone).
EXT_TARGET = {
    'oscall': 'cfg(all(target_os = "linux", target_arch = "x86_64"))',
}


EXT_TARGET_COMMENT = {
    'oscall': ['# The operating-system layer under the KVM backend: `/dev/kvm`, the `ioctl`s,',
               '# the `mmap`s and the timers, by raw `syscall` with no libc. First-party (MIT),',
               '# no dependencies of its own, and `no_std` with its defaults off. Linux x86-64',
               '# only, the one target the backend compiles on, so another build fetches nothing.'],
}


# A dependency requirement above SERIES: the crate uses API its sibling gained
# after 0.1.0, so a lockfile still on the older release must not satisfy it.
MIN_VERSION = {}

# The series every rsemu dependency is asked for. rsemu-core 0.2.0 broke its
# API (a field added to RealizeOptions, now #[non_exhaustive]), and every crate
# shows core's types in its own, so the whole set moved to 0.2 together.
SERIES = '0.2'


def mono_rust_version():
    """rsemu's MSRV, which every split crate holds to as well."""
    m = re.search(r'^rust-version\s*=\s*"([^"]+)"', open(os.path.join(MONO, 'Cargo.toml'), encoding='utf-8').read(),
                  re.M)
    return m.group(1)

KEYWORDS = {
    'core': ['emulator', 'emulation', 'virtualization', 'no_std'],
}


def cargo_toml(c, p, lay):
    global FEATURE_COMMENTS
    if FEATURE_COMMENTS is None:
        FEATURE_COMMENTS = feature_comments()
    s = M.SPEC[c]
    name = M.pkg(c)
    L = []
    L.append('[package]')
    L.append(f'name          = "{name}"')
    L.append('version       = "0.1.0"')
    L.append('edition       = "2024"')
    L.append('# The floor rsemu holds to (its Cargo.toml says why); CI builds on it.')
    L.append(f'rust-version  = "{mono_rust_version()}"')
    L.append('authors       = ["Karpeles Lab Inc."]')
    L.append('license       = "MIT"')
    L.append(f'description   = "{s["desc"]}"')
    L.append(f'repository    = "https://github.com/rsemu/{name}"')
    L.append('homepage      = "https://github.com/rsemu/rsemu"')
    L.append('readme        = "README.md"')
    kw = ['emulator', 'emulation', 'no_std']
    L.append(f'keywords      = {toml_list(kw)}')
    L.append('categories    = ["emulators", "no-std"]')
    L.append('# What ships is what a dependent compiles: `src/` and the files it')
    L.append('# `include_str!`s. Tests, docs, scripts and CI stay in the repository, and so')
    L.append('# do the in-tree unit-test files, which only `cfg(test)` declares.')
    excl = ['/.github', '/docs', '/scripts', '/tests', '/fuzz', '/benches', '/CLAUDE.md', '/release-plz.toml',
            '/CHANGELOG.md', '/src/**/tests.rs', '/src/**/tests/', '/src/**/tests_*.rs', '/src/**/*tests.rs',
            '/src/**/conformance.rs', '/machines/tests']
    # Not v7m/liftdiff.rs: `test-support` exposes it (rsemu-dev-stm32's tests use it).
    specific = {'src/usermode/proof.rs', 'src/cpu/arm/v7m/corpus.rs',
                'src/cpu/arm/v7m/differential.rs', 'src/dev/rp2/regsweep.rs', 'src/cpu/mos6502/wozmon.rs'}
    for old, new in lay.items():
        if old in specific:
            excl.append('/' + new)
    L.append('exclude = [')
    for e in excl:
        L.append(f'    "{e}",')
    L.append(']')
    L.append('')
    L.append('[dependencies]')
    for d in sorted(p['normal'], key=M.ORDER.index):
        opt = ', optional = true' if d in p['optional'] else ''
        v = MIN_VERSION.get(c, {}).get(d, SERIES)
        L.append(f'{M.pkg(d)} = {{ version = "{v}", default-features = false{opt} }}')
    for e in sorted(p['ext']):
        if e not in EXT_TARGET:
            L.append(f'{e} = {EXT_SPEC[e]}, optional = true }}')
    for e in sorted(p['ext']):
        if e in EXT_TARGET:
            L.append('')
            L += EXT_TARGET_COMMENT.get(e, [])
            L.append(f"[target.'{EXT_TARGET[e]}'.dependencies]")
            L.append(f'{e} = {EXT_SPEC[e]}, optional = true }}')
    devdeps = []
    for d in sorted(p['dev'] | test_support_deps(c, p), key=M.ORDER.index):
        feats = (['test-support'] if d in test_support_deps(c, p) else []) + M.DEV_FEATURES.get(c, {}).get(d, [])
        f = f', features = {toml_list(feats)}' if feats else ''
        devdeps.append(f'{M.pkg(d)} = {{ version = "{MIN_VERSION.get(c, {}).get(d, SERIES)}"{f} }}')
    for e in sorted(p['ext_dev']):
        devdeps.append(f'{e} = {EXT_SPEC[e]} }}')
    if devdeps:
        L.append('')
        L.append('[dev-dependencies]')
        L += devdeps
    L.append('')
    L.append('[features]')
    L.append('# `std` is a default feature, as in rsemu: `--no-default-features` is the')
    L.append('# `no_std` build. A dependent names exactly the components it wants; every')
    L.append('# component feature has the same name as in rsemu, and a name that belongs to')
    L.append('# another rsemu crate is forwarded to it (docs/split/design.md §3).')
    L.append(f'default = {toml_list(p["default"])}')
    for f, items in p['defs'].items():
        L.append('')
        o = M.OWNER.get(f)
        com = FEATURE_COMMENTS.get(f, []) if (o in (c, None, 'umbrella') or f == 'std') else []
        if f.startswith('rsemu-'):
            com = [f'# The optional dependency on `{f}`, turned on by the features that need it.']
        elif o not in (c, None, 'umbrella') and f != 'std':
            if o in p['normal']:
                com = [f'# `{o}`\'s `{f}`, forwarded: the code here names it.']
            else:
                com = [f'# The name `{f}`, which `rsemu-{o}` owns: a flag here, because the code',
                       f'# here checks it; `rsemu-{o}` turns it on in this crate where it depends on it.']
        if not com:
            com = [f'# `{f}`.']
        L += com
        L.append(f'{toml_key(f)} = {toml_list(items)}')
    L.append('')
    L.append('[lints.rust]')
    L.append('# Scoped `#[allow(unsafe_code)]` only in the subsystems rsemu\'s CLAUDE.md lists.')
    L.append('unsafe_code       = "deny"')
    L.append('missing_docs      = "warn"')
    L.append('unreachable_pub   = "warn"')
    L.append('')
    L.append('[lints.clippy]')
    L.append('# Guest arithmetic wraps by definition, so the intent is spelled out at every')
    L.append('# site rather than inherited from the build profile.')
    L.append('arithmetic_side_effects = "allow"')
    L.append('')
    L.append('# See rsemu\'s Cargo.toml: full DWARF makes the test binaries enormous.')
    L.append('[profile.dev]')
    L.append('debug = "line-tables-only"')
    L.append('')
    L.append('[profile.dev.package."*"]')
    L.append('debug = false')
    L.append('')
    L.append('[package.metadata.docs.rs]')
    L.append('all-features = true')
    L.append('rustdoc-args = ["--cfg", "docsrs"]')
    return '\n'.join(L) + '\n'


def test_support_deps(c, p):
    """Sibling crates whose `test-support` items this crate's tests use."""
    out = set()
    text = ''
    for f in M.files_of(c):
        text += open(os.path.join(MONO, f), encoding='utf-8', errors='replace').read()
    if c != 'core' and 'counting_exceptions' in text:
        out.add('core')
    if c != 'cpu-x86' and 'x86::testkit' in text:
        out.add('cpu-x86')
    if c != 'cpu-arm' and 'liftdiff' in text and 'cpu-arm' in (p['normal'] | p['dev']):
        out.add('cpu-arm')
    return out


def toml_list(xs):
    return '[' + ', '.join(f'"{x}"' for x in xs) + ']'


def toml_key(k):
    return k


# ---------------------------------------------------------------------------
# Repository files
# ---------------------------------------------------------------------------

def tmpl(name, **kw):
    t = open(os.path.join(TEMPLATES, name), encoding='utf-8').read()
    for k, v in kw.items():
        t = t.replace('{{' + k + '}}', v)
    return t


def repo_files(c, p, dest):
    for k, v in repo_texts(c, p).items():
        path = os.path.join(dest, k)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, 'w', encoding='utf-8').write(v)


def repo_texts(c, p):
    """The repository files of crate `c`: path -> text."""
    name = M.pkg(c)
    s = M.SPEC[c]
    owned = sorted(f for f, o in M.OWNER.items() if o == c and f in p['declared'])
    feats = ', '.join(f'`{f}`' for f in owned[:12]) + (' …' if len(owned) > 12 else '')
    gate = p['gate']
    deps = ', '.join(f'`{M.pkg(d)}`' for d in sorted(p['normal'], key=M.ORDER.index)) or 'none'
    w = {
        'README.md': tmpl('README.md', NAME=name, IDENT=M.ident(c), DESC=s['desc'], FEATURES=feats or '(none of its own)',
                          DEPS=deps),
        'LICENSE': open(os.path.join(MONO, 'LICENSE'), encoding='utf-8').read() + (
            tmpl('LICENSE-fogleman') if c == 'dev-nes' else ''),
        'CLAUDE.md': tmpl('CLAUDE.md', NAME=name),
        'CHANGELOG.md': tmpl('CHANGELOG.md', NAME=name),
        'release-plz.toml': tmpl('release-plz.toml', NAME=name),
        '.gitignore': tmpl('gitignore'),
        '.github/workflows/ci.yml': tmpl('ci.yml', NAME=name, NOSTD='true', EXTRA=ci_extra(c)),
        '.github/workflows/release-plz.yml': tmpl('release-plz.yml', NAME=name),
        'rust-toolchain.toml': open(os.path.join(MONO, 'rust-toolchain.toml'), encoding='utf-8').read(),
        'rustfmt.toml': open(os.path.join(MONO, 'rustfmt.toml'), encoding='utf-8').read()
        if os.path.exists(os.path.join(MONO, 'rustfmt.toml')) else None,
    }
    return {k: v for k, v in w.items() if v is not None}


def ci_extra(c):
    gate = M.crate_gate(c)
    nsf = ''
    if gate:
        nsf = M.FEAT_RE.findall(gate)[0]
    w = f'    with:\n      no-std-features: {nsf}\n' if nsf else ''
    if c == 'dev-stm32':
        return ('    with:\n      no-std-features: dev-stm32\n      extra-checks: |\n'
                '        python3 scripts/gen-stm32l4-machines.py --check machines\n'
                '        python3 scripts/gen-stm32f4-machines.py --check machines\n'
                '        python3 scripts/gen-stm32u5-machines.py --check machines\n')
    return w


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------

def transform_source(c, old, new, src, lay):
    """The mechanical rewrites (§16.4) of one monolith source file `old`,
    landing at `new` in crate `c`: escaping `super::` chains, the crate's
    `Error`/`Result`, `rsemu::` doc paths, `include_*!` targets and libcore's
    `::core::`."""
    src = rewrite_super(c, old, src)
    src = rewrite_paths(src)
    if 'cpu' in root_taken(c):
        # The crate has a `cpu` module of its own; name the CPU crates directly.
        src = re.sub(r'\bcrate::cpu::(\w+)', lambda m: M.ident('cpu-' + m.group(1)), src)
    if c == 'float':
        # No `float` alias at the root: the crate's own test forbids the word.
        src = re.sub(r'(?<![\w:])crate::float::', 'crate::', src)
    src = rewrite_includes(old, new, src, lay)
    # A bare `core::` meant libcore in the monolith, but the root's `core`
    # alias reaches every `use super::*` below it; say `::core::`. Not
    # where a file imports the monolith's `core` module under that name.
    if new == 'src/lib.rs' or not re.search(r'use\s+crate::(core\s*;|\{[^}]*\bcore\s*[,}])|\bmod\s+core\b', src):
        src = root_core_paths(src)
    return src


def generate(c, fmt=None):
    """Crate `c`'s tree as `extract` produces it from the monolith's current
    checkout, without the history: path -> bytes. `fmt(path, text)` formats a
    Rust source as `cargo fmt` does (left unformatted without it). The
    follow-up commits of `split/fixes/` are not applied."""
    p = plan(c)
    lay = layout(c)
    files = collections.OrderedDict()
    for old, new in lay.items():
        files[new] = open(os.path.join(MONO, old), 'rb').read()
    all_text = ''
    for old, new in lay.items():
        if new.endswith('.rs') and old.startswith('src/'):
            all_text += files[new].decode('utf-8')
    root_old = next((old for old, new in lay.items() if new == 'src/lib.rs'), None)
    for old, new in lay.items():
        if new.endswith('.rs') and old.startswith('src/') and new.startswith('src/'):
            files[new] = transform_source(c, old, new, files[new].decode('utf-8'), lay).encode('utf-8')
    have = set(files)
    for old, new in lay.items():
        if new.endswith('.rs') and new.startswith('src/'):
            src2, removed = strip_missing_mods(new, files[new].decode('utf-8'), None, exists=have.__contains__)
            if removed:
                files[new] = src2.encode('utf-8')
    root_src = files['src/lib.rs'].decode('utf-8') if root_old else None
    files['src/lib.rs'] = build_root(c, p, root_src, all_text).encode('utf-8')
    files['Cargo.toml'] = cargo_toml(c, p, lay).encode('utf-8')
    for k, v in repo_texts(c, p).items():
        files[k] = v.encode('utf-8')
    if fmt:
        for k in list(files):
            if k.startswith('src/') and k.endswith('.rs'):
                files[k] = fmt(k, files[k])
    return files


def extract(c):
    dest = os.path.join(SPLIT, M.pkg(c))
    if os.path.exists(dest):
        sys.exit(f'{dest} exists')
    p = plan(c)
    lay = layout(c)
    filter_repo(c, lay, dest)
    # Sources
    all_text = ''
    for old, new in lay.items():
        if new.endswith('.rs') and old.startswith('src/'):
            all_text += open(os.path.join(dest, new), encoding='utf-8').read()
    root_old = None
    for old, new in lay.items():
        if new == 'src/lib.rs':
            root_old = old
    for old, new in lay.items():
        if not (new.endswith('.rs') and old.startswith('src/') and new.startswith('src/')):
            continue
        path = os.path.join(dest, new)
        src = open(path, encoding='utf-8').read()
        open(path, 'w', encoding='utf-8').write(transform_source(c, old, new, src, lay))
    # Strip declarations of modules that stayed behind (two passes: the root
    # is written below and is checked after).
    removed_all = {}
    for old, new in lay.items():
        if new.endswith('.rs') and new.startswith('src/'):
            path = os.path.join(dest, new)
            src = open(path, encoding='utf-8').read()
            src2, removed = strip_missing_mods(new, src, dest)
            if removed:
                removed_all[new] = removed
                open(path, 'w', encoding='utf-8').write(src2)
    root_path = os.path.join(dest, 'src', 'lib.rs')
    root_src = open(root_path, encoding='utf-8').read() if root_old else None
    open(root_path, 'w', encoding='utf-8').write(build_root(c, p, root_src, all_text))
    open(os.path.join(dest, 'Cargo.toml'), 'w', encoding='utf-8').write(cargo_toml(c, p, lay))
    repo_files(c, p, dest)
    subprocess.run(['cargo', 'fmt'], cwd=dest)
    subprocess.run(['git', 'add', '-A'], cwd=dest, check=True)
    msg = (f'build: {M.pkg(c)} is a crate of its own\n\n'
           f'Split out of the rsemu monolith (docs/split/design.md, Phase B): the\n'
           f'history above is rsemu\'s, filtered to these files. This commit adds the\n'
           f'crate root\'s path-preserving imports (§1.1), the manifest with rsemu\'s\n'
           f'feature names (§3), and the repository files.\n\n'
           f'Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>\n')
    subprocess.run(['git', 'commit', '-q', '-m', msg], cwd=dest, check=True)
    subprocess.run(['git', 'branch', '-M', 'master'], cwd=dest, check=True)
    return dest, p, removed_all


def crates_toml():
    L = ['# The rsemu crates, in topological order (a crate after everything it',
         '# depends on), with their normal rsemu dependencies. Generated by',
         '# split/extract.py --crates-toml; gen-patch.py and clone-all.sh read it.',
         '# Dev-dependencies count for the order too (crates.io wants them published).', '']
    # RELEASE_ORDER, made a true topological order over the normal *and* the
    # dev-dependencies (crates.io refuses an upload whose dev-dependency it
    # does not know): a crate is held back until everything it names is out.
    plans = {c: plan(c) for c in M.RELEASE_ORDER}
    need = {c: (plans[c]['normal'] | plans[c]['dev'] | test_support_deps(c, plans[c])) - {c} for c in plans}
    order, left = [], list(M.RELEASE_ORDER)
    while left:
        c = next(x for x in left if need[x] <= set(order))
        order.append(c)
        left.remove(c)
    for c in order:
        p = plans[c]
        L.append(f'[crates."{M.pkg(c)}"]')
        L.append('deps = [' + ', '.join(f'"{M.pkg(d)}"' for d in sorted(p['normal'], key=M.ORDER.index)) + ']')
        L.append('')
    return '\n'.join(L)


def main(argv):
    if argv and argv[0] == '--crates-toml':
        print(crates_toml(), end='')
        return 0
    if argv and argv[0] == '--plan':
        for c in argv[1:]:
            p = plan(c)
            print(f'== {c}')
            print('  normal:', sorted(p['normal']), 'optional:', sorted(p['optional']), 'dev:', sorted(p['dev']))
            print('  ext:', sorted(p['ext']), 'ext-dev:', sorted(p['ext_dev']), 'default:', p['default'])
            for f, items in p['defs'].items():
                print(f'  {f} = {items}')
            for pr in p['problems']:
                print('  PROBLEM:', pr)
        return 0
    for c in argv:
        dest, p, removed = extract(c)
        print(f'{c}: {dest}')
        for k, v in removed.items():
            print(f'  stripped from {k}: {v}')
        for pr in p['problems']:
            print('  PROBLEM:', pr)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
