# 前向块求解与矩形更新的 RVV 联合内核

## 调用契约

PETSc `PCSHELL` 调用 STRUMPACK 求解。`FrontDense<double,int>::fwd_solve_phase2` 先按原 pivot 置换 `bloc`，再用 `F11_` 求解单位下三角系统，随后用 `F21_` 更新工作向量 `bupd`。`F11_` 和 `F21_` 是已分解的只读列主序块。`bloc` 引用全局 RHS 的当前块，`bupd` 来自工作区，两段输出互不重叠。两个输出均为单位步长。

实验入口限于双精度单 RHS，`1 ≤ n ≤ 64`、`1 ≤ m ≤ 32`，`ldl ≥ n`、`lda ≥ m`，列地址可用 `ptrdiff_t` 表示。编译目标为 `rv64gcv_zvl256b`。`vsetvl_e64m4(m)` 仅在 `vl == m` 时接受，RVV 256 位和 512 位分别可容纳 16 和 32 个双精度元素。拒绝时两个输出未被写入，原调用接管。启用 `STRUMPACK_COUNT_FLOPS` 时调用原路径。邻接矩阵格式、pivot、任务树、任务等待和 libomp 走既有实现。[RVV 向量长度规则](https://docs.riscv.org/reference/isa/v20260120/unpriv/v-st-ext.html#constraints-on-setting-vl)

`n² ≤ 64²`、`2mn ≤ 64²` 确保 `trsv_omp_task`、`gemv_omp_task` 即使在有并行区时也到达原串行叶子。P4 单位步长 DTRSV 的块上限是 128，接受域内三角更新使用原 S01 `trsv_rvv_update`，矩形更新放入 `e64,m4`。分支位置、工作区构造与引入的源码见 [FrontDense 补丁](results/build-r2/front-caller.patch)、[S01 更新函数](results/build-r2/sources/trsv_rvv_update.h) 和[联合内核](front-update.c)。

## 机器码与数值

进入第 `j` 列时，前 `j` 个枢轴与原 DTRSV 相同，尚未求出的每个分量已收到前 `j` 次消元。取出 `x[j]` 后用原尾部递推更新剩余分量，且后续列永远不会再写 `x[j]`。同一枢轴直接作为标量进入矩形 FMA，每个 `y[i]` 仍在列 `0..n−1` 的顺序下舍入。对有限值逐元素递推一致，动态舍入由 `frm` 指定。两个向量间的运算交错变动，原数据依赖保留。

S01 遇到正零或负零跳过三角尾部，矩形分支仍按 DGEMV 执行 FMA，所以 `0×Inf` 等情形仍产生相应 IEEE 异常。Clang 21 将矩形路径的 `-1.0 * solved` 降为标量取负，RVV 的活跃元素异常写入粘滞 `fflags`。独立标量 FMA 规格、P4 公共接口、P4 直接内核与候选按输出位模式和调用返回后的标志对照，覆盖五种动态舍入、保护页、矩阵只读、毒化填充、零和非有限值。[RVV 浮点异常规则](https://docs.riscv.org/reference/isa/v20260120/unpriv/v-st-ext.html#30-1-13-1-vector-floating-point-exception-flags) · [验证程序](check.c)

候选机器码 `0x640` 把 `y` 装入 `v8` 所在的 m4 组，`0x66e` 更新该组，`0x6d8` 一次提交。三角 m2 运算占用 `v12` 和 `v14` 起始的寄存器组，矩形累加器跨 `vtype` 切换保持。原 P4 DGEMV 按双列及奇数尾列分别载入、写回同一个 `y`，并按列加载 `x`。按机器码计算，`(n,m)` 的逻辑 `y` 载入和写回操作数合计从 `16m×ceil(n/2)` 字节减为 `16m` 字节。[候选反汇编](results/build-r2/companion-disassembly.log) · [P4 反汇编](results/p4-disassembly.log)

## 基线与实验顺序

| 步骤 | 对照与边界 |
|---|---|
| 构建 | `B` 为冻结的 STRUMPACK、P4 OpenBLAS、batch libomp。`C` 仅重连一个修改后的 FrontDense 对象和 RVV 伴随库。`B` 的重放构建用于核对 `.text`，测量仍加载冻结 `B`。 |
| 数值和实际调用普查 | VLEN 256/512 的定向内核检查。用单独带计数的 DSO 完成一次 64×64、100 步 `C` 和相同 `B`。计数覆盖调用到伴随入口的前向块。 |
| 局部重放 | 以命中的 31 种 `(n,m)` 按次数重放，每轮 257,600 个块。`B` 走 P4 公共接口，`E` 顺序直调 P4 `dtrsv_NLU` 和 `dgemv_n`，`C` 走融合。`E` 是同一受限域的实验对照，三条路径每次用相同的预置向量。用 B/B、E/E 校准，B/C、E/C 对照，每组按 `ABBABAAB` 跑 8 个槽位，配成 4 对。两种顺序分组均为正才进入完整应用。每槽 1 轮预热、3 轮正式。 |
| 完整应用 | 复用既有 PETSc 热传导输入、2 个 OpenMP 工作线程、1 个 BLAS 线程，QEMU VLEN 256。B/B 与 B/C 各 8 个槽位对，按两块 `ABBABAAB` 串行启动。每槽 1 个预热及 3 个正式子流程，逐次检查实际 DSO 路径、1 次 setup、100 次 apply、100 步物理值、4096 场点及退出清理。计数 DSO 和逐调用计时均在测量负载之外。 |

墙钟使用既有 `app-launch` 的完整子进程时间。KSP 是 setup + solve，STRUMPACK 复用是首求解之后 99 次 solve 的合计。一个槽位用三次正式结果的中位数，配对减少率为 `100×(1−C/B)`，以配对中位数及 10,000 次重抽样区间汇总。全流程收益要求墙钟、KSP、复用三项均满足两个顺序分组为正且配对 95% 区间为正。该批测试采用 QEMU TCG 与共享宿主，应用宿主亲和固定在 CPU 0–3。
