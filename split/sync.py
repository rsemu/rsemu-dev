#!/usr/bin/env python3
"""Replay the rsemu monolith's commits into the split crates.

    sync.py [options] [CRATE...]        # every crate by default

For each crate, the monolith commits after the crate's last-synced point are
replayed in order, one crate commit per monolith commit that changes
something in that crate, with the monolith commit's author, date and message
plus a `Monolith-Commit: <sha>` trailer, which is where the next run starts.

What a commit changes in a crate is not the monolith diff with its paths
renamed: it is the difference between the crate as `extract.py` would generate
it before the commit and after it (`extract.generate`), so everything the
extraction does beyond renames follows: the mechanical source rewrites, the
crate root with its shim, the generated `Cargo.toml` (a new feature, a feature
comment, a dependency, the MSRV), the README's feature list, the files a crate
gains or loses because `model.py` maps them there. That difference is merged
into the crate's checkout three-way (`git merge-file`, base = before, theirs =
after), so the hand-made commits on top of the extraction (`split/fixes/`,
release-plz's version bumps, the badges) stay as long as they do not overlap
the change. A merge that conflicts stops that crate at the commit, and the
run goes on with the others.

The last-synced point is the newest `Monolith-Commit:` trailer in the crate's
history, or the crate's entry in `split/synced.toml` if that is newer: a run
records there how far it looked for every crate it finished without a
conflict, so a crate the newest commits did not touch need not rescan them
(commit that file in rsemu-dev with the crates' pushes). Without either (the
first run) it is `--since`, or, with
`--detect-from REV`, found by generating the crate at every monolith commit
from REV to the target and taking the newest one whose tree is closest to the
crate's HEAD (the remaining differences are the hand-made fixes; they are
printed with `--verbose`).

Not synced (docs/split/design.md §16.4): `tests/`, `benches/`, `fuzz/`,
`src/bin`, `src/wasm.rs`, `web/`, and whatever else the crate map gives the
umbrella. Monolith files that no crate's layout carries and that are not the
umbrella's are reported as unmapped.

Options:
  --monolith DIR    the rsemu monolith repository (default: ../rsemu next to
                    the split directory, or $RSEMU_MONOLITH)
  --target REV      monolith revision to sync to (default: master)
  --since REV       last-synced monolith commit, for crates without a trailer
  --detect-from REV find the last-synced point from REV onwards instead
  --jobs N          monolith states generated in parallel (default 4)
  --dry-run         report what would be replayed; commit nothing
  --verbose         print every replayed commit and the base's residue
  --report FILE     also write the report as JSON
  --refresh MSGFILE after a change to extract.py, model.py or the templates:
                    regenerate every crate at its synced point and commit
                    the difference with the message in MSGFILE

Python 3 standard library and git (and rustfmt) only. The split directory
defaults to this repository's crates/ and can be set with RSEMU_SPLIT.
Its work/sync-cache (generated trees, content-addressed) and work/sync-wt
(monolith worktrees) are both safe to delete.
"""

import concurrent.futures
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
SPLIT = os.path.abspath(os.environ.get('RSEMU_SPLIT') or os.path.join(HERE, '..', 'crates'))
WORK = os.path.join(SPLIT, 'work')
CACHE = os.path.join(WORK, 'sync-cache')
BLOBS = os.path.join(CACHE, 'blobs')
STATES = os.path.join(CACHE, 'states')
FMTC = os.path.join(CACHE, 'fmt')
WT = os.path.join(WORK, 'sync-wt')
SCRATCH_MONO = os.path.join(SPLIT, 'mono')
TRAILER = 'Monolith-Commit'
SYNCED = os.path.join(HERE, 'synced.toml')

# Paths that stay in the monolith (§16.4): changes there are not reported.
STAYS = ('tests/', 'benches/', 'fuzz/', 'web/', 'src/bin/', 'src/wasm.rs', 'Cargo.toml', 'Cargo.lock',
         'CHANGELOG.md', '.github/', 'src/lib.rs',
         # §1.3: the umbrella's own documents, and the scripts that become
         # org-shared or belong to the split itself.
         'README.md', 'CLAUDE.md', 'ROADMAP.md', 'CONTRIBUTING.md', 'release-plz.toml', 'docs/README.md',
         'docs/boards.md', 'docs/status.md', 'docs/building.md', 'docs/bench-host.md', 'docs/upstream/',
         'docs/split/', 'scripts/deps-policy.sh', 'scripts/check.sh', 'scripts/feature-matrix.py',
         'scripts/fetch-testdata.sh', 'scripts/split-cratemap.py', 'scripts/crate-boundaries.py',
         'scripts/bench-vs-qemu.sh', 'scripts/wasi-')
