# RVV 求解、OpenBLAS 与 OpenMP 测试

## 复算板测结果

在仓库根目录用 Python 3.10 或更高版本运行以下命令。

```bash
python3 -B Benchtest/contributions/verify.py
```

用 `--case` 选择一组数据。

| 参数 | 测试内容 | 输入 |
|---|---|---|
| `native-stack` | Jupiter 原生，8 种配置、24 个区组 | [逐次计时](data/performance/native-stack/runs.csv) · [配对结果](data/performance/native-stack/comparisons.csv) |
| `native` | Jupiter 原生，业务基线、联合基础库和两种前向实现 | [原生记录](results/native/) |
| `qemu-r7` | 普通版和优化版 QEMU 下的客体应用 | [系统模拟记录](results/qemu-r7/) |
| `qemu-wide-short` | 优化版 QEMU 上重放 78 种前向块 | [重放记录](results/qemu-wide-short/) |

`native-stack` 每组的 `round=-1` 为预热。每个区组取三次正式耗时的中位数，按 `100 × (1 − 优化耗时 / 基线耗时)` 计算降幅，再取 24 个降幅的中位数。两种运行顺序各占 12 个区组，按顺序分层重抽样 10,000 次，计算 95% 区间。区间和两种顺序的中位数同为正时标作改善，同为负时标作退化，其余标作未分辨。

[复算程序](native_stack.py) 还会核对 4,096 个网格点的最终温度场摘要。各项耗时列取每种配置 72 次正式运行的中位数，单位为毫秒。

## 构建求解内核

RV64 Linux 使用 Clang 21、GCC 和 GNU patch。先按[构建说明](../../README.md)生成 `combined` 配置的 OpenBLAS，然后执行以下命令。`--out` 指向新目录。

```bash
out="$PWD/build-rvv"
blas="$PWD/源码与构建脚本/build/install/blas/combined/lib/libopenblas.so.0"
python3 -B Benchtest/contributions/build.py --out "$out" --stage-caller both
```

在 x86_64 Linux 上交叉编译时加 `--target riscv-cross`，使用 `riscv64-linux-gnu-gcc` 和目标系统头文件。下列可执行文件在支持 RVV 1.0、VLEN 256 位的 RISC-V Linux 上运行。

```bash
export OPENBLAS_NUM_THREADS=1
lib=libopenblas-front-update.so.1
"$out/check-wide" "$blas" "$out/wide/$lib" 32
"$out/replay-short" B "$blas" "$out/m4/$lib"
"$out/replay-short" C "$blas" "$out/wide/$lib"
"$out/check-backward" 256 "$blas" "$out/small/$lib" "$out/expanded/$lib" \
    "$out/small-vector/$lib" "$out/both/$lib" check
```

`check-wide` 的末项为向量寄存器字节数，`check-backward` 的首项为位数。前向测试还使用库内符号 `dtrsv_NLU` 和 `dgemv_n`。

| 库目录 | 前向求解 | 后向求解 |
|---|---|---|
| `m4` | [单组 m4](data/performance/m4/PROTOCOL.md) | 原有 BLAS 调用 |
| `wide` | [按行数选择 m4 或 m8](data/performance/wide/PROTOCOL.md) | 原有 BLAS 调用 |
| `small` | 宽块 | 2–8 行、最多 64 列，末行标量计算 |
| `expanded` | 宽块 | 扩大覆盖范围，原小块保留标量末行 |
| `small-vector` | 宽块 | 原小块的末行并入向量 |
| `both` | 宽块 | 扩大覆盖范围并向量化末行 |

[后向内核](../../源码与构建脚本/contributions/front/backward.c) 处理 2–32 行、1–80 列且面积至多 2,048 的矩形块。按列执行 `vfnmsac.vf`，整段写回后从最后一行开始求解上三角系统。其他尺寸沿用 DGEMV 和 DTRSV。[数值测试](tests/check-backward.c) 逐位比较输出和浮点异常标志，覆盖五种舍入模式。

