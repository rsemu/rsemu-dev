"""The split model: which monolith files go to which crate, where they land,
which features each crate declares and how, and which sibling crates it needs.

Everything here is derived from the monolith checkout (`MONO`) at the commit
being split, plus the hand-written crate table below (docs/split/design.md
§1.2, as corrected by §10–§15). Python 3 standard library only.
"""

import collections
import json
import os
import re
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
SPLIT = os.path.abspath(os.environ.get('RSEMU_SPLIT') or os.path.join(HERE, '..', 'crates'))
MONO = os.path.abspath(os.environ.get('RSEMU_MONO') or os.path.join(SPLIT, 'mono'))

_map = {}
with open(os.path.join(MONO, 'scripts', 'split-cratemap.py'), encoding='utf-8') as _f:
    exec(compile(_f.read(), 'split-cratemap.py', 'exec'), _map)  # noqa: S102 - rsemu's own data file
crate_of_rel = _map['crate_of']

# ---------------------------------------------------------------------------
# The crate table, in topological order (§1.2). `root` is the unit whose file
# becomes `src/lib.rs`; `units` are the other modules at the crate root.
# A unit is `<ns>/<name>`, the monolith module `crate::<ns>::<name>` whose
# file is `src/<ns>/<name>.rs` and/or `src/<ns>/<name>/`.
# ---------------------------------------------------------------------------

CPUS = ['mos6502', 'w65c816', 'z80', 'sm83', 'spc700', 'mips', 'sh4a', 'xtensa', 'm68k',
        'riscv', 'x86', 'arm']

SPEC = collections.OrderedDict()


def crate(name, root=None, units=(), kind=None, desc=''):
    SPEC[name] = dict(root=root, units=list(units), kind=kind, desc=desc)


crate('float', root='float', desc='Soft floating point (IEEE 754 binary32/64, x87 extended) for the rsemu emulator\'s CPU cores')
crate('core', kind='core', desc='The rsemu emulator framework: address spaces, clocks, scheduler, wires, devices, snapshots, the machine-description language and the composable catalog')
crate('ir', root='ir', desc='The rsemu emulator\'s CPU-independent intermediate representation for translated guest code')
crate('jit', root='jit', desc='JIT backends (x86-64, AArch64, wasm) and the translation cache for the rsemu emulator')
crate('bus', root='bus/family', units=['bus/' + b for b in ('dsi', 'i2c', 'i8080', 'pci', 'spi', 'swi', 'uart', 'usb')] + ['dev/apb_bridge'],
      desc='Bus models (I2C, SPI, UART, PCI, USB, DSI, i8080, SWI, APB bridge) for the rsemu emulator')
crate('host', kind='host', units=['host/' + h for h in ('gdb', 'monitor', 'vnc', 'window', 'trace', 'listen', 'terminal', 'media', 'nvram')],
      desc='Host frontends for the rsemu emulator: gdb stub, monitor, VNC, native window, trace, PNG capture, media loaders')
_cpu_desc = {
    'mos6502': 'MOS 6502', 'w65c816': 'WDC 65C816', 'z80': 'Zilog Z80', 'sm83': 'Sharp SM83 (Game Boy)',
    'spc700': 'Sony SPC700', 'mips': 'MIPS', 'sh4a': 'SuperH SH-4A', 'xtensa': 'Xtensa LX6/LX7',
    'm68k': 'Motorola 68000 family', 'riscv': 'RISC-V', 'x86': 'x86 (16/32/64-bit)',
    'arm': 'ARM (A64, A-profile AArch32, v6-M/v7-M/v8-M)'}
for _c in CPUS:
    crate('cpu-' + _c, root='cpu/' + _c, desc=f'{_cpu_desc[_c]} CPU core for the rsemu emulator')
crate('usermode', root='usermode', desc='Linux user-mode emulation for the rsemu emulator')
crate('accel', root='accel', desc='KVM hardware acceleration for the rsemu emulator\'s x86 machines')
crate('fw-pcbios', root='fw', desc='A PC BIOS generated in Rust for the rsemu emulator\'s PC machines')
crate('dev-platform', root='dev/platform',
      units=['dev/' + u for u in ('riscv', 'arm', 'virtio', 'uart', 'dw_apb_i2c', 'watchdog', 'linuxboot', 'linux_printk', 'net')],
      desc='Platform devices for the rsemu emulator: RISC-V CLINT/PLIC, ARM GIC/PL011, virtio, 16550, Linux boot, networking')
