# Durbin影子栈动态实验：执行步骤

日期：2026-11-26。目标实验机为原来的Linux x86-64 / i5-8265U、Wasmtime Python 50.0.1、Emscripten 6.0.10。以下命令均在Linux上的PolyBench仓库根目录执行，沿用MEDIUM、double、512 MiB、CPU 2。不要用Mac本机性能替代原机器结果。

仓库已包含动态计数工具和`DURBIN_HEAP_Z`编译开关，无需复制外部脚本或应用补丁。默认编译保持原来的局部数组，只有定义该宏才使用堆对照版本。

## 1. 更新分支并检查环境

```bash
git switch feat/gemm-remain-kernel
git pull --ff-only origin feat/gemm-remain-kernel
```

相关文件：

- [instrument_durbin_shadow.py](instrument_durbin_shadow.py)：对最终Wasm插桩。
- [run_durbin_shadow.py](run_durbin_shadow.py)：动态计数及同位宽完整输出比较。
- [durbin.c](../linear-algebra/solvers/durbin/durbin.c)：原始与堆对照模式。

需要Python 3.12及以上、Wasmtime Python 50.0.1和Emscripten自带Binaryen。所有命令统一使用`python3`，不依赖系统提供`python`别名。

先激活已安装Wasmtime的虚拟环境。以下以仓库根目录的`.venv-polybench`为例；如果已有环境位于其他目录，请将路径替换为实际位置：

```bash
source .venv-polybench/bin/activate
```

如果尚未创建环境，首次执行以下命令；已有可用环境时跳过这一组：

```bash
python3 -m venv .venv-polybench
source .venv-polybench/bin/activate
python3 -m pip install wasmtime==50.0.1
```

保持虚拟环境激活，并加载现有emsdk环境，然后检查：

```bash
emcc --version
python3 -c 'from importlib.metadata import version; print(version("wasmtime"))'
durbin_binaryen_root=$(em-config BINARYEN_ROOT)
"$durbin_binaryen_root/bin/wasm-dis" --version
"$durbin_binaryen_root/bin/wasm-as" --version
```

Wasmtime版本应输出`50.0.1`。如果出现`ModuleNotFoundError: No module named 'wasmtime'`，检查当前虚拟环境是否正确，使用该环境的`python3 -m pip`安装依赖。新开终端后，需要重新激活虚拟环境、加载emsdk环境并设置`durbin_binaryen_root`。

## 2. 保存现有未插桩基线

复用现有build中的MEDIUM原始模块和原生参考，不重新编译覆盖。下面的durbin-shadow目录用于本次新实验；若此前已存在产物，换一个新实验根目录，不覆盖历史记录。

```bash
mkdir -p build/durbin-shadow/baseline
mkdir -p build/durbin-shadow/instrumented
mkdir -p build/durbin-shadow/heap
mkdir -p build/durbin-shadow/results

cp -n build/durbin-remain-kernel-wasm32.wasm build/durbin-shadow/baseline/
cp -n build/durbin-remain-kernel-wasm64.wasm build/durbin-shadow/baseline/
cp -n build/libdurbin-remain-kernel.so build/durbin-shadow/baseline/

sha256sum build/durbin-shadow/baseline/*.wasm
```

原实验两侧哈希为：

```text
wasm32 ad019ccafe394638d4cc01542f9edc4c1483f6024f6fbc95d97ad688197b9a89
wasm64 4da0cbe864a37363a267b3af8c333e23979e9b4ca4bf0f30672817161674ce68
```

哈希不同的构建仍可由工具分析，但应保存为新基线，不能自动套用旧汇编的函数地址和指令清单；新基线先检查配置及完整输出。

## 3. 在最终Wasm上插桩

这一步不修改durbin.c，也不重新运行emcc。脚本读取原始bench_run导出和栈访问器，识别固定栈帧，重写核内f64.load/store、memory.copy、SP读写和循环。新增计数器为Wasm globals，不为每次访存调用Python。

```bash
for bits in 32 64; do
  python3 utilities/instrument_durbin_shadow.py \
    "build/durbin-shadow/baseline/durbin-remain-kernel-wasm${bits}.wasm" \
    "build/durbin-shadow/instrumented/durbin-remain-kernel-wasm${bits}.wasm" \
    --wasm-dis "$durbin_binaryen_root/bin/wasm-dis" \
    --wasm-as "$durbin_binaryen_root/bin/wasm-as" || break
done
```

每侧生成.wasm、.wat和.json。JSON记录输入/输出哈希、SP类型、栈帧字节数、原访存表达式和计数字段。工具是针对当前Durbin的单固定帧实现；遇到Wasm调用函数等不支持的结构会失败，不静默漏计。输出已存在时拒绝覆盖。

