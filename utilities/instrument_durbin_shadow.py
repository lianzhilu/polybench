#!/usr/bin/env python3
"""Count final-Wasm Durbin stack accesses. No performance measurements."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile


def parse(text):
    # Binaryen wasm-dis output: folded expressions, quoted data, no comments.
    tokens = re.findall(r'"(?:\\.|[^"\\])*"|[()]|[^\s()]+', text)
    stack = [[]]
    for token in tokens:
        if token == '(':
            node = []; stack[-1].append(node); stack.append(node)
        elif token == ')':
            if len(stack) == 1: raise ValueError('Unmatched parenthesis')
            stack.pop()
        else: stack[-1].append(token)
    if len(stack) != 1 or len(stack[0]) != 1: raise ValueError('Invalid module')
    return stack[0][0]


def emit(node):
    return '(' + ' '.join(map(emit, node)) + ')' if isinstance(node, list) else node


def walk(node):
    if isinstance(node, list):
        yield node
        for child in node: yield from walk(child)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('input', type=Path)
    p.add_argument('output', type=Path)
    p.add_argument('--wasm-dis', default='wasm-dis')
    p.add_argument('--wasm-as', default='wasm-as')
    a = p.parse_args()
    outputs = [a.output, a.output.with_suffix('.wat'), a.output.with_suffix('.json')]
    if any(x.exists() for x in outputs): p.error('Output already exists; select a new output path')
    a.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temp:
        original_wat = Path(temp)/'input.wat'
        subprocess.run([a.wasm_dis, str(a.input), '-o', str(original_wat)], check=True)
        module = parse(original_wat.read_text())
    funcs = {n[1]: n for n in module if isinstance(n, list) and n[0] == 'func'}
    exports = {json.loads(n[1]): n for n in module if isinstance(n, list) and n[0] == 'export'}
    entry = funcs[exports['bench_run'][2][1]]
    getter = funcs[exports['emscripten_stack_get_current'][2][1]]
    gets = [n for n in walk(getter) if n[0] == 'global.get']
    if len(gets) != 1: raise ValueError('Cannot identify the linear stack global')
    sp = gets[0][1]
    glob = next(n for n in module if isinstance(n, list) and n[:2] == ['global', sp])
    ptr = glob[2][1]
    if ptr not in ('i32', 'i64'): raise ValueError('Unsupported stack pointer type')
    frames = [n for n in walk(entry) if n[0] == ptr+'.sub' and n[1] == ['global.get', sp]
              and isinstance(n[2], list) and n[2][0] == ptr+'.const']
    if len(frames) != 1: raise ValueError('Requires the original Durbin single fixed stack frame')
    frame = int(frames[0][2][1])
    if any(n[0] in ('call', 'call_indirect', 'return_call', 'return_call_indirect') for n in walk(entry)):
        raise ValueError('Wasm callees are not instrumented by this targeted tool')
    if any(isinstance(n[1], str) and n[1].startswith('$__ss_') for n in module
           if isinstance(n,list) and len(n)>1): raise ValueError('Reserved name collision')
    fields = ['sp_entry', 'sp_low', 'sp_exit', 'sp_gets', 'sp_sets',
              'scalar_f64_loads', 'scalar_f64_stores', 'stack_loads', 'stack_stores',
              'stack_read_bytes', 'stack_write_bytes', 'copy_calls', 'copy_bytes',
              'copy_stack_read_bytes', 'copy_stack_write_bytes']
    loop_names = []
    sites = []
    def name(s): return '$__ss_'+s
    def get(s): return f'(global.get {name(s)})'
    def bump(s, value='(i64.const 1)'):
        return f'(global.set {name(s)} (i64.add {get(s)} {value}))'
    def wide(expr): return f'(i64.extend_i32_u {expr})' if ptr == 'i32' else expr
    def expr(text): return parse(text)
    def rewrite(node):
        if not isinstance(node,list): return node
        op = node[0]
        if op == 'global.get' and node[1] == sp:
            return ['call', '$__ss_get']
        if op == 'global.set' and node[1] == sp:
            return ['global.set', sp, ['call', '$__ss_set', rewrite(node[2])]]
        if op == 'memory.copy':
            sites.append({'kind':op,'original':emit(node)})
            return ['call', '$__ss_copy']+[rewrite(x) for x in node[1:]]
        result = [rewrite(x) for x in node]
        if op in ('f64.load', 'f64.store'):
            index = next(i for i,x in enumerate(node[1:],1) if isinstance(x,list))
            offset = next((int(x.split('=')[1],0) for x in node[1:index]
                           if isinstance(x,str) and x.startswith('offset=')),0)
            kind = 'load' if op.endswith('load') else 'store'
            sites.append({'kind':op,'original':emit(node)})
            result[index] = ['call', '$__ss_'+kind, result[index], ['i64.const',str(offset)]]
        if op == 'loop':
            field = f'loop_{len(loop_names)}'; loop_names.append(field); fields.append(field)
            # Original Durbin loops have no block parameters or result annotations.
            if not isinstance(result[1],str): raise ValueError('Unnamed/typed loop unsupported')
            result.insert(2,expr(bump(field)))
        return result
    changed = rewrite(entry)
    module[module.index(entry)] = changed
    # All helpers are added after the original functions; they do not alter its SP.
    helper = f'''(module
      (func $__ss_get (result {ptr}) {bump('sp_gets')} (global.get {sp}))
      (func $__ss_set (param $v {ptr}) (result {ptr})
        {bump('sp_sets')}
        (if (i64.lt_u {wide('(local.get $v)')} {get('sp_low')})
          (then (global.set {name('sp_low')} {wide('(local.get $v)')})))
        (local.get $v))
      (func $__ss_overlap (param $a i64) (param $n i64) (result i64)
        (local $lo i64) (local $hi i64)
        (local.set $lo (if (result i64)
          (i64.gt_u (local.get $a) (i64.sub {get('sp_entry')} (i64.const {frame})))
          (then (local.get $a)) (else (i64.sub {get('sp_entry')} (i64.const {frame})))))
        (local.set $hi (if (result i64)
          (i64.lt_u (i64.add (local.get $a) (local.get $n)) {get('sp_entry')})
          (then (i64.add (local.get $a) (local.get $n))) (else {get('sp_entry')})))
        (if (result i64) (i64.gt_u (local.get $hi) (local.get $lo))
          (then (i64.sub (local.get $hi) (local.get $lo))) (else (i64.const 0))))
    )'''
    helpers = parse(helper)[1:]
    for kind in ('load','store'):
        read = kind == 'load'
        count = 'stack_loads' if read else 'stack_stores'
        bytefield = 'stack_read_bytes' if read else 'stack_write_bytes'
        helpers.append(expr(f'''(func $__ss_{kind} (param $a {ptr}) (param $off i64) (result {ptr})
          (local $n i64) {bump('scalar_f64_'+kind+'s')}
          (local.set $n (call $__ss_overlap
            (i64.add {wide('(local.get $a)')} (local.get $off)) (i64.const 8)))
          (if (i64.ne (local.get $n) (i64.const 0))
            (then {bump(count)} {bump(bytefield,'(local.get $n)')}))
          (local.get $a))'''))
    helpers.append(expr(f'''(func $__ss_copy
      (param $dst {ptr}) (param $src {ptr}) (param $n {ptr})
      {bump('copy_calls')} {bump('copy_bytes',wide('(local.get $n)'))}
      {bump('copy_stack_read_bytes',f"(call $__ss_overlap {wide('(local.get $src)')} {wide('(local.get $n)')})")}
      {bump('copy_stack_write_bytes',f"(call $__ss_overlap {wide('(local.get $dst)')} {wide('(local.get $n)')})")}
      (memory.copy (local.get $dst) (local.get $src) (local.get $n)))'''))
    reset = ' '.join(f'(global.set {name(f)} (i64.const 0))' for f in fields)
    helpers.append(expr(f'''(func $__ss_run
      {reset}
      (global.set {name('sp_entry')} {wide(f'(global.get {sp})')})
      (global.set {name('sp_low')} {get('sp_entry')})
      (call {entry[1]})
      (global.set {name('sp_exit')} {wide(f'(global.get {sp})')}))'''))
    exports['bench_run'][2][1] = '$__ss_run'
    for field in fields:
        module.append(expr(f'(global {name(field)} (mut i64) (i64.const 0))'))
        module.append(expr(f'(export "ss_{field}" (global {name(field)}))'))
    module.extend(helpers)
    a.output.with_suffix('.wat').write_text(emit(module)+'\n')
    subprocess.run([a.wasm_as,str(a.output.with_suffix('.wat')),'--all-features','-o',str(a.output)],check=True)
    manifest = {'input_sha256':digest(a.input),'output_sha256':digest(a.output),
                'input_name':a.input.name,'pointer_bits':32 if ptr=='i32' else 64,
                'frame_bytes':frame,'fields':fields,'sites':sites,'loops':loop_names,
                'scope':'Original optimized Durbin kernel only; final-Wasm scalar f64 access attempts and bulk-copy logical bytes; successful executions only. Not native instruction counts or timing.',
                'limits':'Targeted single-frame kernel, no Wasm callees, no wrapped/out-of-bounds addresses, memory0; fails on unsupported structure.'}
    a.output.with_suffix('.json').write_text(json.dumps(manifest,indent=2)+'\n')
    print(f'{a.output}: frame={frame}, pointer={ptr}, sites={len(sites)}, loops={len(loop_names)}')


if __name__ == '__main__': main()
