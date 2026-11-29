# 贡献源码与 Benchtest

本目录随原构建和回归入口提供。直接使用 Python 3.10 以上离线重算三份真实回传的性能与数值记录。

~~~bash
python3 -B Benchtest/contributions/verify.py
~~~

可用 `--case native`、`--case qemu-r7` 或 `--case qemu-wide-short` 逐份核对。验证从板端结果归档和原始日志重算，包含原生四组、宿主八组与优化 QEMU 短重放。比较基线、样本、区间及社区状态见 [evidence.json](evidence.json) 和 [upstream.json](upstream.json)。

## 编译新增 RVV 检查

在 RV64 Linux 上使用 Clang 21、GNU GCC、binutils、Python 和现有系统开发库。在 x86 Linux 上交叉构建时使用 `--target riscv-cross` 并准备 RISC-V GNU 工具链和目标头文件。输出路径取新目录。

~~~bash
python3 -B Benchtest/contributions/build.py --out /tmp/riscv-front-checks
~~~

输出前向融合与尺寸扩展两份独立共享库、78 种形状重放、数值检查和 ASUM 步长检查。运行时提供已构建的最终联合基础库 OpenBLAS 完整路径和对应伴随库。

~~~bash
/tmp/riscv-front-checks/check-wide /absolute/libopenblas.so.0 /tmp/riscv-front-checks/wide/libopenblas-front-update.so.1 32
/tmp/riscv-front-checks/replay-short B /absolute/libopenblas.so.0 /tmp/riscv-front-checks/m4/libopenblas-front-update.so.1
/tmp/riscv-front-checks/replay-short C /absolute/libopenblas.so.0 /tmp/riscv-front-checks/wide/libopenblas-front-update.so.1
/tmp/riscv-front-checks/check-asum /absolute/patched/libopenblas.so.0 candidate 1 0
~~~

宽块回归最后一个参数是以字节计的 `vlenb`。ASUM 的 `1 0` 限定完整生产库 S/D 且要求零失败，四精度测试库用 `0 0`。

在构建命令加 `--stage-caller wide` 即可在输出目录准备独立 STRUMPACK 源码副本、前向调用点补丁及头文件。用该副本作为 STRUMPACK 的 CMake 输入，沿用原业务构建的依赖和参数，并加上命令输出的 `-DRVV_FRONT_COMPANION=...`。运行时选择相同的最终联合基础库，在环境库路径中提供所选伴随库。两种融合实现共享同一个调用点与 SONAME。

## 补丁基线

新增补丁在 `源码与构建脚本/patches/contributions/`，原编译配置和定向回归仍由原入口管理。

- `performance` 保存 STRUMPACK 调用点增量和前向融合至尺寸扩展的 C 源差异。完整源码及许可在 `源码与构建脚本/contributions/front/`。
- `openblas` 中最值和 NRM2 的 `01` 为各自相对 OpenBLAS `02f585444a0fba2505cfda77cc6684de008ea477` 的验证版。各自 `02` 是测试的 GNU89 增量，`03` 是 NRM2 的 LoongArch 跟进。合成 diff 可替代同一系列的 01＋02。ASUM 单列，零输出步长 AXPY 的底稿与回归见同目录元数据。
- `libomp` 先应用原独立修复的对应分支，再对匹配的版本应用 `format` 和 `review` 增量。六个构建配置和九个原补丁保留在包内，公开分支身份见 [upstream.json](upstream.json)。
- `exploration` 保存额外候选的源码与对照结果，配套记录在 `data/` 中。