`--stage-caller both` 将[前向调用](../../源码与构建脚本/patches/contributions/performance/01-front-caller.patch)和[后向调用](../../源码与构建脚本/patches/contributions/performance/03-backward-caller.patch)依次应用到 `$out/strumpack-source`。用该目录作为 STRUMPACK 的 CMake 源目录，在原构建参数中加入脚本打印的 `-DRVV_FRONT_COMPANION=...`，运行时把所选库目录加入 `LD_LIBRARY_PATH`。仅接入前向时可选 `--stage-caller m4` 或 `--stage-caller wide`。

[按需取号的 RV64 LLVM IR 差异](../../源码与构建脚本/patches/contributions/performance/04-thread-id-rv64-ir.diff) 列出 Clang 21 生成的四个函数。两处任务分支在创建任务时查询线程号，另外两处在任务深度为零时查询。上面的构建命令处理 RVV 内核和 STRUMPACK 调用点，按需取号的计时见[原生对照表](data/performance/native-stack/comparisons.csv)。

## OpenBLAS 和 OpenMP 补丁

[上游记录](upstream.json) 按仓库列出 PR、评审和合入提交。[OpenBLAS 补丁](../../源码与构建脚本/patches/contributions/openblas/) 中，`OpenBLAS-6376.patch` 至 `OpenBLAS-6381.patch` 分别对应下列问题。

| PR | 修复内容 |
|---|---|
| [6376](https://github.com/OpenMathLib/OpenBLAS/pull/6376) | 多个元素并列时返回最早出现的下标 |
| [6377](https://github.com/OpenMathLib/OpenBLAS/pull/6377) | 实数 NRM2 缩放因子为零时保留 NaN |
| [6378](https://github.com/OpenMathLib/OpenBLAS/pull/6378) | 最值下标归约的初值覆盖完整输入范围 |
| [6379](https://github.com/OpenMathLib/OpenBLAS/pull/6379) | NRM2 接近溢出时恢复可表示的有限结果 |
| [6380](https://github.com/OpenMathLib/OpenBLAS/pull/6380) | ZVL256B 最值下标内核保留大步长 |
| [6381](https://github.com/OpenMathLib/OpenBLAS/pull/6381) | 实数 RVV NRM2 使用全宽步长与偏移量 |

六份补丁分别以 [OpenBLAS 4480e121](https://github.com/OpenMathLib/OpenBLAS/tree/4480e121f16b6a652cc76924addeceffb6006ba0) 为基线。`reference/4480e121` 保存补丁涉及的原文件。LLVM OpenMP [237081](https://github.com/llvm/llvm-project/pull/237081) 将票据锁尝试加锁路径对 `now_serving` 的读取改为 acquire，与解锁时的 release 配对。

```bash
src=源码与构建脚本
for file in "$src"/patches/contributions/openblas/OpenBLAS-*.patch; do
    patch --dry-run --batch --fuzz=0 -p1 -d "$src/components/openblas/reference/4480e121" < "$file"
done
patch --dry-run --batch --fuzz=0 -p1 -d "$src/vendor/community-state" \
    < "$src/patches/contributions/libomp/LLVM-237081.patch"
```

最值和 NRM2 的 `01` 补丁以 OpenBLAS `02f58544` 为基线，`02` 调整 GNU89 测试，NRM2 的 `03` 调整 LoongArch 测试。`*-through-gnu89.diff` 合并了各自的前两步。`zero-output-axpy` 保存零输出步长修复。[libomp](../../源码与构建脚本/patches/contributions/libomp/) 的 `format` 与 `review` 目录保存各分支的格式和评审修改。

## 大步长测试

将 `patched` 设为对应补丁构建的 LP64 OpenBLAS 库路径。下标测试需要实数、复数各两种精度及 CBLAS 接口，单次稀疏映射最多约 33 GiB 虚拟地址空间。NRM2 测试的末三列依次为 Fortran 返回值、CBLAS 返回值和期望值。ASUM 最后两项 `1 0` 检查实数两种精度并要求零失败，四种精度使用 `0 0`。

```bash
"$out/check-index-stride" "$patched"
"$out/check-snrm2-stride" "$patched"
"$out/check-dnrm2-stride" "$patched"
"$out/check-asum" "$patched" candidate 1 0
```
