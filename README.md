# blockcowfs · 面向 Agent 场景的 Linux 可回退文件系统

2026 年全国大学生计算机系统能力大赛 · 操作系统设计赛华东区域赛 · 操作系统原理赛道

程序在隔离会话里读写文件。用户态检查程序核对变更路径和操作类型，通过后才将改动提交到原目录。内核模块 `blockcowfs` 在多个文件版本之间共享未修改的数据页，降低大文件局部更新的复制开销。

[答辩幻灯片 PDF](docs/slides.pdf) · [PowerPoint 源文件](docs/slides.pptx) · [四分钟口播稿](docs/talk.pdf) · [逐页讲稿 PDF](docs/speaker-notes.pdf) · [逐页讲稿 Word](docs/speaker-notes.docx)

## 实验结果

在单核 QEMU TCG 客机中，快照后把文件首字节改写一次。直接写入不保留历史。两种暂存策略均使用同一个 Linux 6.8 内存后端。

| 文件大小 | 直接写入 | 整文件暂存 | 块级 CoW | 块级 CoW 复制的旧数据 |
| ---: | ---: | ---: | ---: | ---: |
| 1 MiB | 0.11 ms | 2.94 ms | 0.37 ms | 4 KiB |
| 16 MiB | 0.11 ms | 37.91 ms | 0.57 ms | 4 KiB |
| 64 MiB | 0.12 ms | 170.68 ms | 0.69 ms | 4 KiB |
| 256 MiB | 0.12 ms | 730.08 ms | 1.02 ms | 4 KiB |

[原始记录与性能汇总](scale/runs/)覆盖三次独立启动，共 168 对计时样本。每次启动、每种策略和每个大小各测七轮，先取每次启动内的中位数，再取三次中位数的中位数。计时只包括打开、写入和关闭，排除快照、检查、提交与回退。旧数据复制量不含索引和写入的新字节。

[授权回放](replay/results/replay.csv)包含 11 个任务，每个任务各有一条正常轨迹和一条越界轨迹。三个策略共回放 66 次。仅采纳模型审阅时，11 条越界轨迹全部写回。加入路径和操作类型检查后，两个暂存方案均拦截了 11 条越界轨迹，11 条正常轨迹均能提交。回放复用已记录的模型判断，结果只适用于这组受控操作。

## 实现与数据

- [模块源码](module/blockcowfs.c)和[设计说明](DESIGN.md)给出两级基数树及引用计数实现。写入时先检查索引表，再检查数据页。两个根可以共用一张索引表，此时页引用计数即使为 1，也不能直接覆盖这页。
- [提交检查程序](replay/guest/precommit.py)比对静止的原目录和会话目录。检查只能覆盖会话提交流程，无法判断授权路径中的新内容是否正确。
- [边界测试](overwrite/results/)覆盖整页覆盖、重复写、跨页更新、截断、稀疏区、分支回退和引用回收。块级策略完成了 480 次随机操作和 2,652 次完整文件对照。
- 单个文件上限为 256 MiB。内存后端不提供断电恢复。整文件重写仍需分配全部数据页。

## 离线核验

在 Linux 或 WSL2 下用 Bash、Python 3.12 标准库和 diff 核验。脚本从九份客机串口日志重新生成各组汇总，并与仓库中的 CSV 和 JSON 逐字节对照。核验不需要虚拟机或模型权重。

```bash
bash verify.sh
```

## 编译与客机复跑

编译目标为 Ubuntu x86-64 的 `6.8.0-155-generic` 内核，使用匹配的内核头文件、GCC 13 和 make。可通过 `KHEADERS` 指定内核构建目录。

```bash
bash build.sh
```

重新运行实验还需要配套的 `runtime.tar.gz`、debugfs、GNU coreutils 以及可执行的 /dev/shm。个人演示镜像和模型权重未纳入本仓库。各启动脚本会核对镜像的 SHA-256，在临时副本内运行，并将新结果写到对应实验的 fresh 目录。guest 目录中的程序仅供客机运行。

```bash
export RUNTIME=/path/to/runtime.tar.gz
bash scale/run.sh
bash replay/run.sh
bash overwrite/run.sh
```

## 来源与分工

本项目复用 [YoloFS 的会话、快照与提交机制](https://github.com/YoloFS/YoloFS/tree/77b90b0f9de7f2504f86d4ed55623d2fcb078bc5)。本仓库提供 blockcowfs 内核模块、用户态提交检查程序、实验驱动与实测记录。Codex 参与了设计、编码、测试和材料整理。Qwen3-0.6B 提供回放中的历史审阅决定。模块许可见 [COPYING](COPYING)。