# Crate files that are the crate's own and not compared when finding a base.
CRATE_OWN = ('CHANGELOG.md',)


def git(*args, cwd=None, inp=None, check=True, env=None):
    r = subprocess.run(['git', *args], cwd=cwd, input=inp, capture_output=True, check=False, env=env)
    if check and r.returncode != 0:
        raise RuntimeError(f'git {" ".join(args)} (in {cwd}): {r.stderr.decode(errors="replace").strip()}')
    return r.stdout.decode('utf-8', errors='replace')


def blob_sha(data):
    return hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest()


def put_blob(data):
    h = blob_sha(data)
    p = os.path.join(BLOBS, h[:2], h[2:])
    if not os.path.exists(p):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + f'.{os.getpid()}.{threading.get_ident()}'
        with open(tmp, 'wb') as f:
            f.write(data)
        os.replace(tmp, p)
    return h


def get_blob(h):
    with open(os.path.join(BLOBS, h[:2], h[2:]), 'rb') as f:
        return f.read()


# ---------------------------------------------------------------------------
# One monolith state: every crate's generated tree (run in a fresh process,
# because model.py reads its checkout at import).
# ---------------------------------------------------------------------------

def cargo_fmt(c, files, modes):
    """`files` formatted as the extraction's `cargo fmt` does: only what the
    crate's module tree reaches. Cached by the unformatted tree."""
    key = hashlib.sha1(json.dumps(sorted((p, modes[p], blob_sha(d)) for p, d in files.items())).encode()).hexdigest()
    p = os.path.join(FMTC, key + '.json')
    if os.path.exists(p):
        return json.load(open(p))
    os.makedirs(os.path.join(WORK, 'sync-fmt'), exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.path.join(WORK, 'sync-fmt')) as t:
        root = os.path.join(t, 'rsemu-' + c)
        for path, data in files.items():
            fp = os.path.join(root, path)
            os.makedirs(os.path.dirname(fp), exist_ok=True)
            open(fp, 'wb').write(data)
        r = subprocess.run(['cargo', 'fmt'], cwd=root, capture_output=True, text=True)
        if r.returncode != 0:
            sys.stderr.write(f'{c}: cargo fmt: {r.stderr.strip()[-2000:]}\n')
        man = {}
        for path in files:
            man[path] = [modes[path], put_blob(open(os.path.join(root, path), 'rb').read())]
    os.makedirs(FMTC, exist_ok=True)
    tmp = f'{p}.{os.getpid()}.tmp'
    json.dump(man, open(tmp, 'w'))
    os.replace(tmp, p)
    return man


def gen_state(sha, mono, crates):
    os.environ['RSEMU_MONO'] = mono
    sys.path.insert(0, HERE)
    import extract as E  # noqa: E402
    import model as M  # noqa: E402
    modes = {}
    for ln in git('ls-files', '-s', cwd=mono).split('\n'):
        if ln:
            meta, path = ln.split('\t', 1)
            modes[path] = meta.split()[0]
    out = {'sha': sha, 'crates': {}, 'mapped': [], 'assign': {}}
    mapped = set()
    for c in crates:
        lay = E.layout(c)
        mapped |= set(lay)
        back = {new: old for old, new in lay.items()}
        files = E.generate(c)
        out['crates'][c] = cargo_fmt(c, files, {p: modes.get(back.get(p), '100644') for p in files})
    out['mapped'] = sorted(mapped)
    out['unplaced'] = sorted(set(map(tuple, E.UNPLACED)))
    out['assign'] = {f: k for f, k in M.ASSIGN.items()}
    os.makedirs(STATES, exist_ok=True)
    tmp = os.path.join(STATES, f'{sha}.json.{os.getpid()}.tmp')
    json.dump(out, open(tmp, 'w'))
    os.replace(tmp, os.path.join(STATES, sha + '.json'))


def state_path(sha):
    return os.path.join(STATES, sha + '.json')


_states = {}


def load_state(sha):
    if sha not in _states:
        _states[sha] = json.load(open(state_path(sha)))
    return _states[sha]


