# Robonix_Integrated 系统主体插件化统一架构与改造计划

> **文档定位**：对齐 [`26-Auto-aim_leg`](/home/leona/WorkingSpace/other/Auto_Aim/26-Auto-aim_leg/README.md) 的「Core 核心 + 业务插件 + 顶层配置装配」工程规范，解决当前 `Robonix_Integrated` 主仓库与 [`SongLing_Arm`](../modules/SongLing_Arm) 双分支（`main` Partner A / `feat/linux-collect-vla-opt` Partner B）之间的架构割裂与依赖倒置问题。  
> **状态**：规划定稿（v1.0，待按阶段实施）

---

## 1. 背景与现状诊断

### 1.1 当前多线并行的三方代码现状

| 仓库 / 分支 | 维护角色 | 已跑通的能力 | 当前结构与冲突点 |
|---|---|---|---|
| `Robonix_Integrated` (`integration/local`) | 主控与导航集成 | - 顶层 `system/`（Atlas / Soma / Executor / Pilot）<br>- `classic_nav`（VGICP + 两段式工位 A 靠台 + 出站直退转向）<br>- `embodied_nav`（`map_nav2` 无扫圈直达人前 0.5 m）<br>- `peer_receiver` + Web/SSE 多机回执 | `integration/plugins/*.yaml` 仍偏手工命令行拼装；`vla.yaml` 仅停留在 `mock` 合成状态；`classic` 与 `embodied` 仍标记 `exclusive: [base]` 未体现共享底座 |
| `SongLing_Arm` (`origin/main`) | Partner A（Windows 固定臂 / ACT + OpenPI） | - Windows 串口/CAN 驱动（`windows_can.py`、`windows-can-test/`）<br>- ACT 训练与部署（`act/`、`act_training/`、`deploy_act.py`）<br>- 调试 UI（`ui/piper_debug_ui.py`） | 未接入 Robonix 标准 Skill 与多机通讯契约；`examples/.../partner_windows` 与之分离 |
| `SongLing_Arm` (`origin/feat/linux-collect-vla-opt`) | Partner B（Linux/Thor 双臂全量 VLA 已跑通） | - Linux SocketCAN + 3×D435 同步采集与质检<br>- `APXinf-robo`（π0.5 LoRA 合并与 `:8000` WS 推理）<br>- 自建 `integration/robonix/skills/piper_vla/`（`DualPiperXEnv` 异步预取+平滑执行） | **架构倒置**：在 `SongLing_Arm/.gitmodules` 内部又引入 `third_party/robonix` 作为子模块，并自建平行 manifest；且删除了 Partner A 的 `act/` 与 Windows 部署代码，无法直接合入同一分支 |

### 1.2 核心痛点总结

1. **依赖方向倒置**：`Robonix_Integrated` 本身是机器人系统主体（包含 `modules/SongLing_Arm`），若子模块 `SongLing_Arm` 内部再挂一个 `third_party/robonix`，会造成两套 Robonix 运行时、两套 `robonix_manifest.yaml` 与冲突的 Skill 命名空间（`robonix/skill/vla/infer` vs `robonix/skill/piper_vla/run`）。
2. **无法“改顶层配置即切换机器人角色”**：产线臂工位 A/B 只需 **VLA + 多机通讯**，移动双臂机器人需 **VLA + 多机通讯 + 导航**，目前缺少统一的顶层机器配置文件，无法做到“注册什么插件就拥有什么功能”。
3. **两位 Partner 分支互斥**：`main` 与 `feat/linux-collect-vla-opt` 直接互删对方平台代码（Windows/ACT vs Linux/APXinf），不先将“通用底层能力”与“各自业务插件”解耦，后续两人每次同步都会发生合并冲突。

---

## 2. 参考范式映射：从 `26-Auto-aim_leg` 到 `Robonix_Integrated`

参考 [`26-Auto-aim_leg`](/home/leona/WorkingSpace/other/Auto_Aim/26-Auto-aim_leg/README.md) 与其 [`runtime_config.json`](/home/leona/WorkingSpace/other/Auto_Aim/26-Auto-aim_leg/config/runtime_config.json)、[`vehicle.json`](/home/leona/WorkingSpace/other/Auto_Aim/26-Auto-aim_leg/config/vehicle.json) 的核心设计原则，建立 1:1 映射：

