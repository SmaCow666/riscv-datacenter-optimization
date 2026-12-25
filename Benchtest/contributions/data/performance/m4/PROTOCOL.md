# 前向三角求解与矩形更新

STRUMPACK 的 `FrontDense<double,int>::fwd_solve_phase2` 完成行置换后，用单位下三角块 `F11` 求解当前右端向量 `x`，再用矩形块 `F21` 更新工作向量 `y`。原实现依次调用 DTRSV 和 DGEMV。

[前向内核](../../../../../源码与构建脚本/contributions/front/front-update.c) 把 `y` 留在一个 RVV m4 寄存器组中。第 `j` 列求出 `x[j]` 后，内核立即用这个值更新三角块余下的分量和 `y`。每行按原列顺序执行乘加，最后一次写回 `y`。零枢轴跳过三角尾部更新，矩形乘加仍然执行，以保留 `0 × Inf` 等输入的浮点异常。

## 使用条件

[调用点](../../../../../源码与构建脚本/patches/contributions/performance/01-front-caller.patch) 处理双精度、单右端项和单位步长向量。两个输出区互不重叠，矩阵按列存储。三角块阶数 `n` 为 1–64，更新行数 `m` 为 1–32，前导维分别至少为 `n` 和 `m`。`n² ≤ 4096`、`2mn ≤ 4096` 对应 STRUMPACK 的串行计算范围。

`vsetvl_e64m4(m)` 返回的向量长度必须等于 `m`。VLEN 256 位时最多容纳 16 行，512 位时最多容纳 32 行。条件不满足时，调用点沿用原来的两次 BLAS 调用。

## 测试记录

在 64×64 网格的 100 步求解中，86,900 次调用有 64,400 次进入 m4 内核，涉及 [31 种块形状](shapes.json)。[数值检查](validate.json) 覆盖两种向量长度、五种舍入模式、非有限值和无效参数，共 4,006 个用例。两个流程共比较 8,192 个温度值。

[构建与重放](../../../README.md) · [三角更新函数](../../../../../源码与构建脚本/contributions/front/trsv_rvv_update.h) · [应用逐轮数据](application-rounds.json) · [宽块扩展](../wide/PROTOCOL.md)