def ensure_states(shas, monolith, crates_all, jobs):
    """Generate every state not cached yet, `jobs` at a time, each in its own
    worktree of the scratch clone."""
    need = [s for s in dict.fromkeys(shas) if not os.path.exists(state_path(s))]
    if not need:
        return
    if not os.path.isdir(os.path.join(SCRATCH_MONO, '.git')):
        git('clone', '-q', '--shared', monolith, SCRATCH_MONO)
    git('fetch', '-q', monolith, '+refs/heads/*:refs/remotes/monolith/*', cwd=SCRATCH_MONO)
    os.makedirs(WT, exist_ok=True)
    wts = []
    for i in range(jobs):
        d = os.path.join(WT, str(i))
        if not os.path.isdir(d):
            git('worktree', 'add', '-q', '--detach', d, need[0], cwd=SCRATCH_MONO)
        wts.append(d)
    free = list(wts)
    lock = threading.Lock()
    done = [0]
    print(f'generating {len(need)} monolith states ({jobs} at a time)', flush=True)

    def one(sha):
        with lock:
            d = free.pop()
        try:
            git('checkout', '-q', '--detach', '--force', sha, cwd=d)
            git('clean', '-qfdx', cwd=d)
            r = subprocess.run([sys.executable, '-I', os.path.abspath(__file__), '--gen-state', sha, '--mono', d,
                                *crates_all], capture_output=True, text=True)
            if r.returncode != 0:
                raise RuntimeError(f'state {sha[:10]}: {r.stderr[-3000:]}')
            if r.stderr.strip():
                sys.stderr.write(f'state {sha[:10]}: {r.stderr.strip()}\n')
        finally:
            with lock:
                free.append(d)
                done[0] += 1
                if done[0] % 10 == 0:
                    print(f'  {done[0]}/{len(need)} states', flush=True)

    with concurrent.futures.ThreadPoolExecutor(jobs) as ex:
        for f in [ex.submit(one, s) for s in need]:
            f.result()


# ---------------------------------------------------------------------------
# Crates
# ---------------------------------------------------------------------------

def crate_dir(c):
    return os.path.join(SPLIT, 'rsemu-' + c)


def crate_tree(c):
    out = {}
    for ln in git('ls-tree', '-r', '--full-tree', 'HEAD', cwd=crate_dir(c)).split('\n'):
        if ln:
            meta, path = ln.split('\t', 1)
            mode, typ, h = meta.split()
            if typ == 'blob':
                out[path] = [mode, h]
    return out


def trailer_base(c):
    """The newest monolith commit replayed into crate `c`, from its trailer."""
    out = git('log', '-1', f'--grep=^{TRAILER}: ', '--format=%(trailers:key=' + TRAILER + ',valueonly)',
              cwd=crate_dir(c)).strip()
    return out.split('\n')[-1].strip() if out else None


# synced.toml's value for a crate that has left the monolith.
MOVED = 'moved'


def read_synced():
    out = {}
    if os.path.exists(SYNCED):
        for ln in open(SYNCED, encoding='utf-8'):
            if ln.startswith('"rsemu-'):
                k, v = ln.split('=', 1)
                out[k.strip().strip('"').removeprefix('rsemu-')] = v.strip().strip('"')
    return out


def write_synced(d):
    L = ['# How far rsemu-dev/split/sync.py has replayed the rsemu monolith into each',
         '# crate: the monolith commit every later sync starts after. The newest',
         f'# `{TRAILER}:` trailer in the crate wins when it is newer. `{MOVED}` marks a',
         '# crate whose files are deleted from the monolith: it is not synced again.', '']
    order = [ln.split('"')[1] for ln in open(os.path.join(os.path.dirname(HERE), 'crates.toml'))
             if ln.startswith('[crates."rsemu-')]
    for k in order:
        if k.removeprefix('rsemu-') in d:
            L.append(f'"{k}" = "{d[k.removeprefix("rsemu-")]}"')
    open(SYNCED, 'w', encoding='utf-8').write('\n'.join(L) + '\n')


def newer(monolith, a, b):
    """The later of two monolith commits on one line of history."""
    if not a or not b:
        return a or b
    r = subprocess.run(['git', 'merge-base', '--is-ancestor', a, b], cwd=monolith)
    return b if r.returncode == 0 else a


def numstat(a, b):
    """Changed lines between two blobs (either may be None)."""
    with tempfile.TemporaryDirectory() as t:
        pa, pb = os.path.join(t, 'a'), os.path.join(t, 'b')
        open(pa, 'wb').write(a or b'')
        open(pb, 'wb').write(b or b'')
        r = subprocess.run(['git', 'diff', '--no-index', '--numstat', pa, pb], capture_output=True, text=True)
        n = 0
        for ln in r.stdout.split('\n'):
            p = ln.split('\t')
            if len(p) >= 2:
                n += int(p[0]) + int(p[1]) if p[0] != '-' else 1
        return n