计数只覆盖核函数，初始化和新增辅助函数自身不纳入计数。普通访存通过其有效地址与[入口SP−帧大小,入口SP)求交分类；memory.copy分别计算源、目标与这段栈空间的交集。仅成功、无trap、无地址环绕的执行纳入结果。

## 4. 执行动态计数和完整输出校验

```bash
python3 utilities/run_durbin_shadow.py \
  --repo-root . \
  --baseline-dir build/durbin-shadow/baseline \
  --instrumented-dir build/durbin-shadow/instrumented \
  --runs 3 --cpu 2 \
  --json build/durbin-shadow/results/semantic-counts.json
```

这个新脚本加载同位宽原模块和插桩模块，每次重新初始化，逐元素精确比较有限输出，检查跨位宽结果、SP恢复、理论计数及重复执行一致性。它复用现有运行器的加载和校验函数，但不采样时间、不采集PMU。

MEDIUM应看到以下两侧相同的结果：

| 字段 | 每次调用的预期 |
| --- | ---: |
| peak_frame_bytes | 3200 |
| sp_gets | 1 |
| sp_sets | 2（下调、恢复） |
| stack_stores | 79800 |
| stack_write_bytes | 638400 |
| stack_loads / stack_read_bytes | 0 / 0 |
| copy_calls | 399 |
| copy_stack_read_bytes | 638400 |
| copy_stack_write_bytes | 0 |
| loop_0 / loop_1 / loop_2 | 39800 / 39800 / 399 |

stack_loads=0表示原Wasm没有用普通f64.load读取z；实际读取已由memory.copy完成，不能据此说没有栈读取。loop_0/1是每次处理两个元素的求和/写z循环，另有奇数尾部处理；2×39800+200=79800。loop_2是外层k循环。

sp_entry/sp_low/sp_exit的绝对偏移在32/64间可能不同；比较帧深、恢复情况和访问量，不要求两侧绝对地址相同。以上值已在本机的原始实验模块上验证，仍需在Linux记录本次结果。计数是Wasm语义操作/逻辑字节，不是x86退休访存指令数。

## 5. 采集原始版本性能

使用baseline目录，不能使用instrumented目录。先做三个独立进程轮次的普通计时和PMU计数；两种采集分别解释。

```bash
for round in 1 2 3; do
  python3 utilities/run_wasmtime.py \
    --benchmark durbin --bits both --cpu 2 \
    --warmups 5 --samples 31 --profile none \
    --build-dir build/durbin-shadow/baseline \
    --native-dir build/durbin-shadow/baseline \
    --json "build/durbin-shadow/results/baseline-time-${round}.json" || break

  python3 utilities/run_wasmtime.py \
    --benchmark durbin --bits both --cpu 2 \
    --warmups 5 --samples 31 --profile counters \
    --events cycles,instructions,branches,branch-misses \
    --build-dir build/durbin-shadow/baseline \
    --native-dir build/durbin-shadow/baseline \
    --json "build/durbin-shadow/results/baseline-pmu-${round}.json" || break
done
```

保持CPU 2的SMT兄弟线程空闲、供电和频率策略一致；记录各轮中位数/IQR，不只选最快一轮。

已有同哈希all-profiles-v1可以继续使用。需要新采样时，使用未插桩版本：

```bash
python3 utilities/collect_wasmtime_profiles.py \
  --benchmark durbin --bits both --mode sample --cpu 2 \
  --build-dir build/durbin-shadow/baseline \
  --native-dir build/durbin-shadow/baseline \
  --baseline-results build/durbin-shadow/results/baseline-time-1.json \
  --target-kernel-seconds 10 \
  --output-dir build/durbin-shadow/baseline-profiles
```

输出目录必须不存在。这是全进程采样；解释时筛选bench_run及复制调用路径，不能把初始化中的复制样本混入计算核。原计数范围仍包含宿主调用/时钟/PMU控制边界，绝对指令数不等同于纯Wasm内核。

## 6. 检查已集成的堆对照模式

`linear-algebra/solvers/durbin/durbin.c`已经集成以下编译开关，不需要再执行`git apply`：

```c
#ifdef DURBIN_HEAP_Z
 DATA_TYPE *z = durbin_heap_z;
#else
 DATA_TYPE z[N];
#endif
```

定义DURBIN_HEAP_Z时：

1. 使用静态指针durbin_heap_z。
2. bench_init在r/y分配完成后首次分配N个元素，每次不额外清零z，因为原算法在读取前写入全部需要的z元素。
3. bench_free释放并清空指针。

循环和数值计算保持不变。原baseline二进制也不变。该开关仅在POLYBENCH_REMAIN_KERNEL模式下允许开启。原生参考继续用原始构建，不需跟着切换到堆模式。

## 7. 编译两种位宽的堆版本