crate('dev-storage', root='dev/storage',
      units=['dev/' + u for u in ('ata', 'ahci', 'nvme', 'scsi', 'wd33c93', 'ncr5380', 'ncr53c710', 'disc', 'sd', 'flash', 'psram', 'blk', 'dfuse')],
      desc='Storage devices for the rsemu emulator: ATA, AHCI, NVMe, SCSI, SD, NOR flash, PSRAM, disk images')
crate('dev-display', root='dev/display',
      units=['dev/' + u for u in ('lcd', 'sitronix', 'solomon', 'ilitek', 'ultrachip', 'sharp_memlcd', 'dsipanel')],
      desc='Display controllers and panels for the rsemu emulator')
crate('dev-periph', root='dev/periph',
      units=['dev/' + u for u in ('adp5587', 'ak77xx', 'axp192', 'bq2560x', 'bu21023', 'cst3xx', 'ft6x06', 'gt911', 'npm1300', 'pca9420',
                                  'rx8581', 'sgm7220', 'stc3115', 'thd89', 'camera', 'keypad', 'gm65', 'i2c_regfile', 'i2c_bridge')],
      desc='Small board peripherals for the rsemu emulator: PMICs, touch controllers, RTCs, cameras, keypads')
crate('dev-usb', root='dev/usb', desc='USB host and device controllers and USB devices for the rsemu emulator')
crate('dev-secure', root='dev/secure',
      units=['dev/' + u for u in ('atmel', 'infineon', 'tropic', 'ds28c36', 'st31', 'st25dv', 'st25r3916', 'st21nfc')],
      desc='Secure elements and NFC controllers for the rsemu emulator')
_fam = {
    'stm32': 'STM32 microcontrollers', 'rp2': 'Raspberry Pi RP2350', 'esp32': 'ESP32 and ESP32-S3',
    'k210': 'Kendryte K210', 'samd51': 'Microchip SAMD51', 'nrf52': 'Nordic nRF52', 'bcm2835': 'Broadcom BCM2835 (Raspberry Pi Zero)',
    'mac': 'Macintosh 128K/512K/Plus', 'gb': 'Game Boy', 'sms': 'Sega Master System', 'snes': 'Super Nintendo'}
for _d in ('stm32', 'rp2', 'esp32', 'k210', 'samd51', 'nrf52', 'bcm2835'):
    crate('dev-' + _d, root='dev/' + _d, desc=f'{_fam[_d]} peripherals and boards for the rsemu emulator')
crate('dev-rcar', kind='generated', units=['dev/rcar', 'dev/sgx', 'dev/navi'],
      desc='Renesas R-Car SoC, PowerVR SGX and the Alphard navigation board for the rsemu emulator')
crate('dev-pc', root='dev/pc', units=['dev/q35'], desc='IBM PC, PC/AT and Q35 chipsets and boards for the rsemu emulator')
crate('dev-amiga', kind='generated', units=['dev/amiga', 'dev/mos'], desc='Commodore Amiga chipset and boards for the rsemu emulator')
for _d in ('mac', 'gb', 'sms', 'snes'):
    crate('dev-' + _d, root='dev/' + _d, desc=f'{_fam[_d]} hardware and boards for the rsemu emulator')
crate('dev-nes', root='dev/nes', units=['dev/ppu', 'dev/apu', 'dev/cart'], desc='NES/Famicom hardware (PPU, APU, cartridges) and boards for the rsemu emulator')
crate('dev-apple', root='dev/apple', units=['dev/apple1', 'dev/wdc'], desc='Apple 1 and Ben Eater 6502 boards for the rsemu emulator')
crate('ffi', root='ffi', desc='C ABI for the rsemu emulator over a caller-provided machine catalog')

ORDER = list(SPEC)

# The order the first releases are merged in: ORDER, with the crates whose
# dev-dependencies reach further down moved after them (crates.io wants a
# dev-dependency published too): rsemu-host's tests boot Apple 1 and PC
# boards, rsemu-dev-nes's tests write PNGs with rsemu-host, and rsemu-ffi's
# tests compose the Apple, NES and PC families.
RELEASE_ORDER = [c for c in ORDER if c not in ('host', 'dev-nes', 'ffi')] + ['host', 'dev-nes', 'ffi']