def crate_blob(c, h):
    return subprocess.run(['git', 'cat-file', 'blob', h], cwd=crate_dir(c), capture_output=True, check=True).stdout


def residue(c, head, man):
    """Paths where the crate's HEAD and a generated tree differ, and how many
    lines in all."""
    paths = sorted(p for p in set(head) | set(man) if p not in CRATE_OWN and head.get(p) != man.get(p))
    lines = 0
    for p in paths:
        a = crate_blob(c, head[p][1]) if p in head else None
        b = get_blob(man[p][1]) if p in man else None
        lines += numstat(a, b)
    return paths, lines


def detect_base(c, shas):
    """The newest state among `shas` (oldest first) closest to the crate."""
    head = crate_tree(c)
    seen = {}
    best = None
    for s in shas:
        man = load_state(s)['crates'][c]
        key = json.dumps(man, sort_keys=True)
        if key not in seen:
            seen[key] = residue(c, head, man)
        paths, lines = seen[key]
        score = (lines, len(paths))
        if best is None or score <= best[0]:
            best = (score, s, paths)
    return best[1], best[2], best[0]


def commit_meta(monolith, sha):
    f = git('log', '-1', '--format=%an%x00%ae%x00%ad', '--date=raw', sha, cwd=monolith).rstrip('\n').split('\0')
    msg = git('log', '-1', '--format=%B', sha, cwd=monolith).rstrip('\n') + '\n'
    msg = git('interpret-trailers', '--trailer', f'{TRAILER}: {sha}', cwd=monolith, inp=msg.encode())
    msg = msg.rstrip('\n') + '\n'
    return f[0], f[1], f[2], msg


def merge3(ours, base, theirs):
    """(result or None for a deletion, conflicted?)."""
    if ours == theirs:
        return ours, False
    if ours == base:
        return theirs, False
    if base == theirs:
        return ours, False
    if ours is None or theirs is None:
        return None, True
    with tempfile.TemporaryDirectory() as t:
        po, pb, pt = (os.path.join(t, x) for x in 'obt')
        open(po, 'wb').write(ours)
        open(pb, 'wb').write(base or b'')
        open(pt, 'wb').write(theirs)
        r = subprocess.run(['git', 'merge-file', '-p', '--quiet', po, pb, pt], capture_output=True)
        return r.stdout, r.returncode != 0


def apply_change(c, prev, cur, msg, env=None):
    """Merge the generated change `prev` -> `cur` (manifests) into crate `c`'s
    checkout and commit it with `msg`. Returns ('none' | 'already' |
    'committed' | 'conflict', conflicting paths)."""
    d = crate_dir(c)
    changed = sorted(p for p in set(prev) | set(cur) if prev.get(p) != cur.get(p))
    if not changed:
        return 'none', []
    writes, conflicts = {}, []
    for p in changed:
        fp = os.path.join(d, p)
        ours = open(fp, 'rb').read() if os.path.isfile(fp) else None
        b = get_blob(prev[p][1]) if p in prev else None
        t = get_blob(cur[p][1]) if p in cur else None
        res, bad = merge3(ours, b, t)
        if bad:
            conflicts.append(p)
        elif res != ours:
            writes[p] = (res, cur[p][0] if p in cur else None)
        elif p in cur and ours is not None and os.access(fp, os.X_OK) != (cur[p][0] == '100755'):
            writes[p] = (res, cur[p][0])
    if conflicts:
        return 'conflict', conflicts
    if not writes:
        return 'already', []
    for p, (data, mode) in writes.items():
        fp = os.path.join(d, p)
        if data is None:
            os.remove(fp)
            git('rm', '-q', '--cached', '--ignore-unmatch', p, cwd=d)
            continue
        os.makedirs(os.path.dirname(fp) or '.', exist_ok=True)
        open(fp, 'wb').write(data)
        os.chmod(fp, 0o755 if mode == '100755' else 0o644)
        git('add', '--', p, cwd=d)
    if not git('diff', '--cached', '--name-only', cwd=d).strip():
        return 'already', []
    git('commit', '-q', '--cleanup=verbatim', '-F', '-', cwd=d, inp=msg.encode(), env=env)
    return 'committed', []


