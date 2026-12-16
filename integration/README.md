# Robonix_Integrated 项目总导航（唯一集成入口）

> **进仓先看这一份！** 本页面作为三人协作项目的**唯一总导航**，帮你 1 分钟定位“我是谁、看哪份文档、装什么环境、从哪启动、如何验证”。
>
> **全仓统一角色命名**（已消除历史文档的工位 A/B 混称）：
> - **工位 A（Station A / Partner A）**：Windows 桌面双臂 + ACT（配置文件 `configs/robots/station_a_windows.yaml`）
> - **工位 B（Station B / Partner B）**：Linux / Jetson AGX Thor 双臂 + π0.5 OpenPI/APXinf（配置文件 `configs/robots/station_b_dual_piper.yaml`）
> - **移动双臂车（Mobile Thor / Partner C 主导）**：ODIN1 + Nav2 传统导航 + LightNav 具身导航 + 双臂 VLA + 多机协同（配置文件 `configs/robots/mobile_thor_candy.yaml`）

---

## 一、按角色 / 任务一键直达（唯一事实来源）

| 我是谁 / 我想做什么 | 唯一要看的文档 | 关键配置文件 / 目录 |
| --- | --- | --- |
| **Partner A（工位 A · Windows / ACT）** | [ACT 训练与部署](../modules/SongLing_Arm/policies/act/README.md) · [Windows CAN 调试](../modules/SongLing_Arm/docs/hardware.md) | `configs/robots/station_a_windows.yaml`、`modules/SongLing_Arm/policies/act/` |
| **Partner B（工位 B · Thor Linux / π0.5 / APXinf）** | [Thor 实机部署与调参](../plugins/vla/README.md) · [π0.5 训练与导出](../modules/SongLing_Arm/policies/openpi/README.md) | `configs/robots/station_b_dual_piper.yaml`、`modules/SongLing_Arm/deploy/linux/` |
| **Partner C（移动车 · 导航 / 总控 / 糖果配送流程）** | [糖果配送混合导航蓝图](CANDY_DELIVERY_PIPELINE_ZH.md) · [多机通讯契约](../plugins/peer_comm/CAPABILITY.md) | `configs/robots/mobile_thor_candy.yaml`、`integration/zones/lab_scene.yaml` |
| **数据采集与质检（双臂 3×D435 + SQLite）** | [采集指南](../modules/SongLing_Arm/docs/collection.md) · [数据与物理单位规范](../modules/SongLing_Arm/docs/dataset.md) | `modules/SongLing_Arm/data_collect.py`、`tools/collect/check_episodes.py` |
| **接入全新端到端策略（如 RUA / WAM）** | [插件正交扩展规范](../plugins/README.md) · [新策略接入模板](../modules/SongLing_Arm/policies/_template/README.md) | `plugins/vla/vla_skill/policies/`、`modules/SongLing_Arm/policies/_template/` |
| **机械臂底层工具库总览** | [SongLing_Arm 总导航](../modules/SongLing_Arm/README.md) | `modules/SongLing_Arm/` |

> 过时的早期规划与阶段性交接记录已统一归档到 [integration/docs/archive/](docs/archive/) 与 [modules/SongLing_Arm/docs/archive/](../modules/SongLing_Arm/docs/archive/)，日常开发无需翻阅。

---

## 二、按顶层角色配置运行与渲染清单

所有机器人角色声明位于 [configs/robots/](../configs/robots/)（需要 Python 3.10+ 与 PyYAML，离线即可执行）：

```bash
# 1. 查看全部已注册插件与机器人角色
python3 integration/manage.py list

# 2. 校验插件依赖、硬件互斥锁、子模块状态与角色清单
PYTHONNOUSERSITE=1 python3 integration/manage.py check

# 3. 为指定机器渲染隔离启动清单（写入 .artifacts/robot/<role>/robonix_manifest.yaml）
PYTHONNOUSERSITE=1 python3 integration/manage.py render -c station_a_windows
PYTHONNOUSERSITE=1 python3 integration/manage.py render -c station_b_dual_piper
PYTHONNOUSERSITE=1 python3 integration/manage.py render -c mobile_thor_candy
PYTHONNOUSERSITE=1 python3 integration/manage.py render -c bench_mock

# 4. 零硬件干跑（打印实际启动命令，不拉起设备）
ROBONIX_ADVERTISE_HOST=127.0.0.1 python3 integration/run.py up -c bench_mock --dry-run
```