| `26-Auto-aim_leg` 核心概念 | `Robonix_Integrated` 对应设计 | 工程收益 |
|---|---|---|
| **`src/core`（`Auto-aim-Core`）**<br>只放框架核心（Context、ClassLoader、Runtime、Interface），父项目/插件**不反向包含** core | **顶层 `Robonix` 内核（`system/atlas`, `soma`, `executor`, `pilot`, `crates/`）**<br>全库唯一一份系统底座，`modules/*` 子模块纯化为算法/硬件 SDK，**禁止内嵌 `robonix`** | 彻底消除循环/倒置依赖，全团队共用同一版调度器与 MCP/gRPC 运行时 |
| **`src/app_plugin/*` + `REGISTER_PLUGIN`**<br>按统一契约拆分独立插件（`CameraManager`, `Detector`, `TrackerManager` 等）；同名契约可通过换插件名切换算法（如 `TrackerManager` ↔ `SphTrackerManager`） | **主仓库 `plugins/`（或统一 `skills/`）**<br>每项功能实现标准化 Robonix Skill 契约；VLA 统一对外契约（`robonix/skill/vla/*`），内部按 **Partner A / Partner B / Mock** 拆成独立可插拔实现 | Partner A 改自己的 `vla_act_win` / `station_a`，Partner B 改自己的 `vla_openpi_linux` / `station_b`，互不踩脚 |
| **`config/runtime_config.json`（`loading_plugin_list`）+ `vehicle.json`**<br>顶层声明当前机器机型与要加载的插件列表，按配置文件动态组装运行程序，无需改源码 | **顶层机器人组装配置 `configs/robots/<role>.yaml`（含预设列表 `active_profile`）**<br>每台机器/每个工位一份声明式配置：定义本机角色、启用插件列表、各插件参数与硬件绑定（CAN 序列号、相机、策略端口、多机地址） | **注册什么插件就拥有什么功能**：工位机只加载 `peer_comm + vla`；移动车加载 `peer_comm + nav + vla`；离线 CI 加载全 `mock` |
| **`AttachTo` 线程组托管**<br>同一配置中把强耦合或配套模块绑定在同一调度组启动与退避 | **运行时宿主组托管（`managed_services` / 随插件自动拉起依赖服务）**<br>在统一启动器内将 `bridge`、`thor_worker`、`APXinf serve_policy` 等外围伴随进程声明式挂载到对应插件生命周期下，消除多终端手工启停 | 启动一台机器收敛为一条命令：`python3 integration/run.py up -c <robot_config.yaml>` |

---

## 3. 目标三层架构设计