# §1.2's dependency column, as corrected (§10.1, §12.3); also the boundary
# script's DEPS. Mandatory deps are the ones a crate's code uses without a
# feature; everything else is optional.
DEPS = {
    'float': [], 'core': [], 'ir': ['core'], 'jit': ['core', 'ir'], 'bus': ['core'], 'host': ['core'],
    'usermode': ['core'], 'accel': ['core', 'cpu-x86', 'float'], 'fw-pcbios': ['core'],
    'dev-platform': ['core', 'bus', 'cpu-riscv', 'cpu-arm', 'cpu-z80', 'dev-storage'],
    'dev-storage': ['core', 'bus'],
    'dev-display': ['core', 'bus', 'cpu-riscv'],
    'dev-periph': ['core', 'bus'],
    'dev-usb': ['core', 'bus', 'cpu-riscv', 'dev-platform', 'dev-storage'],
    'dev-secure': ['core', 'bus', 'cpu-arm'],
    'dev-stm32': ['core', 'bus', 'dev-storage', 'dev-periph', 'dev-display', 'cpu-arm', 'dev-usb', 'dev-secure', 'cpu-riscv'],
    'dev-rp2': ['core', 'bus', 'cpu-arm', 'dev-platform', 'dev-display', 'cpu-riscv', 'dev-storage', 'dev-secure', 'dev-usb'],
    'dev-esp32': ['core', 'bus', 'cpu-xtensa', 'float', 'dev-periph', 'dev-display', 'dev-storage', 'dev-usb'],
    'dev-k210': ['core', 'bus', 'dev-platform', 'dev-periph', 'cpu-riscv', 'dev-storage', 'dev-display'],
    'dev-samd51': ['core', 'bus', 'dev-storage', 'cpu-arm', 'dev-secure', 'dev-display'],
    'dev-nrf52': ['core', 'bus', 'cpu-arm'],
    'dev-bcm2835': ['core', 'bus', 'dev-storage', 'dev-periph', 'dev-platform', 'cpu-arm', 'dev-usb', 'dev-display'],
    'dev-rcar': ['core', 'bus', 'dev-storage', 'cpu-sh4a', 'cpu-arm', 'dev-periph', 'dev-platform'],
    'dev-pc': ['core', 'bus', 'dev-storage', 'fw-pcbios', 'cpu-x86', 'dev-usb', 'dev-platform'],
    'dev-amiga': ['core', 'bus', 'dev-storage', 'cpu-m68k'],
    'dev-mac': ['core', 'bus', 'dev-storage', 'cpu-m68k'],
    'dev-nes': ['core', 'cpu-mos6502'],
    'dev-snes': ['core', 'cpu-w65c816', 'cpu-spc700'],
    'dev-gb': ['core', 'cpu-sm83'],
    'dev-sms': ['core', 'cpu-z80'],
    'dev-apple': ['core', 'cpu-mos6502'],
    'ffi': ['core'],
}
for _c in CPUS:
    DEPS['cpu-' + _c] = ['core', 'float', 'ir', 'jit']

MANDATORY = {c: ({'core'} if c not in ('core', 'float') else set()) for c in SPEC}
MANDATORY['jit'] |= {'ir'}
for _c in ('dev-platform', 'dev-storage', 'dev-display', 'dev-periph', 'dev-usb', 'dev-secure', 'dev-stm32', 'dev-rp2',
           'dev-esp32', 'dev-k210', 'dev-samd51', 'dev-nrf52', 'dev-bcm2835', 'dev-rcar', 'dev-pc'):
    MANDATORY[_c] |= {'bus'}
MANDATORY['dev-snes'] |= {'cpu-w65c816', 'cpu-spc700'}
MANDATORY['dev-rp2'] |= {'cpu-arm', 'dev-platform', 'dev-display'}
MANDATORY['dev-esp32'] |= {'cpu-xtensa', 'float', 'dev-periph'}
MANDATORY['dev-k210'] |= {'dev-platform', 'dev-periph'}
MANDATORY['dev-samd51'] |= {'dev-storage'}
MANDATORY['dev-bcm2835'] |= {'dev-storage', 'dev-periph', 'dev-platform'}
MANDATORY['dev-rcar'] |= {'dev-storage'}
MANDATORY['dev-pc'] |= {'dev-storage'}
MANDATORY['dev-amiga'] |= {'dev-storage'}
MANDATORY['accel'] |= {'cpu-x86', 'float'}