def clean_checkout(c):
    return not git('status', '--porcelain', '--untracked-files=no', cwd=crate_dir(c)).strip()


def replay(c, monolith, shas, base, dry, verbose):
    """Replay the states after `base` (in `shas`, oldest first) into crate
    `c`. Returns the per-crate report."""
    rep = {'base': base, 'replayed': [], 'skipped': 0, 'already': [], 'conflict': None}
    if not clean_checkout(c):
        rep['conflict'] = {'commit': None, 'why': 'the checkout has uncommitted changes'}
        return rep
    i = shas.index(base)
    prev = load_state(base)['crates'][c]
    for s in shas[i + 1:]:
        cur = load_state(s)['crates'][c]
        if prev == cur:
            rep['skipped'] += 1
        elif dry:
            rep['replayed'].append(s)
        else:
            an, ae, ad, msg = commit_meta(monolith, s)
            env = dict(os.environ, GIT_AUTHOR_NAME=an, GIT_AUTHOR_EMAIL=ae, GIT_AUTHOR_DATE=ad)
            what, paths = apply_change(c, prev, cur, msg, env)
            if what == 'conflict':
                rep['conflict'] = {'commit': s, 'paths': paths}
                return rep
            if what == 'committed':
                rep['replayed'].append(s)
                if verbose:
                    print(f'  {c}: {s[:10]} {msg.splitlines()[0]}', flush=True)
            else:
                rep['already'].append(s)
        prev = cur
    return rep


def refresh(crates, monolith, msgfile, synced):
    """After a change to the extraction itself (extract.py, model.py, the
    templates): regenerate each crate at its synced point and commit the
    difference to what the cache holds (the previous tool's output) as one
    commit with the message in `msgfile`. The cache then holds the new
    output, which later syncs merge against."""
    msg = open(msgfile, encoding='utf-8').read().rstrip('\n') + '\n'
    rc = 0
    by_sha = {}
    for c in crates:
        if c not in synced:
            sys.exit(f'{c}: no synced point in synced.toml; sync it first')
        by_sha.setdefault(synced[c], []).append(c)
    for sha, cs in by_sha.items():
        old = load_state(sha)
        os.replace(state_path(sha), state_path(sha) + '.old')
        _states.pop(sha, None)
        try:
            ensure_states([sha], monolith, list(old['crates']), 1)
        except Exception:
            os.replace(state_path(sha) + '.old', state_path(sha))
            raise
        new = load_state(sha)
        for c in cs:
            if not clean_checkout(c):
                print(f'{c}: the checkout has uncommitted changes; not refreshed')
                rc = 1
                continue
            what, paths = apply_change(c, old['crates'][c], new['crates'][c], msg)
            print(f'{c}: {what}' + (f' {paths}' if paths else ''))
            rc |= what == 'conflict'
        os.remove(state_path(sha) + '.old')
    return rc


def unmapped(monolith, shas):
    """Monolith files changed in the range that no crate carries and that are
    not the umbrella's: path -> (crate map's answer, first commit)."""
    out = {}
    for a, b in zip(shas, shas[1:]):
        sa, sb = load_state(a), load_state(b)
        mapped = set(sa['mapped']) | set(sb['mapped'])
        for f in git('diff', '--name-only', '--no-renames', a, b, cwd=monolith).split('\n'):
            if not f or f in mapped or f.startswith(STAYS) or f in out:
                continue
            k = sb['assign'].get(f) or sa['assign'].get(f)
            if f.startswith('src/') and k == 'umbrella':
                continue
            out[f] = (k, b)
    # Judged at the newest state: a file the crate map learned to place since
    # it first changed is placed.
    last = load_state(shas[-1])
    return {f: v for f, v in out.items() if f not in last['mapped']
            and not (f.startswith('src/') and last['assign'].get(f) == 'umbrella')}