```text
Robonix_Integrated/                          # 【唯一主体】以机器人系统为核心的顶层装配仓库
├── system/ & crates/                        # 【L1: 系统核心】Atlas / Soma / Executor / Pilot / CLI
├── configs/                                 # 【L3: 顶层配置装配】决定"我是哪台机器、开启哪些插件"
│   ├── system.yaml                          #    全局多机拓扑（总控地址、各机器人 Node ID、topic/SSE 路由）
│   └── robots/
│       ├── station_a_windows.yaml           #    产线机械臂 A（Partner A）：仅 [peer_comm, vla_act_win]
│       ├── station_b_dual_piper.yaml        #    产线/桌面双臂 B（Partner B）：仅 [peer_comm, vla_apxinf]
│       ├── mobile_thor_candy.yaml           #    移动双臂车（Thor 主车）：[peer_comm, nav_base, classic_nav, embodied_nav, vla_apxinf]
│       └── bench_mock.yaml                  #    全离线 Mock/CI 验证配置
├── plugins/                                 # 【L2: 标准化功能插件层】（各成员只改自己负责的插件包）
│   ├── peer_comm/                           #    [必选插件] 多机通讯、状态同步与跨机停止/取消广播
│   ├── nav_base/                            #    [移动车共享底座] ODIN1 + VGICP(min_overlap=0.56) + Nav2 + velocity_guard
│   ├── classic_nav/                         #    [移动车插件] 工位精确两段靠台 + 出站直退转向（依赖 nav_base）
│   ├── embodied_nav/                        #    [移动车插件] LightNav map_nav2 无扫圈常驻直达人前（依赖 nav_base）
│   ├── piper_arm/                           #    [基础臂插件] 轻量单/双臂安全抬臂与回零动作（用于早期联调与安全动作）
│   └── vla/                                 #    [VLA 统一插件包] 对外统一暴露 robonix/skill/vla/{run,status,cancel}
│       ├── adapters/
│       │   ├── partner_a_win_act.py         #       -> Partner A 维护：ACT / OpenPI Windows CAN 适配
│       │   ├── partner_b_linux_apxinf.py    #       -> Partner B 维护：复用 piperx_toolkit DualPiperXEnv + APXinf WS
│       │   └── mock_adapter.py              #       -> CI / 无硬件验证
│       └── ...
├── integration/                             # 【统一装配器与场景资产】
│   ├── manage.py / run.py                   #    解析 configs/robots/*.yaml -> 校验资源 -> 渲染 manifest -> 一键启停
│   └── zones/lab_scene.yaml                 #    全局实验室空间标定（Station A / Guest Table 等）
└── modules/                                 # 【纯化后的底层驱动与算法子模块（无 Robonix 内核）】
    ├── project_slam/                        #    ODIN1 + VGICP + Nav2 + return_to_station.py
    ├── Embodied_Navigation/                 #    LightNav-0.5 + closed_loop_bridge
    ├── piper_sdk/                           #    AgileX PiPER 官方 SDK
    └── SongLing_Arm/                        #    采集工具 + ACT 训练/推理 + APXinf-robo 训练/推理（移除内部 robonix submodule）
```

---

## 4. 插件注册与跨机协同契约设计

### 4.1 按“机器人角色”组合插件（即插即用）

| 机器角色 | 配置文件 | 注册的插件集合 | 实际拥有的对外 MCP / 多机能力 | 绝不加载的模块 |
|---|---|---|---|---|
| **产线机械臂 A / B（Linux 或 Windows）** | `station_a_*.yaml` / `station_b_*.yaml` | `peer_comm` + `vla`（可选 `piper_arm`） | `robonix/skill/vla/run`（`/status`、`/cancel`）、多机状态上报、接收总控停止指令 | `nav_base`、`classic_nav`、`embodied_nav`、ODIN1 驱动 |
| **移动双臂机器人（Thor 主车）** | `mobile_thor_candy.yaml` | `peer_comm` + `nav_base` + `classic_nav` + `embodied_nav` + `vla` | 全部导航能力（工位靠台、出站转向、具身找人）+ 车载双从臂 VLA 取放盘 + 多机协同 | Windows 串口驱动 |
| **总控监督机（本机 / Web Console）** | `configs/system.yaml` | `supervisor` + `web_console` + `peer_comm` | 实时监督产线 A/B 与移动车全流程进度，下发全链路编排与**任意 Skill 实时停止（`/cancel`）** | 底层 CAN / 雷达驱动 |

### 4.2 统一接口契约与安全门禁规范

1. **VLA 插件统一契约（合并 `vla` 与 `piper_vla`）**：
   - 将原 `examples/.../skills/vla`（`infer`）与 Partner B 的 `skills/piper_vla`（`run`）统一为一个标准契约命名空间 `robonix/skill/vla`：
     - `robonix/skill/vla/run`：输入 `{prompt, max_steps, timeout_s, execute, task_mode}` -> 返回 `{accepted, run_id, detail}`；
     - `robonix/skill/vla/run/status`：返回 `{state, step, elapsed_s, detail, result_json}`；
     - `robonix/skill/vla/run/cancel`：安全平滑停机（调用 `BimanualActionSmoother` 零速度/保持当前安全位姿）。
   - **硬件双重安全锁**：继承 Partner B 的优秀设计——必须同时满足配置文件 `allow_execute: true` 与调用参数 `execute: true` 才真正驱动实体机械臂，否则一律安全运行于 `dry-run` / `mock` 链路。
   - **后端切换零代码改动**：同一份调用方（Executor / Supervisor）只依赖 `robonix/skill/vla/*`，后台通过顶层配置 `backend: piper_apxinf | act_windows | mock` 选择 Partner B 的 Linux+APXinf 或 Partner A 的 Windows+ACT。