```bash
durbin_exports='["_bench_init","_bench_run","_bench_checksum","_bench_free","_bench_abi_version","_bench_pointer_bits","_bench_output_count","_bench_output_type","_bench_output_rank","_bench_output_region","_bench_output_dim","_bench_output_stride","_bench_output_offset","_bench_param_count","_bench_param"]'

for bits in 32 64; do
  emcc -m${bits} -O3 -ffp-contract=off \
    -DMEDIUM_DATASET -DDATA_TYPE_IS_DOUBLE \
    -DPOLYBENCH_REMAIN_KERNEL -DDURBIN_HEAP_Z \
    -Iutilities -Ilinear-algebra/solvers/durbin \
    linear-algebra/solvers/durbin/durbin.c \
    --no-entry -sSTANDALONE_WASM=1 \
    -sINITIAL_MEMORY=536870912 -sALLOW_MEMORY_GROWTH=0 \
    -sABORTING_MALLOC=0 -sASSERTIONS=0 -sFILESYSTEM=0 \
    "-sEXPORTED_FUNCTIONS=$durbin_exports" \
    -o "build/durbin-shadow/heap/durbin-remain-kernel-wasm${bits}.wasm" || break
done
```

不链接polybench.c，不定义POLYBENCH_TIME。无需重新编译原生参考，使用原版独立构建的baseline原生库验证堆变体的结果。

## 8. 测量堆变体并导出汇编

```bash
for round in 1 2 3; do
  python3 utilities/run_wasmtime.py \
    --benchmark durbin --bits both --cpu 2 \
    --warmups 5 --samples 31 --profile none \
    --build-dir build/durbin-shadow/heap \
    --native-dir build/durbin-shadow/baseline \
    --json "build/durbin-shadow/results/heap-time-${round}.json" || break

  python3 utilities/run_wasmtime.py \
    --benchmark durbin --bits both --cpu 2 \
    --warmups 5 --samples 31 --profile counters \
    --events cycles,instructions,branches,branch-misses \
    --build-dir build/durbin-shadow/heap \
    --native-dir build/durbin-shadow/baseline \
    --json "build/durbin-shadow/results/heap-pmu-${round}.json" || break
done

python3 utilities/collect_wasmtime_profiles.py \
  --benchmark durbin --bits both --mode assembly --cpu 2 \
  --build-dir build/durbin-shadow/heap \
  --native-dir build/durbin-shadow/baseline \
  --output-dir build/durbin-shadow/heap-assembly
```

两轮组都预热；若观察到较小的时间变化，再交错原版/堆版组的执行次序，排除温度/频率漂移。堆变体用原有4096字节对齐分配，其绝对地址和栈对象不同；这是对象放置和地址来源对照，不能仅凭它变快就认定全部收益来自影子栈。需检查新汇编是否改变别名判断、循环结构或memory.copy。

## 9. 按问题查看结果

1. semantic-counts.json：两侧每次调用的z数据量和栈深是否相同？
2. baseline-pmu-*.json：额外instructions/cycles/branches是否在各轮稳定？
3. 原始full.asm/annotated.asm：把求和循环、z更新循环、memory.copy调用前检查及运行时体分开分析。求和循环只访问堆上的r/y，可作为内部对照。
4. baseline和heap的PMU/时间：比较每个位宽自身的变化，以及T64/T32、I64/I32的变化；profiling时间与普通时间分列。
5. heap-assembly：确认去掉z局部栈对象后，还保留了哪些访问保护和地址计算；未插桩原始代码的动态指令预测应使用原始汇编，而不是插桩模块汇编。

现有原始汇编中的memory.copy前，wasm64较wasm32多两条地址加法溢出检查分支。本批399次复制对应预测额外798个分支；原PMU分支中位数差为152496−151698=798。新实验应核对这一关系；它不等于解释了全部退休指令和耗时增量。

在完成基本块路径核对前，循环条数×循环次数只作为区域模型，尤其不能把不连续区域、尾部、末轮省略回边或运行时复制体随意合并。采样周期份额也不是该区域独占的延迟成本。

## 工具范围与验证

需要Python 3.12及以上、Wasmtime Python 50.0.1和Emscripten 6.0.10自带的Binaryen。动态工具针对MEDIUM/double的当前单固定帧Durbin输出验证，不作为通用Wasm别名分析器。

计数器位于新增Wasm globals；这会改变JIT代码和VMContext布局，所以插桩模块不用于性能测量。入口/出口SP经包装函数记录；kernel内部原有SP读取和写入单独计数。普通f64访问记录尝试次数，结果仅接受完整成功且输出校验通过的执行；bulk-copy记录逻辑字节，不能当成原生退休访存指令数。

发布前已用原实验MEDIUM模块验证双位宽插桩输出、每次重置后计数一致性，以及堆变体输出。验证不代替目标Linux机器上的PMU和计时实验。新构建的循环展开/复制方式改变时，工具可能明确失败；先检查WAT及manifest，不改理论断言以掩盖不匹配。