# Features a crate's tests need from a dev-dependency (the monolith's tests
# ran with whatever the build had on).
DEV_FEATURES = {
    'usermode': {'cpu-arm': ['cpu-arm-a64', 'cpu-arm-aprofile'], 'cpu-riscv': ['cpu-riscv']},
    'accel': {'dev-platform': ['dev-uart-ns16550']},
    'host': {'dev-apple': ['machine-apple1'], 'dev-pc': ['machine-pc-at']},
    'dev-nes': {'host': ['display-png']},
    'ffi': {'dev-apple': ['machine-apple1'], 'dev-nes': ['machine-nes'],
            'dev-pc': ['machine-pc-at-smp', 'fw-pcbios']},
}

# Dev-dependencies a crate's tests need that the edge scan cannot see
# (the C ABI's tests reach boards by name, through the catalog).
EXTRA_DEV = {
    'ffi': ['dev-apple', 'dev-nes', 'dev-pc'],
}

# Test-only edges (§2.5 "keep as dev-dependencies"), from the edge scan.
EXTERNAL = {  # crate name in Cargo.toml -> (spec, rust ident)
    'purecrypto': None, 'fstool': None, 'pktkit': None, 'oxideav-png': None, 'minifb': None, 'oscall': None,
}


def pkg(c):
    return 'rsemu-' + c


def ident(c):
    return pkg(c).replace('-', '_')


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

def git_files():
    out = subprocess.run(['git', '-C', MONO, 'ls-files'], capture_output=True, text=True, check=True).stdout
    return out.split('\n')[:-1]


FILES = git_files()
SRC_FILES = [f for f in FILES if f.startswith('src/') and f.endswith('.rs')]


def unit_of_path(rel):
    """Which unit (`ns/name`) a src-relative path sits in, for the units of the
    crate table, plus the special core/host placements."""
    parts = rel.split('/')
    if len(parts) >= 2:
        return parts[0] + '/' + parts[1].removesuffix('.rs')
    return parts[0].removesuffix('.rs')


def assign():
    """Monolith src file -> crate. The crate map's answer, except that a
    test-only child module goes with the module that declares it."""
    out = {}
    for f in SRC_FILES:
        out[f] = crate_of_rel(f[4:])
    # tests.rs (and friends) under a parent in another crate: follow the parent.
    for f in SRC_FILES:
        d = os.path.dirname(f)
        base = os.path.basename(f)
        if base.startswith('tests') or base.endswith('tests.rs'):
            # The parent is d + '.rs' or d/mod.rs
            for p in (d + '.rs', d + '/mod.rs'):
                if p in out and out[p] != out[f] and out[f] != 'umbrella' and out[p] != 'umbrella':
                    out[f] = out[p]
    return out


ASSIGN = assign()

# A unit the monolith does not have at the commit being read (it came later),
# or whose files the crate map does not give the crate yet, is left out, so
# one table serves every commit a sync replays.
for _c, _s in SPEC.items():
    _s['units'] = [u for u in _s['units'] if any(k == _c and (f == f'src/{u}.rs' or f.startswith(f'src/{u}/'))
                                                 for f, k in ASSIGN.items())]


def files_of(c):
    return sorted(f for f, k in ASSIGN.items() if k == c)


def new_path(c, old):
    """Where a monolith file lands in crate `c`'s repository."""
    s = SPEC[c]
    if not old.startswith('src/'):
        return old
    rel = old[4:]
    if s['kind'] == 'core':
        if rel == 'core/mod.rs':
            return 'src/lib.rs'
        if rel.startswith('core/'):
            return 'src/' + rel[5:]
        return old  # machine/, host/, dev/medium keep their place
    if s['kind'] == 'host':
        if rel == 'host/display/png.rs':
            return 'src/display/png.rs'
        if rel.startswith('host/'):
            return 'src/' + rel[5:]
        raise ValueError(old)
    root = s['root']
    if root:
        if rel in (root + '/mod.rs', root + '.rs'):
            return 'src/lib.rs'
        if rel.startswith(root + '/'):
            return 'src/' + rel[len(root) + 1:]
    for u in s['units']:
        name = u.split('/')[1]
        if rel == u + '.rs':
            return f'src/{name}.rs'
        if rel.startswith(u + '/'):
            return f'src/{name}/' + rel[len(u) + 1:]
    raise ValueError(f'{c}: {old} is in no unit')


