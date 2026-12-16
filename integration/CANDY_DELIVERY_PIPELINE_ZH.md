# 双臂移动机器人“产线取糖果盘 -> 待客桌寻人递送”系统化流程与混合导航设计文档

> **文档定位**：[`Robonix_Integrated`](../README.md) 仓库导航标定、混合导航整合与糖果递送流程蓝图（全仓总导航见 [integration/README.md](README.md)，插件架构见 [plugins/README.md](../plugins/README.md)）。
> **术语统一说明**：本仓角色配置统一约定 **工位 A（`station_a_windows.yaml`）= Windows Partner A (ACT)**，**工位 B（`station_b_dual_piper.yaml`）= Linux Thor Partner B (π0.5/APXinf)**；VLA 统一契约已收口为 **`robonix/skill/vla/run`**（原早期草稿中的 `vla/infer` 已废弃）。
> **历史归档**：早期阶段性改造计划已归档至 [docs/archive/PLUGIN_ARCHITECTURE_PLAN_ZH.md](docs/archive/PLUGIN_ARCHITECTURE_PLAN_ZH.md)。

---

## 1. 业务目标与系统整体形态

本系统在统一插件化仓库 [`Robonix_Integrated`](../) 上运行，面向实验室服务流水线场景：

1. **产线端（工位 A · Windows Partner A ACT / 工位 B · Linux Thor Partner B π0.5）**：自动生产出“糖果盘”，完工后通过多机通信接口向总控 / 移动机器人发出产出完成信号。
2. **移动机器人端（Robot A · Thor + Ranger Delta 底盘 + 双臂 PiPER 从臂 + ODIN1 + 相机）**：
   - 经**传统高精地图导航（`classic_nav`）**前往产线旁的**固定取盘预备工位 A**，确保每次位姿高度一致；
   - 收到“产线完成 + 本车已到位 A”握手信号后，触发 **VLA 抓取任务**拿取糖果盘；
   - 携盘经**传统地图导航（`classic_nav`）**前往**待客桌全景入口/接驳位姿**；
   - 切换**具身语义导航（`embodied_nav`）**，在待客桌周边范围结合视觉与语义识别**坐在桌旁的客人**，避开桌椅动态停靠至客人身前安全距离；
   - 到人停稳后向自身 Robonix 系统发送到达反馈，触发 **VLA 递送放盘任务**，将糖果盘放到客人面前的桌面上并回收待命。

---

## 2. 导航核心思路：为什么采用“传统定点 + 具身找人”混合架构

| 阶段 / 任务 | 首选导航能力 | 选择原因与工程依据 |
| --- | --- | --- |
| 去往产线预备位姿 **A** | **传统导航（`classic_nav`）** | 产线机械臂与料盘交接位在物理世界是**固定不变**的。传统导航基于 VGICP 激光点云地图定位 + Nav2 `goal_profile=precision`（容差约 `2.2 cm / 0.05 rad`，可选 `parking_check` 参考帧补位），每次停靠机位与朝向几乎完全固定，能为上臂 VLA 提供稳定的观测视角与抓取工作空间。 |
| 去往待客桌外围接驳点 **G** | **传统导航（`classic_nav`）** | 实验室中“待客桌所在大区域”位置固定。长距离跨房间/过道运输若完全依赖无地图具身模型，速度慢且易受远距离相似桌椅干扰；由 `classic_nav` 按全局代价地图平稳运送至待客桌正前方预设点 G，能保证整张待客桌及围坐区域完整落入车载相机视野。 |
| 待客桌周围**动态找人近场停靠** | **具身导航（`embodied_nav`）** | 客人**不固定坐在哪一把椅子上**，且桌椅可能被微调、桌旁可能有人走动。到达点 G 后由 LightNav 结合“待客桌区域提示 + 目标客人语义描述”，实时看 RGB 画面并配合局部点云代价图安全绕开桌沿与椅子，自主走到“人”身前约 `0.7–1.0 m` 处停稳。 |

---

## 3. 采图后必须固化的两大空间标定资产

重新采集并整平全实验室代价地图后，在统一的全局 `map` 坐标系下固化以下两类标定数据（建议后续统一落盘于 `integration/zones/lab_scene.yaml` 配合新地图目录 `modules/project_slam/maps/<新地图>/`）：