---

## 三、插件与对外 MCP 契约一览

| 插件名 | 依赖 (`requires`) | 硬件排他锁 (`exclusive`) | 对外标准 MCP 契约 |
| --- | --- | --- | --- |
| `system` | — | — | Atlas / Soma / Executor 总控底座 |
| `peer_comm` | `system` | — | `robonix/skill/peer_comm/{notify,station_ready}` |
| `nav_base` | `system` | `can_chassis`, `odin1_lidar` | ODIN1 + VGICP + Nav2 共享底盘基础层 |
| `classic` | `system`, `nav_base` | — | `robonix/skill/classic_nav/navigate`（`/status`, `/cancel`） |
| `embodied` | `system`, `nav_base` | — | `robonix/skill/embodied_nav/navigate`（`/status`, `/cancel`） |
| `fixed` | `system` | `arm` | `robonix/skill/piper_arm/lift`（`/status`, `/cancel`） |
| `vla` | `system` | `arm` | **`robonix/skill/vla/run`**（`/status`, `/cancel`，支持 `runtime × policy_mode` 正交组合） |

> 注：旧示例目录 `examples/embodied_nav_multi_robot/skills/vla` 中的 `vla/infer` 为历史合成观测演示接口；正式开发与 `integration/task.py` / `smoke.py` 均以统一契约 **`robonix/skill/vla/run`** 为准。

---

## 四、团队协作三条铁律

1. **隔离开发，不踩他人配置与目录**：Partner A 聚焦 `policies/act/` + Windows runtime + `station_a_windows.yaml`；Partner B 聚焦 `policies/openpi/` + Linux runtime + `station_b_dual_piper.yaml`；Partner C 聚焦导航插件 + `mobile_thor_candy.yaml`；新策略（如 RUA / WAM）直接复制 `modules/SongLing_Arm/policies/_template/` 并在 `plugins/vla/vla_skill/policies/` 注册。
2. **默认物理安全双锁**：提交进仓库的配置一律保持 `allow_execute: false` / `allow_motion: false`；只有配置允许与单次调用显式传 `execute: true` 同时满足时才可使能真机。
3. **子模块与父仓同步提交，不推未授权远端**：修改 `modules/SongLing_Arm` 后先在子模块内 commit，再在父仓 `git add modules/SongLing_Arm` 更新 gitlink；提交前必跑下方离线自检。

---

## 五、提交前离线自检命令

```bash
# 1. 主仓插件单元测试（VLA 正交架构 + Peer Comm）
PYTHONNOUSERSITE=1 python3 -m unittest discover -s plugins/vla/tests -v
PYTHONNOUSERSITE=1 python3 -m unittest discover -s plugins/peer_comm/tests -v

# 2. 主仓角色配置、作业调度与回环策略集成测试
PYTHONPATH=integration PYTHONNOUSERSITE=1 python3 -m unittest test_robot_configs test_vla test_jobs -v

# 3. 机械臂子模块全量回归（含兼容垫片与 ACT 客户端契约测试）
PYTHONPATH=modules/SongLing_Arm:modules/SongLing_Arm/piper_sdk:modules/SongLing_Arm/policies/openpi/packages/openpi-client/src \
  modules/SongLing_Arm/.venv/bin/python -B -m unittest discover -s modules/SongLing_Arm/tests -p "test_*.py" -v
```

> 注：若本机尚未初始化导航子模块（`modules/project_slam` / `modules/Embodied_Navigation`），`test_robot_configs` 中涉及导航的 2 条用例（`mobile_thor_candy`、`bench_mock`）会报告 `uninitialized submodule`，纯工位 A/B 用例仍可完整离线通过。