def old_module(old):
    """The monolith module path of a src file, as a list."""
    parts = old[4:].removesuffix('.rs').split('/')
    if parts[-1] in ('mod', 'lib'):
        parts = parts[:-1]
    return parts


def unit_module(c, old):
    """The monolith module path of the unit (or crate root) a file belongs to:
    the prefix that maps to a top-level item of the new crate."""
    s = SPEC[c]
    rel = old[4:]
    if s['kind'] == 'core':
        if rel.startswith('core/'):
            return ['core']
        if rel.startswith('machine/'):
            return ['machine']
        if rel.startswith('host/'):
            return ['host', rel.split('/')[1].removesuffix('.rs')]
        if rel.startswith('dev/'):
            return ['dev', rel.split('/')[1].removesuffix('.rs')]
    if s['kind'] == 'host':
        if rel.startswith('host/display/'):
            return ['host', 'display']
        return ['host', rel.split('/')[1].removesuffix('.rs')]
    root = s['root']
    if root and (rel in (root + '/mod.rs', root + '.rs') or rel.startswith(root + '/')):
        return root.split('/')
    for u in s['units']:
        if rel == u + '.rs' or rel.startswith(u + '/'):
            return u.split('/')
    raise ValueError(old)


def new_root_depth(c, old):
    """How deep the unit's module sits in the new crate (0 = crate root)."""
    s = SPEC[c]
    rel = old[4:]
    if s['kind'] == 'core':
        if rel.startswith('core/'):
            return 0
        if rel.startswith('machine/'):
            return 1
        return 2  # host::x, dev::medium
    if s['kind'] == 'host':
        return 1
    root = s['root']
    if root and (rel in (root + '/mod.rs', root + '.rs') or rel.startswith(root + '/')):
        return 0
    return 1


# ---------------------------------------------------------------------------
# Module declarations in the glue files: gates and doc blocks.
# ---------------------------------------------------------------------------

def decl_blocks(path):
    """Parse a glue file into {name: (block_text, cfg_text_or_None)} for every
    `pub mod name;` at the top level. The block is the attribute and doc run
    in front of the declaration, verbatim, plus the declaration."""
    text = open(os.path.join(MONO, path), encoding='utf-8').read()
    lines = text.split('\n')
    out = {}
    pending = []
    depth_paren = 0
    for ln in lines:
        s = ln.strip()
        if depth_paren > 0:
            pending.append(ln)
            depth_paren += ln.count('(') + ln.count('[') - ln.count(')') - ln.count(']')
            continue
        m = re.match(r'(pub(?:\([^)]*\))?\s+)?mod\s+(\w+)\s*;', s)
        if m:
            block = '\n'.join(pending + [ln])
            cfg = None
            # gather a cfg(...) from the pending attributes
            joined = '\n'.join(pending)
            cm = re.search(r'#\[cfg\(', joined)
            if cm:
                i = cm.end() - 1
                d = 0
                for j in range(i, len(joined)):
                    if joined[j] == '(':
                        d += 1
                    elif joined[j] == ')':
                        d -= 1
                        if d == 0:
                            cfg = joined[i + 1:j]
                            break
            out[m.group(2)] = (block, cfg)
            pending = []
            continue
        if s.startswith('///') or s.startswith('#['):
            pending.append(ln)
            if s.startswith('#['):
                depth_paren = ln.count('(') + ln.count('[') - ln.count(')') - ln.count(']')
            continue
        if s.startswith('//') and not s.startswith('//!'):
            pending.append(ln)
            continue
        pending = []
    return out


GLUE = {
    '': decl_blocks('src/lib.rs'),
    'dev': decl_blocks('src/dev/mod.rs'),
    'cpu': decl_blocks('src/cpu/mod.rs'),
    'bus': decl_blocks('src/bus/mod.rs'),
    'host': decl_blocks('src/host/mod.rs'),
}