### 3.1 空间资产 A：产线取盘预备工位 A（`station_a`）
- **固定目标位姿**（已于 2026-12-13 在 `vgicp_20261213` 下实车采定并落盘至 [lab_scene.yaml](file:///home/leona/WorkingSpace/navigation2/Robonix_Integrated/integration/zones/lab_scene.yaml)）：
  `pose_a = {frame_id: "map", x: 2.5327, y: 3.1290, yaw: 2.3142 rad (132.60°)}`
- **参考点云与两段式高精度靠台**：已通过 `parking_check capture` 保存 `modules/project_slam/local_experiments/stations/station_a.npz`，并配置 [go_to_station_a.sh](file:///home/leona/WorkingSpace/navigation2/Robonix_Integrated/modules/project_slam/scripts/go_to_station_a.sh) + [return_to_station.py](file:///home/leona/WorkingSpace/navigation2/Robonix_Integrated/modules/project_slam/src/odin_nav_sim/scripts/return_to_station.py)（`--dock-backoff 0.12`）：
  - **Stage 1（常规全高安全导航）**：[nav2_real.yaml](file:///home/leona/WorkingSpace/navigation2/Robonix_Integrated/modules/project_slam/src/odin_nav_sim/config/nav2_real.yaml) 保持完整 `0.50 m` 八边形足迹与 `0.12~1.35 m` 全高避障，通过 `goal_profile=precision`（`2.2 cm / 0.05 rad`）停至桌前 `12 cm` 预靠点 `(2.6139, 3.0406, 132.60°)`；
  - **Stage 2（末端 12 cm 守护直进靠台）**：先校验下盘 `0.12~0.55 m` 无桌腿/异物障碍，再经 `/cmd_vel -> navigation_velocity_guard` 以 `<= 0.06 m/s` 闭环直进至 `(2.5327, 3.1290, 132.60°)`。
- **标定验收状态（2026-12-13 实车闭环测试已通过）**：
  1. 两段靠台全流程一次通过，独立点云配准复核 [`parking_check check`](file:///home/leona/WorkingSpace/navigation2/Robonix_Integrated/modules/project_slam/src/odin_nav_sim/scripts/parking_check.py) 实测到点物理偏差：`x = -0.6 cm, y = +1.2 cm`（平面总误差 `~1.3 cm`）、`yaw = -0.94°`、双向 8 cm 重合度 **`96.2%`**（`accepted=true`）。

### 3.2 空间资产 B：待客桌全场范围与接驳策略（`guest_table_zone`）
1. **待客桌几何与代价区（`table_polygon` / `table_bbox`，已从 `vgicp_20261213` 实测录入）**：
   - `center=(5.18, -1.21)`、`bbox x=[3.97, 6.58], y=[-2.45, -0.03]`、近似尺寸 `2.81 m x 1.35 m`（主轴 `139.7°`），四周通道开阔。
2. **接驳观察点与朝向扇区（`approach_pose_g` & `yaw_range`，已于 2026-12-13 实车定点并保存 `guest_table_g.npz`）**：
   - 在待客桌西北侧开阔过道固化预设点 `G = (3.4500, +0.1500, yaw = -0.2600 rad / -14.90°)`（直通待客桌北/左侧开阔通道，实测视野 `g2_view.jpg` 可无遮挡直视待客桌旁人员，避免原 `-30.25°` 正对桌角导致具身绕行偏航）；
   - **免 360° 扫圈同栈切换实测**：在 `ranger-odin-navigation` 在线不重启的前提下，直接以 `navigation_mode=map_nav2`（`require_local_initialization=false`）挂接 [`lightnav_nav2_bridge.py`](../modules/Embodied_Navigation/closed_loop_bridge/lightnav_nav2_bridge.py)（消费 `/odin1/image/compressed` 与 `/local_costmap/costmap_raw`），无扫圈直走至距最近桌角/测试人员前缘 `0.11 m`（中心 `0.464 m`）处由安全扫掠守护停稳。
   - **工位 A 出站联动**：[`return_to_station.py`](../modules/project_slam/src/odin_nav_sim/scripts/return_to_station.py) 与 `classic_nav`（[`nav2_goal.py`](../examples/embodied_nav_multi_robot/scripts/nav2_goal.py)）已统一固化“从工位 A（`r <= 0.25 m`）出发且目的地不在 A 时，先守护直退 `15 cm` 再转向去 `G`”逻辑（实测直退 `14.6 cm` 至 `(2.648, 3.004)` 后平稳到达 `G`）。
3. **具身找人安全运行包络（`embodied_person_bounds`）**：
   - `max_search_radius_m`（如围绕待客桌中心 `3.5 m` 内搜寻，防止模型跑偏去实验室其他区域）；
   - `preferred_standoff_m`（目标人前停靠距离，如 `0.75–1.0 m`）与 `timeout_s`。

---

## 4. 端到端全自动流水线（Pipeline & 状态机）

```text
[Stage 0: 现场采图与双区域标定]
   ODIN1 采图 -> 地面整平 + 栅格/VGICP 生成 -> 标定 Station A 与 Guest Table Zone
        │
        ▼
[Stage 1: 协同准备（并行）]
   ├─ 产线工位（Station A Windows ACT / Station B Linux Thor π0.5）: 制作并摆放糖果盘 -> 发送 CANDY_READY
   └─ 移动机器人 A (classic_nav): 固定位姿前往取盘预备工位 (x_A, y_A, yaw_A) -> 停稳 ARRIVED_AT_A
        │
        ▼ (双条件握手门禁: ARRIVED_AT_A && CANDY_READY)
[Stage 2: VLA 取盘]
   机器人 A 调用 robonix/skill/vla/run (pick) -> 抓取糖果盘并收拢至安全运输姿态 -> PICK_SUCCEEDED
        │
        ▼
[Stage 3: 传统导航 · 载盘转场]
   机器人 A 调用 robonix/skill/classic_nav/navigate (pose=G, 载物限速)
   -> 精准到达待客桌全景观察点 G，朝向待客桌 -> ARRIVED_AT_TABLE_APPROACH
        │
        ▼
[Stage 4: 具身导航 · 待客桌找人]
   拼接“待客桌方位先验 + 客人特征”语义指令
   -> 调用 robonix/skill/embodied_nav/navigate -> 绕桌避椅走到目标客人身前安全停稳 -> PERSON_ARRIVED
        │
        ▼ (到达反馈触发自身 Robonix Executor 下一节点)
[Stage 5: VLA 放盘递送 -> 归位待命]
   机器人 A 调用 robonix/skill/vla/run (place) -> 将糖果盘放至客人面前桌面、双臂回安全位
   -> 可选 classic_nav 返回待命位 / Station A，准备下一轮
```

### 4.1 多机与机内信号流设计（基于当前 `Robonix_Integrated` 架构）

| 通信边界 | 方向 | 推荐接口与契约 | 携带关键信息 |
| --- | --- | --- | --- |
| **产线完成 -> 机器人 A 开始取盘** | 产线工位 A (Windows) / B (Linux Thor) -> 机器人 A Supervisor / Atlas | 统一 MCP `robonix/skill/peer_comm/{notify,station_ready}`（及兼容 SSE / Webhook） | `batch_id`, `tray_pose_hint`, `ready: true`, `timestamp_ms` |
| **机器人 A 内部阶段流转** | `Executor` RTDL DAG / `Supervisor` | `classic_nav/navigate(/status)` -> `vla/run(/status)` -> `embodied_nav/navigate(/status)` | `state=SUCCEEDED`, `pose(x,y,yaw)`, `front_obstacle_x_m`, `result_json` |
| **到人完成 -> 放盘 VLA** | `embodied_nav` -> 总控 -> `vla` | 具身导航返还 `SUCCEEDED` 与 `front_obstacle_x_m` 后，总控作为强前置条件触发放盘 `vla/run` | `person_pose_hint`, `front_obstacle_x_m`, `prompt="place candy tray on table"` |

---

## 5. 基于当前 `Robonix_Integrated` 代码现状的差距与关键改造点分析

通过核查当前 [`integration/`](./README.md)、[`modules/project_slam/`](../modules/project_slam/) 与 [`modules/Embodied_Navigation/`](../modules/Embodied_Navigation/)，落地上述流水线需重点解决以下 **5 个真实工程问题**：

### 5.1 【最关键】传统导航与具身导航的底盘/传感器共享改造（解除 `exclusive: [base]` 硬切瓶颈）
- **当前现状**：
  - [`integration/plugins/classic.yaml`](plugins/classic.yaml) 通过 `modules/project_slam/scripts/run_thor_navigation.sh` 启动 `ranger-odin-navigation` 容器（`ROS_DOMAIN_ID=49`，开启 VGICP 全局 `map` 定位与 Nav2）；
  - [`integration/plugins/embodied.yaml`](plugins/embodied.yaml) 通过 `modules/Embodied_Navigation/deploy/thor/robotctl.py` 启动 `lightnav-thor-local-navigation` 容器（`ROS_DOMAIN_ID=90`，仅用 `local_follow_path` 无地图模式）；
  - 二者在 `integration/manage.py` 中同属 `exclusive: [base]`，且均独占 `/dev/bus/usb`（ODIN1）与 `can4`。若 Stage 3 结束后停掉 `classic` 再启 `embodied`，需要约 `60s` 重启容器，且会**丢失 `map` 坐标系并强迫车体原地重转 360° 扫描**（携着糖果盘在待客桌前原地 360° 旋转既耗时又有碰桌风险）。
- **解决方案（下一阶段开发重点）**：
  - 利用 [`navigation_policy.py`](../modules/Embodied_Navigation/closed_loop_bridge/navigation_policy.py) 与 [`run_navigation_stage.sh`](../modules/Embodied_Navigation/deploy/thor/run_navigation_stage.sh) 中已存在的基础架构，将底盘运行栈收敛为**同一套常驻 `map` 系定位 + Nav2 容器**（`ODIN1 + VGICP 定位 + 全局/局部代价图 + velocity_guard` 全程在线不重启）；
  - 在 `lightnav_nav2_bridge` 中加一道模式开关/租约：
    - `classic_nav` 执行时：bridge 处于 `IDLE` 让位，由 Nav2 `NavigateToPose` 直接精准追踪全局坐标 `(x, y, yaw)`；
    - `embodied_nav` 执行时：bridge 激活（`MAP_NAV2` 或共享同一 `odom/map` 代价图模式），由 LightNav 根据相机+语义输出短距目标点交给同一套 Nav2 / `FollowPath` + `velocity_guard` 执行，全程**零容器重启、零 360° 重扫、不丢 `map` 坐标**。

### 5.2 CAN 总线命名固定与系统缓冲持久化
- 当前 Thor 同时接两根机械臂 USB-CAN 与底盘 USB-CAN 时，内核分配会从历史 `can4` 漂移为 `can0/can1/can2`，而板载 `mttcan` 占用了 `can4`，且重启后 `net.core.rmem_max` 会回退为 `212992`（小于 DDS 要求的 `>= 4194304`）。
- **改造**：在 Thor 配置持久 `udev` 规则按 USB 序列号绑定固定别名（例如底盘 `can_chassis` / `can4`，左臂/右臂固定序列号映射），并写入 `/etc/sysctl.d/99-robonix-dds.conf` 持久化 `net.core.rmem_max=8388608`。

### 5.3 待客桌区域先验与具身提示词耦合
- 当机器人到达预设点 `G` 时，将已标定的区域方向与客人特征模板化注入 `embodied_nav` 指令（例如：`"面向正前方的待客桌区域，保持与桌面安全距离，走到坐在桌旁面向我的客人正前方约 0.8 米处停下"`），并结合局部代价图中的 `table_bbox` 约束与停障保护，防止走到桌子另一侧或贴脸过近。

### 5.4 `vla` Skill 从当前 `mock` 收敛为“统一系统插件 + 双后端（Partner A / Partner B）”
- 当前仓库内并存三套臂/VLA 入口：主仓库 `examples/.../skills/vla`（`mock` 合成观测）、`SongLing_Arm@main`（Partner A Windows CAN + ACT）与 `SongLing_Arm@feat/linux-collect-vla-opt`（Partner B 已跑通全量训练的 `APXinf-robo` + 自带 `third_party/robonix` 子模块与 `piper_vla` skill）。
- **最优统一改造方案**（已落地至 [plugins/README.md](../plugins/README.md)，原规划归档见 [docs/archive/PLUGIN_ARCHITECTURE_PLAN_ZH.md](docs/archive/PLUGIN_ARCHITECTURE_PLAN_ZH.md)）：
  1. **系统主体归位**：去掉 `SongLing_Arm` 内部嵌套的 `third_party/robonix` 子模块，由顶层 `Robonix_Integrated` 统一作为系统核心（参考 [`26-Auto-aim_leg`](/home/leona/WorkingSpace/other/Auto_Aim/26-Auto-aim_leg/README.md) 的 `Core + app_plugin + 顶层配置装配` 模式）；
  2. **合并 `SongLing_Arm` 双分支**：无损保留 Partner B 的 Linux SocketCAN 采集 + `APXinf-robo` 推理链，与 Partner A 的 `act/`、`windows_can.py`；
  3. **统一 `robonix/skill/vla` 契约与顶层机器人配置（`configs/robots/*.yaml`）**：产线工位机仅注册 `[peer_comm, vla]`，移动双臂机器人注册 `[peer_comm, nav_base, classic_nav, embodied_nav, vla]`；Partner A 与 Partner B 通过配置切换各自后端插件，共用同一仓库与同一套 Robonix 启动调度命令。

### 5.5 双向多机握手扩展（产线工位 A/B <-> 移动机器人）
- 目前 [`workflow_events.py`](../examples/embodied_nav_multi_robot/scripts/workflow_events.py) 与 [`partner_windows/`](../examples/embodied_nav_multi_robot/partner_windows/) 已实现“移动机器人完成 -> 通知 Windows 工位端”。
- 后续只需在总控 `web/server.py` 与 `supervisor` 中补齐反向入口（例如 `POST /api/station/ready` 或双向 SSE / MCP），并在统一 `peer_comm` 插件中固化 Skill 级实时停止（`/cancel`）转发，即可完成“**产线工位（Station A Windows / Station B Linux Thor）产出完成 -> 移动机器人开始取盘 -> 客人桌前放盘**”全闭环。

---

## 6. 执行进度与近期统一架构路线

```text
✅ Step 1-2: Thor 实车建图 + 地面整平与 vgicp_20261213 (reference.pcd + site_nav) 完成
✅ Step 3-4: 实车标定工位 A (station_a.npz, 误差 < 1.1 cm) 与待客桌区域 (lab_scene.yaml) 完成
✅ Step 5:   打通「A 两段靠台 -> 直退 22 cm 原地转向朝向待客区 -> map_nav2 免扫圈直达人前 0.5 m」
             （并验证 VGICP min_overlap_8cm=0.56 动态桌人旁不丢锁、目标刷新防抖全程零卡顿）
▶ Step 6（下一里程碑 — 详见 docs/archive/PLUGIN_ARCHITECTURE_PLAN_ZH.md 与 plugins/README.md）:
   6.1 合并 SongLing_Arm main(Partner A) 与 feat/linux-collect-vla-opt(Partner B)，剔除反向 robonix 嵌套
   6.2 将 piper_vla / ACT 统一收敛至 Robonix_Integrated 插件层，拆分各自 adapter
   6.3 新增 configs/robots/*.yaml 顶层角色装配（产线臂 A/B 仅配 VLA+通讯；移动车配导航+VLA+通讯）
   6.4 全链路真机联调（产线发 CANDY_READY -> 移动车 A 取盘 -> 转向直达客人 -> 放盘）
```

---

## 7. 马上开始的采图操作规范（Step 1 执行清单）

基于仓库现有 [`modules/project_slam/scripts/capture_odin_map.sh`](../modules/project_slam/scripts/capture_odin_map.sh) 与 [`modules/project_slam/deploy/thor/README.md`](../modules/project_slam/deploy/thor/README.md)：

### 7.1 采图前现场检查
1. **场地冻结**：将实验室里**产线桌、工位 A 区域、待客桌及固定座椅、主要通道障碍物**摆放到位；采图绕行期间不要随意搬动大件桌子或穿行遮挡雷达近场。
2. **硬件就绪**：
   - ODIN1 供电及 USB3 连接正常（确认 Thor 上 `lsusb` 可见 Rockchip `hawk` 设备）；
   - Ranger 底盘已开机（原厂遥控器准备低速遥控绕行；采图脚本只启动 ODIN1 SLAM，不发送底盘运动控制）；
   - 确认 Thor 上当前没有旧的 `ranger-odin-navigation`、`lightnav-*` 或 `host_sdk_sample` 进程在占用 ODIN1。
3. **运行载体（重要）**：Thor 宿主为 Ubuntu 24.04 无原生 ROS，`capture_odin_map.sh` 需在 **`ranger-odin:humble-arm64` 容器**内且带显示界面（Thor 本地桌面或 X11 转发）运行，因为采图过程中需要在弹出的 Qt 窗口点击 **「运行 SLAM」->「暂停 SLAM」->「保存结果」**。

### 7.2 采图绕行与保存要点
1. 在停稳状态点击 **「运行 SLAM」**，随后用原厂遥控器**低速平稳**绕行：
   - 优先清晰覆盖：**产线旁预备位置 A 及周边墙柱/桌边特征**（保证后期精定位特征充足）；
   - 完整覆盖：**从产线到待客桌的整条主通道**，以及**待客桌四周一圈**；
   - **闭环回起点**：尽量慢速回到采图起点附近停稳几秒再点 **「暂停 SLAM」->「保存结果」**。
2. 保存 `1.pcd` 后**保持 ODIN1 供电**，等待脚本自动执行 `save_map 1` 下载重定位地图 `map.bin`（最多约 1–3 分钟，直到输出 `Map transfer completed`）。
3. 采图完成后，将生成的 `maps/odin_<时间戳>_XXXXXX/` 中的 `1.pcd` 与 `map.bin` 同步建图整平为新一版 `vgicp_<日期>/`（`reference.pcd` + `site_nav.pgm` + `site_nav.yaml`），再立刻进入 **Step 3 标定 Position A 与待客桌区域**。
