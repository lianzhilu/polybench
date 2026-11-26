#!/usr/bin/env python3
"""Validate instrumented Durbin against original modules; collect semantic counts, no timing."""
import argparse
import importlib.util
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import sys
from types import SimpleNamespace


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--repo-root',type=Path,default=Path('.'))
    p.add_argument('--baseline-dir',type=Path,required=True)
    p.add_argument('--instrumented-dir',type=Path,required=True)
    p.add_argument('--runs',type=int,default=3)
    p.add_argument('--cpu',type=int)
    p.add_argument('--json',type=Path,required=True)
    a=p.parse_args()
    if a.runs<1:p.error('--runs must be positive')
    if a.json.exists():p.error('Output JSON already exists')
    if a.cpu is not None:
        if not hasattr(os,'sched_setaffinity'):p.error('--cpu requires Linux affinity support')
        os.sched_setaffinity(0,{a.cpu})
    runner=a.repo_root/'utilities/run_wasmtime.py'
    sys.dont_write_bytecode=True
    spec=importlib.util.spec_from_file_location('polybench_runner',runner)
    api=importlib.util.module_from_spec(spec);spec.loader.exec_module(api)
    config=api.wasmtime.Config();config.wasm_memory64=True
    config.strategy='cranelift';config.cranelift_opt_level='speed'
    engine=api.wasmtime.Engine(config)
    strict=SimpleNamespace(rtol=0.0,atol=0.0,allow_nonfinite=False)
    cross=SimpleNamespace(rtol=None,atol=None,allow_nonfinite=False)
    results=[];reference32=None
    for bits in [32,64]:
        filename=f'durbin-remain-kernel-wasm{bits}.wasm'
        original=api.WasmBenchmark(engine,a.baseline_dir/filename,bits)
        instrumented=api.WasmBenchmark(engine,a.instrumented_dir/filename,bits)
        manifest=json.loads((a.instrumented_dir/filename).with_suffix('.json').read_text())
        if original.sha256!=manifest['input_sha256'] or instrumented.sha256!=manifest['output_sha256']:
            raise ValueError('Module hash does not match instrumentation manifest')
        records=[]
        try:
            for run in range(a.runs):
                original.init();original.run();desc=api.metadata(original)
                expected=api.snapshot(original,desc)
                instrumented.init()
                if api.metadata(instrumented)!=desc:raise ValueError('Metadata mismatch')
                instrumented.run();actual=api.snapshot(instrumented,desc)
                api.compare(actual,expected,desc,strict,f'wasm{bits} instrumented/original')
                if reference32 is not None:api.compare(actual,reference32,desc,cross,'wasm64/32')
                counts={f:instrumented.exports['ss_'+f].value(instrumented.store) for f in manifest['fields']}
                counts['peak_frame_bytes']=counts['sp_entry']-counts['sp_low']
                n=desc['params'][0];elements=n*(n-1)//2;logical_bytes=elements*8
                assert desc['outputs']==[{'type':1,'shape':[n],'strides':[8],'region':0}],desc
                checks={
                    'sp_restored':counts['sp_exit']==counts['sp_entry'],
                    'fixed_frame':counts['peak_frame_bytes']==manifest['frame_bytes'],
                    'z_store_elements':counts['stack_stores']==elements,
                    'z_store_bytes':counts['stack_write_bytes']==logical_bytes,
                    'z_read_bytes':counts['stack_read_bytes']+counts['copy_stack_read_bytes']==logical_bytes,
                    'copy_calls':counts['copy_calls']==n-1,
                    'copy_total_bytes':counts['copy_bytes']==logical_bytes,
                    'copy_destination_not_stack':counts['copy_stack_write_bytes']==0,
                }
                if not all(checks.values()):raise ValueError(f'Count checks failed: {checks}; {counts}')
                records.append({'run':run,'counts':counts,'checks':checks})
                if bits==32:reference32=actual
            if any(r['counts']!=records[0]['counts'] for r in records[1:]):
                raise ValueError('Counts changed across reset runs')
            results.append({'bits':bits,'status':'PASS','params':desc['params'],
                'original_sha256':original.sha256,'instrumented_sha256':instrumented.sha256,
                'same_width_output_comparison':'exact finite element values',
                'records':records})
            print(f'wasm{bits}: PASS; '+json.dumps(records[0]['counts']))
        finally:
            original.free();instrumented.free()
    report={'scope':'Dynamic Wasm semantic counts only; no timing or PMU data',
            'wasmtime_python':version('wasmtime'),'machine':platform.machine(),
            'cross_width_validation':'PASS, runner default float64 tolerance',
            'results':results}
    a.json.parent.mkdir(parents=True,exist_ok=True)
    with a.json.open('x') as f:f.write(json.dumps(report,indent=2)+'\n')


if __name__=='__main__':main()