def main(argv):
    if argv and argv[0] == '--gen-state':
        gen_state(argv[1], os.path.abspath(argv[3]), argv[4:])
        return 0
    sys.path.insert(0, HERE)
    opts = {'--monolith': os.environ.get('RSEMU_MONOLITH', os.path.join(os.path.dirname(SPLIT), 'rsemu')),
            '--target': 'master', '--since': None, '--detect-from': None, '--jobs': '4', '--report': None,
            '--refresh': None}
    flags = set()
    crates = []
    it = iter(argv)
    for a in it:
        if a in opts:
            opts[a] = next(it)
        elif a in ('--dry-run', '--verbose'):
            flags.add(a)
        elif a.startswith('-'):
            print(__doc__)
            return 2
        else:
            crates.append(a.removeprefix('rsemu-'))
    monolith = os.path.abspath(opts['--monolith'])
    order = []
    for ln in open(os.path.join(os.path.dirname(HERE), 'crates.toml')):
        if ln.startswith('[crates."rsemu-'):
            order.append(ln.split('"')[1].removeprefix('rsemu-'))
    for c in crates:
        if c not in order:
            sys.exit(f'unknown crate {c}')
    # A crate whose files have been deleted from the monolith (design §16.5)
    # is the source now: replaying the monolith into it would replay the
    # deletion and empty the crate. synced.toml marks it `moved`.
    moved = {c for c, v in read_synced().items() if v == MOVED}
    named = set(crates)
    for c in sorted(named & moved):
        print(f'{c}: moved out of the monolith; its own repository is the source, not synced')
    order = [c for c in order if c not in moved]
    crates = [c for c in crates if c not in moved] if crates else order
    if not crates:
        return 0
    for c in crates:
        if not os.path.exists(os.path.join(crate_dir(c), '.git')):
            sys.exit(f'{crate_dir(c)} is missing its own Git checkout')
    if opts['--refresh']:
        # The cache is shared: refreshing some crates would leave the others
        # with a base that already includes the change.
        if set(crates) != set(order):
            sys.exit('--refresh works on every crate at once (name none)')
        return refresh(crates, monolith, opts['--refresh'], read_synced())
    target = git('rev-parse', opts['--target'] + '^{commit}', cwd=monolith).strip()

    def rng(base):
        base = git('rev-parse', base + '^{commit}', cwd=monolith).strip()
        return [base] + git('rev-list', '--reverse', '--first-parent', f'{base}..{target}', cwd=monolith).split()

    bases = {}
    synced = read_synced()
    for c in crates:
        t = trailer_base(c)
        b = newer(monolith, t, synced.get(c))
        bases[c] = (b, 'trailer' if b == t else 'synced.toml') if b else None
    need_detect = [c for c in crates if bases[c] is None]
    if need_detect and not (opts['--since'] or opts['--detect-from']):
        sys.exit(f'no {TRAILER} trailer in {", ".join(need_detect)}: give --since or --detect-from')
    ranges = {}
    allshas = []
    for c in crates:
        if bases[c]:
            ranges[c] = rng(bases[c][0])
        else:
            ranges[c] = rng(opts['--detect-from'] or opts['--since'])
        allshas += ranges[c]
    ensure_states(allshas, monolith, order, int(opts['--jobs']))
    report = {'target': target, 'crates': {}}
    for c in crates:
        shas = ranges[c]
        if bases[c] is None and opts['--detect-from']:
            b, resid, score = detect_base(c, shas)
            bases[c] = (b, f'detected ({score[1]} paths, {score[0]} lines differ: the hand-made fixes)')
            if '--verbose' in flags:
                for p in resid:
                    print(f'  {c} residue at {b[:10]}: {p}')
        elif bases[c] is None:
            bases[c] = (shas[0], '--since')
        r = replay(c, monolith, shas, bases[c][0], '--dry-run' in flags, '--verbose' in flags)
        r['how'] = bases[c][1]
        report['crates'][c] = r
        subj = git('log', '-1', '--format=%h %s', r['base'], cwd=monolith).strip()
        line = (f'{c}: base {subj} [{r["how"]}]; replayed {len(r["replayed"])}, skipped {r["skipped"]}'
                + (f', already present {len(r["already"])}' if r['already'] else ''))
        if r['conflict']:
            cc = r['conflict']
            line += f'\n  CONFLICT at {cc["commit"]}: {cc.get("paths") or cc.get("why")}'
        print(line, flush=True)
    if '--dry-run' not in flags:
        for c, r in report['crates'].items():
            if not r['conflict']:
                synced[c] = target
        write_synced(synced)
    um = unmapped(monolith, max(ranges.values(), key=len))
    report['unmapped'] = {f: list(v) for f, v in um.items()}
    if um:
        print('unmapped (changed in the monolith, carried by no crate, not the umbrella\'s):')
        for f, (k, s) in sorted(um.items()):
            print(f'  {f}  [crate map: {k}; first at {s[:10]}]')
    if opts['--report']:
        json.dump(report, open(opts['--report'], 'w'), indent=1)
    return 1 if any(r['conflict'] for r in report['crates'].values()) else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
