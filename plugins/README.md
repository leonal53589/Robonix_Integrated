# Robonix_Integrated 插件化架构与开发规范

本仓库采用 **「Robonix 主系统核心 + 顶层声明式配置 + 正交插件层（`Runtime × Policy`）+ 纯底层子模块」** 的分层架构：**同一套代码仓库通过切换顶层角色配置，隔离驱动工位 A（Windows）、工位 B（Linux Thor）、移动小车或离线仿真，并且新增端到端策略（如 RUA / WAM）无需改动任何硬件代码。**

---

## 一、项目三层架构

```text
Robonix_Integrated/
├── configs/                                  # 【L3 顶层角色配置层】决定某台机器启用哪些插件与参数
│   ├── system.yaml
│   └── robots/
│       ├── station_a_windows.yaml            #   工位 A：Partner A Windows + ACT（仅 peer_comm + vla）
│       ├── station_b_dual_piper.yaml         #   工位 B：Partner B Linux Thor + π0.5 APXinf（仅 peer_comm + vla）
│       ├── mobile_thor_candy.yaml            #   移动双臂车：classic + embodied 共享 nav_base + vla + peer_comm
│       └── bench_mock.yaml                   #   零硬件仿真 / CI 验证
│
├── plugins/                                  # 【L2 标准化 Robonix 插件层】
│   ├── vla/                                  #   统一 VLA Skill (robonix/skill/vla/{run,run/status,run/cancel})
│   │   ├── vla_skill/
│   │   │   ├── config.py / runner.py / driver.py
│   │   │   ├── runtimes/                     #     轴 1（OS & 硬件执行端）：linux / windows / mock
│   │   │   ├── policies/                     #     轴 2（System 1 策略客户端）：openpi / act / mock / 未来 rua, wam
│   │   │   └── adapters/                     #     正交组合器 ComposedVlaAdapter + Partner A/B 兼容预设
│   │   └── tests/
│   └── peer_comm/                            #   统一双向多机通讯 Skill (robonix/skill/peer_comm/*)
│
├── integration/                              # 【装配器与验证入口】
│   ├── README.md                             #   全仓唯一项目导航入口
│   ├── plugins/*.yaml                        #   插件依赖 (requires) 与硬件排他锁 (exclusive)
│   ├── manage.py / run.py / task.py / smoke.py
│   └── docs/archive/                         #   历史规划归档
│
└── modules/                                  # 【L1 纯底层算法与硬件 SDK 子模块】（禁止反向嵌套 Robonix）
    ├── SongLing_Arm/                         #   piperx_toolkit / policies/{openpi,act,_template} / deploy / tools / tests
    ├── project_slam/                         #   ODIN1 SLAM / Nav2 传统导航
    ├── Embodied_Navigation/                  #   LightNav 具身导航
    └── piper_sdk/                            #   AgileX PiPER 官方 SDK
```

---

## 二、已注册插件与硬件互斥规则

插件声明位于 [integration/plugins/](../integration/plugins/)：

| 插件名 | 依赖 (`requires`) | 硬件排他锁 (`exclusive`) | 提供 Skill | 职责 |
|---|---|---|---|---|
| `system` | — | — | host: `peer_comm` | Atlas / Soma / Executor 总控底座 |
| `peer_comm` | `system` | — | `peer_comm` | 跨机到位通知、状态查询与取消转发 |
| `nav_base` | `system` | `can_chassis`, `odin1_lidar` | — | ODIN1 定位 + Nav2 底盘与代价地图共享基础层 |
| `classic` | `system`, `nav_base` | — | `classic_nav` | 地图定点导航（与 `embodied` 共享 `nav_base` 共存） |
| `embodied` | `system`, `nav_base` | — | `embodied_nav` | 语言指令具身导航（与 `classic` 共享 `nav_base` 共存） |
| `fixed` | `system` | `arm` | `piper_arm` | 预设关节抬臂动作（与 `vla` 互斥底臂硬件） |
| `vla` | `system` | `arm` | `vla` | 统一双臂 VLA 闭环执行（支持 `runtime × policy_mode` 任意正交组合） |

---

## 三、扩展开发标准流程

### 场景 A：接入全新 System 1 策略模型（例如 RUA / WAM / Diffusion Policy）
**绝不需要新建 `linux_rua` / `win_rua` 两份适配器，也无需碰任何硬件代码：**
1. 在子模块复制脚手架：`cp -r modules/SongLing_Arm/policies/_template modules/SongLing_Arm/policies/rua`，实现训练、WebSocket 推理服务（握手返回全部 6 项严格安全 metadata）与 `client.py`；
2. 在 [plugins/vla/vla_skill/policies/](vla/vla_skill/policies/) 新增 `rua_policy.py`（满足 `PolicyClientFactory` 协议），并在 `policies/__init__.py` 调用 `register_policy_factory("rua", ...)`；
3. 在角色 YAML 中直接正交组合：
   ```yaml
   skill_config:
     vla:
       adapter: auto
       runtime: linux          # 或 windows / mock
       policy_mode: rua        # 只需改策略名与端口
       policy_port: 8003
       allow_execute: false
   ```
4. 在 `plugins/vla/tests/` 补充 `mock + rua` 离线契约单测，再按 Dry-run → 低速实机流程验收。

### 场景 B：新增独立硬件执行端（如新机型机械臂或新 OS 驱动）
在 [plugins/vla/vla_skill/runtimes/](vla/vla_skill/runtimes/) 新增满足 `RobotRuntime` 协议的模块并在 `runtimes/__init__.py` 注册，所有已有策略（OpenPI / ACT / RUA）立即自动复用到新硬件。

### 场景 C：新增全新 Robonix Skill 插件（如视觉检测、新传感器）
1. 在 `plugins/<skill_name>/` 创建标准包（`package_manifest.yaml` + `capabilities/` + `driver.py` + `scripts/{build,start}.sh` + `tests/`）；
2. 在 `integration/plugins/<plugin_name>.yaml` 注册依赖与互斥锁；
3. 在目标 `configs/robots/<role>.yaml` 的 `plugins:` 中启用并跑通 `integration/manage.py check`。

---

## 四、五条开发铁律

1. **禁止在 `modules/*` 中反向嵌套 Robonix**：`modules/` 只放纯机器人驱动、SLAM、采集、模型训练/推理与硬件 SDK；所有 `.srv`/`.toml` 契约与 MCP Driver 放在 `plugins/`。
2. **硬件与策略正交解耦、只改自己职责域**：工位 A/B 的 YAML 不引入导航插件；新策略不修改 `runtimes/`；部署代码严禁反向导入 `ui/`。
3. **保留共享接口向后兼容**：修改 `modules/SongLing_Arm` 共享类（如 `CaptureSession`、`preflight.py`）必须保持参数兼容，提交子模块后主仓库同步 `git add modules/SongLing_Arm`。
4. **物理运动默认双安全锁**：提交进仓库的配置保持 `allow_execute: false`、`allow_motion: false`；`runtime="mock"` 与 `policy_mode="mock"` 严禁驱动实机硬件。
5. **契约先于实现，提交必过离线全量回归**：详见 [integration/README.md](../integration/README.md) 第五节。

> 工位 B（Thor 双臂 CAN、APXinf BF16 服务、Dry-run / 真机 150 Hz 微步调参）实操命令见 [plugins/vla/README.md](vla/README.md)。