def unit_gate(unit):
    """The cfg expression gating a unit (`dev/sd` -> 'feature = "dev-sd-card"')."""
    ns, name = unit.split('/') if '/' in unit else ('', unit)
    if ns in ('', ) or unit in ('float', 'ir', 'jit', 'usermode', 'accel', 'fw', 'ffi'):
        b = GLUE[''].get(unit)
        return b[1] if b else None
    b = GLUE[ns].get(name)
    if b is None:
        return None
    return b[1]


def unit_block(unit):
    ns, name = unit.split('/')
    return GLUE[ns][name][0]


def crate_gate(c):
    s = SPEC[c]
    if c == 'float':
        # The crate *is* the soft-float; its source must not even say the
        # word (a test reads it back), and nothing in it is optional.
        return None
    if s['root'] and s['kind'] is None:
        return unit_gate(s['root'])
    return None


# ---------------------------------------------------------------------------
# Features
# ---------------------------------------------------------------------------

META = json.loads(subprocess.run(['cargo', 'metadata', '--no-deps', '--format-version', '1',
                                  '--manifest-path', os.path.join(MONO, 'Cargo.toml')],
                                 capture_output=True, text=True, check=True).stdout)
FEATURES = META['packages'][0]['features']
UMBRELLA_FEATURES = {'default', 'full', 'demo', 'cli', 'wasm', 'ffi-umbrella'}

FEAT_RE = re.compile(r'feature\s*=\s*"([^"]+)"')


def strip_comments(src):
    out = re.sub(r'/\*.*?\*/', lambda m: re.sub(r'[^\n]', ' ', m.group(0)), src, flags=re.S)
    out = re.sub(r'//[^\n]*', '', out)
    return out


_refs_cache = {}


def features_in(path):
    if path not in _refs_cache:
        src = open(os.path.join(MONO, path), encoding='utf-8', errors='replace').read()
        _refs_cache[path] = set(FEAT_RE.findall(strip_comments(src)))
    return _refs_cache[path]


def referenced(c):
    out = set()
    for f in files_of(c):
        out |= features_in(f)
    return out


def _machines_owner():
    own = {}
    for f in SRC_FILES:
        if f.endswith('/machines.rs'):
            c = ASSIGN[f]
            for feat in features_in(f):
                if feat.startswith('machine-'):
                    own.setdefault(feat, collections.Counter())[c] += 1
    return {k: v.most_common(1)[0][0] for k, v in own.items()}


MACHINE_OWNER = _machines_owner()

OWNER_FIXED = {
    'std': None, 'trace': 'core', 'ram-wide': 'core', 'test-support': 'core', 'wasm-threads': 'core',
    'atomics': 'core', 'dev-medium': 'core', 'dev-fdt': 'core',
    'float': 'float', 'ir': 'ir', 'jit': 'jit', 'jit-x86': 'jit', 'jit-arm64': 'jit', 'jit-wasm': 'jit',
    'usermode': 'usermode', 'accel-kvm': 'accel', 'fw-pcbios': 'fw-pcbios', 'ffi': 'ffi',
    'gdb': 'host', 'vnc': 'host', 'window': 'host', 'monitor': 'host', 'display-png': 'host',
    'media-adf': 'host', 'media-kickstart': 'host',
    'net-pktkit': 'dev-platform', 'camera-png': 'dev-periph', 'dev-apb-bridge': 'bus',
    'dev-ne2000': 'dev-platform', 'dev-emmc': 'dev-storage',
    'dev-amiga-floppy': 'dev-amiga', 'dev-amiga-gayle': 'dev-amiga', 'dev-amiga-ide': 'dev-amiga',
    'dev-pc-ide': 'dev-pc', 'dev-pc-ide-pci': 'dev-pc', 'dev-pc-pci': 'dev-pc',
    'dev-arm-l2c310': 'dev-platform', 'dev-arm-mpcore': 'dev-platform',
    'dev-ata-atapi': 'dev-storage', 'dev-rp2350': 'dev-rp2', 'dev-k210': 'dev-k210', 'dev-mos8520': 'dev-amiga',
    'dev-st7272a': 'dev-display', 'dev-lcdc': 'dev-display', 'dev-stm32-ltdc': 'dev-stm32',
    'dev-dsi-panel': 'dev-display', 'dev-optiga': 'dev-secure', 'dev-tropic01': 'dev-secure',
    'dev-at24c': 'dev-secure', 'dev-atecc': 'dev-secure', 'dev-flash-cfi': 'dev-storage',
    'dev-flash-spinor': 'dev-storage', 'dev-psram-qspi': 'dev-storage', 'dev-sd-card': 'dev-storage',
    'dev-ata-disk': 'dev-storage', 'dev-keypad-matrix': 'dev-periph', 'dev-uart-ns16550': 'dev-platform',
    'dev-watchdog-pin': 'dev-platform', 'dev-ssd1306': 'dev-display', 'dev-ssd1322': 'dev-display',
    'dev-ssd16xx': 'dev-display', 'dev-st77xx': 'dev-display', 'dev-uc81xx': 'dev-display',
    'dev-ili9488': 'dev-display', 'dev-sharp-memlcd': 'dev-display',
}