2. **导航插件解耦共享底盘（`nav_base`）**：
   - 修改 `integration/manage.py` 的 `exclusive` 机制：将原先 `classic` 与 `embodied` 互斥的 `exclusive: [base]` 改为 **共同依赖共享底座 `requires: [nav_base]`**（对应 `26-Auto-aim_leg` 中多模块订阅同一数据源而非抢占硬件）。
   - `nav_base` 负责启动并长期保持一套 `ranger-odin-navigation`（ODIN1 + VGICP `min_overlap_8cm: 0.56` + Nav2 + `navigation_velocity_guard`）与常驻 `map_nav2` `lightnav-map-bridge`；`classic_nav` 与 `embodied_nav` 通过状态租约轮流操控底盘，无切换重启、无 360° 扫圈。
3. **多机通讯插件（`peer_comm`）**：
   - 在现有 `peer_receiver` 与 `workflow_events.py`（SSE/Webhook）基础上标准化双向事件与跨机急停接口：
     - 状态广播：`robot_id`, `role`, `skill`, `run_id`, `status`（`IDLE/RUNNING/SUCCEEDED/FAILED/CANCELED`）, `payload`（如 `CANDY_READY`, `ARRIVED_AT_A`, `PERSON_ARRIVED`）；
     - 跨机控制：**总控机可向产线机 A/B 或移动车任意活跃 Skill 下发 `stop/cancel`**，由本地 `peer_comm` 直接调用本地 `Executor` / Skill `cancel` 实现毫秒级中断。

---

## 5. `SongLing_Arm` 双分支合并与重构改造路线（最优分步计划）

采用 **“先保双方成果无损合流 → 再抽离 Robonix 壳层并入主仓库插件 → 最后顶层配置化一键拉起”** 的最小风险路径：

### Phase 1：清理并统一 `SongLing_Arm` 子模块内部代码（不影响现网导航）
1. **新建整合并行分支**（如从 Partner B 当前已跑通的 `feat/linux-collect-vla-opt` 拉出 `unified/robot-sdk`）：
   - **保留 Partner B 全部已验证核心**：`data-collecting/piperx_toolkit`（Linux SocketCAN、RealSense 采集、`OpenPIRemotePolicy`、`BimanualActionSmoother`）、`vla/scripts/{serve_policy_apxinf.py,serve_policy.py,export_apxinf_safetensors.py}`、`third_party/APXinf-robo`、`third_party/gs_usb_kmod` 与全套 `data-collecting/tests/`；
   - **合并回 Partner A 独有资产**：从 `origin/main` 恢复 `act/`、`act_training/`、`deploy_act.py`、`ui/` 与 `data-collecting/piperx_toolkit/{windows_can.py, deploy/windows_policy_control.py, deploy/coherent_trajectory.py, ...}`，确认两边互不冲突且原有单测全绿；
   - **移除反向 Robonix 嵌套**：删除 `SongLing_Arm/.gitmodules` 中的 `third_party/robonix` 条目，并将 `SongLing_Arm/integration/robonix/` 标记迁移（代码全部升入顶层 `Robonix_Integrated`）。

### Phase 2：将 `piper_vla` 与 `partner_windows` 升格为 `Robonix_Integrated` 标准插件
1. **升级统一 `vla` 插件（`plugins/vla/` 或统一 `examples/.../skills/vla`）**：
   - 采用 Partner B `piper_vla` 的完整异步控制架构（`VlaSkillConfig`、`VlaRunManager`、状态机、急停安全锁）替换目前仅有合成观测的 `skills/vla` 占位实现；
   - 抽象 `PolicyBackendAdapter`：
     - `piper_apxinf` adapter：直连 `SongLing_Arm/data-collecting/piperx_toolkit` + `APXinf-robo` `:8000`；
     - `act_windows` adapter：复用 Partner A 的 Windows ACT/OpenPI 控制逻辑（与现有 `partner_windows/` 合流，统一为同一 Robonix Skill 契约或同架构 bridge）；
     - `mock` adapter：保留全套 0 硬件 CI 测试。