def owner(f):
    if f in OWNER_FIXED:
        return OWNER_FIXED[f]
    if f in UMBRELLA_FEATURES:
        return 'umbrella'
    if f.startswith('machine-'):
        return MACHINE_OWNER.get(f, 'umbrella')
    if f.startswith('cpu-'):
        for cc in sorted(CPUS, key=len, reverse=True):
            if f == 'cpu-' + cc or f.startswith('cpu-' + cc + '-'):
                return 'cpu-' + cc
    if f.startswith('bus-'):
        return 'bus'
    if f.startswith('dev-stm32'):
        return 'dev-stm32'
    if f.startswith('dev-usb'):
        return 'dev-usb'
    # The module the feature gates in dev/mod.rs.
    hits = set()
    for name, (block, cfg) in GLUE['dev'].items():
        if cfg and f'"{f}"' in cfg:
            for cc, s in SPEC.items():
                if s['root'] == 'dev/' + name or 'dev/' + name in s['units']:
                    hits.add(cc)
    if len(hits) == 1:
        return hits.pop()
    # By references.
    cnt = collections.Counter()
    for p in SRC_FILES:
        if f in features_in(p):
            cnt[ASSIGN[p]] += 1
    if cnt:
        return cnt.most_common(1)[0][0]
    return 'umbrella'


OWNER = {f: owner(f) for f in FEATURES}


def closure(f, seen=None):
    seen = set() if seen is None else seen
    for item in FEATURES.get(f, []):
        if item.startswith('dep:') or '/' in item:
            continue
        if item not in seen:
            seen.add(item)
            closure(item, seen)
    return seen


def module_gate_features(c):
    """Features that gate a module declaration (or the crate) in crate `c`."""
    out = set()
    s = SPEC[c]
    units = list(s['units']) + ([s['root']] if s['root'] else [])
    for u in units:
        g = unit_gate(u)
        if g:
            out |= set(FEAT_RE.findall(g))
    if s['root']:
        for f in (s['root'] + '.rs', s['root'] + '/mod.rs'):
            if os.path.exists(os.path.join(MONO, 'src', f)):
                out |= features_in('src/' + f)
    return out


def external_deps(c):
    """External crates the crate's code names."""
    out = set()
    names = {'purecrypto': 'purecrypto', 'fstool': 'fstool', 'pktkit': 'pktkit', 'oxideav_png': 'oxideav-png',
             'minifb': 'minifb', 'oscall': 'oscall'}
    for f in files_of(c):
        src = strip_comments(open(os.path.join(MONO, f), encoding='utf-8', errors='replace').read())
        for k, v in names.items():
            if re.search(r'\b' + k + r'::', src):
                out.add(v)
    return out


EDGES = None


def edges():
    global EDGES
    if EDGES is None:
        head = subprocess.run(['git', '-C', MONO, 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
        p = os.path.join(HERE, '..', f'.edges-{head[:12]}.json')
        if not os.path.exists(p):
            out = subprocess.run(['python3', '-I', os.path.join(HERE, 'edges.py'), MONO],
                                 capture_output=True, text=True, check=True).stdout
            open(p, 'w').write(out)
        EDGES = json.load(open(p))['edges']
    return EDGES


def code_deps(c):
    out, test = set(), set()
    for k, v in edges().items():
        a, b = k.split('|')
        if a != c or b in ('umbrella', c):
            continue
        if v.get('code'):
            out.add(b)
        elif v.get('test'):
            test.add(b)
    return out, test