2. **多机通讯统一插件（`plugins/peer_comm/`）**：
   - 将 `peer_receiver` 与 `workflow_events.py` 合并收口为双向通讯插件：既能发（向总控 & 对端工位广播进度），又能收（订阅产线完成信号 & 响应总控 Skill 级停止命令）。
3. **导航插件整理（`plugins/nav_base` + `classic_nav` + `embodied_nav`）**：
   - 固化已实车验收的混合流程（`A 两段靠台 -> 直退 22 cm 并转向朝向待客区 -> map_nav2 直达人前 0.5 m`），把 `run_thor_navigation.sh`、`thor_worker.py`、`lightnav_nav2_bridge.py` 纳入 `nav_base` 声明式伴随进程托管（`managed_services`）。

### Phase 3：实现 `26-Auto-aim_leg` 风格的顶层配置驱动加载（`integration/manage.py` & `run.py` 升级）
1. 新增 `configs/robots/*.yaml` 顶层角色配置文件规范，支持类似 `loading_plugin_list` 的多预设配置切换：
   - 校验：依赖解析（`requires`）、真机独占硬件检查（如同一台机器上不能同时两个进程抢同一个 USB-CAN 串口或 `can0` 接口，但允许 `classic_nav` 与 `embodied_nav` 共享 `nav_base`）、参数与 `allow_execute` 安全门禁校验；
   - 渲染：自动生成 `.artifacts/robots/<robot_name>/robonix_manifest.yaml` 与 `plan.json`（只包含该配置里声明启用的插件及伴随服务）；
   - 一键运行：`python3 integration/run.py up -c configs/robots/<robot_name>.yaml` 自动拉起所需伴随进程（如 `APXinf serve_policy` 或 `nav_base` 容器）、启动 Robonix `Atlas/Soma/Executor` 并注册所选插件；`down` 一键优雅停机。

### Phase 4：全角色分步验收清单
1. **离线单测验收**：
   - `SongLing_Arm` 合并分支：`data-collecting/tests/` + `act` 相关单测全部通过；
   - `Robonix_Integrated`：`integration` 装配检查（分别 `render` 产线臂 A、产线臂 B、移动车 3 份配置，确认产线臂清单**完全不含导航 Skill/驱动**）、`vla` mock/cancel 测试、`bridge` 156 项单测全部通过。
2. **Partner B 桌面双臂实机验收（仅加载 `peer_comm + vla(piper_apxinf)`）**：
   - 启动 `station_b_dual_piper.yaml` -> 跑通一条真实 `robonix/skill/vla/run` 抓取，并验证总控实时监控进度与中途触发 `cancel` 安全急停。
3. **Partner A 工位双臂实机验收（仅加载 `peer_comm + vla(act_windows)`）**：
   - 启动 `station_a_windows.yaml` -> 跑通 Windows 端双臂任务及完成广播事件 `STATION_CANDY_READY`。
4. **产线联调验收（Station A/B + 移动双臂 Thor 全链路）**：
   - 移动车加载 `mobile_thor_candy.yaml`，完成“产线端生产完成广播 → 移动车到 A 取盘 → 出站直退转向 → 具身导航找人 → 放盘递送”。

---

## 6. 团队分工协同公约（实施后长期生效）

- **主仓库顶层配置与内核（由系统架构负责人维护）**：`system/`、`crates/`、`configs/robots/*.yaml`、`integration/manage.py`。
- **导航插件（`plugins/nav_base`, `classic_nav`, `embodied_nav`）**：只依赖 `modules/project_slam` 与 `modules/Embodied_Navigation`，完全不碰 `SongLing_Arm`。
- **Partner A**：只在 `plugins/vla/adapters/partner_a_*` 与 `SongLing_Arm` 的 ACT/Windows 目录开发，测试时运行 `--config configs/robots/station_a_windows.yaml`。
- **Partner B**：只在 `plugins/vla/adapters/partner_b_*` 与 `SongLing_Arm` 的 Linux/APXinf 目录开发，测试时运行 `--config configs/robots/station_b_dual_piper.yaml`。
- **铁律**：任何人需要新增能力，一律新建或修改 `plugins/<name>/` 并在顶层 `configs/robots/*.yaml` 中声明注册；**严禁在任何子模块内嵌 Robonix 源码或私有重复 manifest**。
