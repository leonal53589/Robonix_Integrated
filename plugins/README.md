# Robonix_Integrated 插件化架构与开发规范

本仓库采用 **「Robonix 主系统核心 + 顶层声明式配置 + 插件化 Skill/适配器 + 底层独立子模块」** 的三层插件式架构（对标 `configs -> plugins -> modules` 控制解耦思路）：**同一套代码仓库通过切换顶层角色配置，隔离驱动工位双臂、移动底盘或联调仿真。**

此后在本仓库上新增或修改任何功能模块、算法后端与硬件平台，**必须严格遵循本规范**。

---

## 一、项目三层架构

```text
Robonix_Integrated/
├── configs/                       # 【第 1 层：顶层角色配置层】（决定某台机器启动什么）
│   ├── system.yaml                # 全局默认服务与角色索引
│   └── robots/
│       ├── station_a_windows.yaml     # 工位 A：Partner A Windows ACT（仅 peer_comm + vla）
│       ├── station_b_dual_piper.yaml  # 工位 B：Partner B Linux OpenPI（仅 peer_comm + vla）
│       ├── mobile_thor_candy.yaml     # 移动小车：classic + embodied 共享 nav_base + vla + peer_comm
│       └── bench_mock.yaml            # 桌面零硬件仿真 / CI 验证
│
├── plugins/                       # 【第 2 层：统一 Robonix 插件与多后端适配器】
│   ├── vla/                       # 统一 VLA Skill (robonix/skill/vla/*)
│   │   ├── package_manifest.yaml
│   │   ├── capabilities/          # .srv IDL 与 .v1.toml 契约
│   │   ├── vla_skill/
│   │   │   ├── config.py / runner.py / driver.py
│   │   │   └── adapters/          # 后端隔离：mock / partner_b_linux_apxinf / partner_a_win_act
│   │   ├── scripts/{build.sh, start.sh}
│   │   └── tests/
│   └── peer_comm/                 # 统一双向多机通讯 Skill (robonix/skill/peer_comm/*)
│
├── examples/embodied_nav_multi_robot/
│   └── skills/{classic_nav,embodied_nav,piper_arm}   # 既有导航与预设抬臂 Skill
│
├── integration/                   # 【第 2.5 层：插件依赖调度与清单生成器】
│   ├── plugins/*.yaml             # 插件能力清单、依赖 (requires) 与硬件互斥锁 (exclusive)
│   ├── zones/lab_scene.yaml       # 实验室区域与工位先验标定
│   ├── manage.py                  # 检查依赖、校验子模块/契约、按角色渲染独立 robonix_manifest.yaml
│   └── run.py                     # 按角色/插件运行与生命周期控制（up / down / plan / render）
│
└── modules/                       # 【第 3 层：纯底层算法与硬件 SDK 子模块】（禁止反向嵌套 Robonix）
    ├── SongLing_Arm/              # 双臂采集 / 训练 / OpenPI & APXinf & ACT / Windows & Linux 控制
    ├── project_slam/              # ODIN1 SLAM / Nav2 传统导航
    ├── Embodied_Navigation/       # LightNav 具身导航控制台与桥接
    └── piper_sdk/                 # PiPER 机械臂通信 SDK
```

---

## 二、已注册插件与硬件互斥规则

插件声明位于 [integration/plugins/](../integration/plugins/)：

| 插件名 | 依赖 (`requires`) | 硬件排他锁 (`exclusive`) | 提供 Skill (`thor_skills` / `host_skills`) | 职责 |
|---|---|---|---|---|
| `system` | — | — | host: `peer_comm` | Atlas / Soma / Executor 总控底座 |
| `peer_comm` | `system` | — | `peer_comm` | 跨机到位通知、状态查询与取消转发 |
| `nav_base` | `system` | `can_chassis`, `odin1_lidar` | — | ODIN1 定位 + Nav2 底盘与代价地图共享基础层 |
| `classic` | `system`, `nav_base` | — | `classic_nav` | 地图定点导航（可与 `embodied` 并存） |
| `embodied` | `system`, `nav_base` | — | `embodied_nav` | 语言指令具身导航（可与 `classic` 并存） |
| `fixed` | `system` | `arm` | `piper_arm` | 预设关节抬臂动作（与 `vla` 互斥） |
| `vla` | `system` | `arm` | `vla` | 统一双臂 VLA 推理与闭环执行（三后端适配器） |

> **关键设计**：`classic` 与 `embodied` 通过共同声明 `requires: [nav_base]` **共享底盘，不再互相冲突**；物理排他仅绑定到真实硬件资源（如 `can_chassis`、`odin1_lidar`、`arm`）。

---

## 三、开发一个插件的标准流程（严格遵循 4 步）

### 场景 A：为现有 Skill 增加新算法/新硬件后端（如 VLA 新策略或新系统机械臂）
不要新建顶层 Skill 契约，也不要修改他人适配器，直接在对应插件的 `adapters/` 下扩展：
1. 在 `plugins/vla/vla_skill/adapters/` 新增一个继承/满足 [`PolicyBackendAdapter`](vla/vla_skill/adapters/base.py) 协议的文件（如 `my_new_adapter.py`），实现 `check_ready` / `build_env` / `build_policy` / `build_smoother`（必要时可提供外部进程闭环 `run_live_if_needed`）。
2. 在 [adapters/__init__.py](vla/vla_skill/adapters/__init__.py) 与 [config.py](vla/vla_skill/config.py) 的 `ADAPTER_ALIASES` 注册适配器名。
3. 在自己的 `configs/robots/<role>.yaml` 中指定 `skill_config.vla.adapter: <你的适配器>`。
4. 在 `plugins/vla/tests/` 补充离线单元测试，不得影响其他适配器测试。

### 场景 B：从零新增一个独立 Robonix 插件（如视觉检测、新传感器或夹爪技能）
1. **建立 Skill 包**：在仓库根 `plugins/<skill_name>/` 创建标准包目录：
   ```text
   plugins/<skill_name>/
   ├── package_manifest.yaml          # package.name = robonix.skill.<skill_name>，列出全部 capabilities
   ├── capabilities/
   │   ├── lib/<skill_name>/srv/*.srv # ROS/MCP 接口 IDL
   │   └── skill/<skill_name>/*.v1.toml # 必须与 package_manifest capabilities 一一对应
   ├── <pkg_dir>/driver.py            # 使用 robonix_api.Skill 暴露 @skill.mcp 接口
   ├── scripts/{build.sh,start.sh}    # build.sh 调用 rbnx codegen --mcp；start.sh 启动 driver
   └── tests/                         # 零硬件可运行的单元测试
   ```
2. **注册集成插件声明**：在 `integration/plugins/<plugin_name>.yaml` 编写声明（参考 [peer_comm.yaml](../integration/plugins/peer_comm.yaml) 或 [vla.yaml](../integration/plugins/vla.yaml)），明确 `requires`、`exclusive`（如有独占硬件）、`modules`、`files`、`thor_skills` 与默认安全 `skill_config`。
3. **接入机器人角色配置**：在目标 `configs/robots/<role>.yaml` 的 `plugins:` 中加入 `<plugin_name>`，并在 `skill_config.<skill_name>` 写入该角色参数。不要修改其他角色的 YAML。
4. **本地自检与渲染验证**：运行下方检验命令全部通过后方可提交。

---

## 四、五条开发铁律

1. **禁止在 `modules/*` 中反向嵌套 Robonix**：`modules/` 只放纯机器人驱动、SLAM、模型训练与硬件 SDK，任何 `Robonix` Skill 包装、`.srv`/`.toml` 契约与 MCP Driver 一律放在 `plugins/`。
2. **强隔离，只改自己插件与自己角色配置**：工位 A/B 的 YAML 不允许引入任何导航插件，各适配器相互独立导入，不得把局部硬件依赖（如 `pyrealsense2`、`can`、`gs_usb`）硬放到全仓启动必选路径。
3. **保留共享 SDK 接口向后兼容**：如在 `modules/SongLing_Arm` 等共享子模块修改公共类（例如 `CaptureSession`），必须保持已有参数/调用方兼容，提交子模块后主仓库同步执行 `git add modules/<name>` 更新 gitlink。
4. **物理运动必须默认关闭双安全锁**：提交进仓库的 `configs/robots/*.yaml` 一律保持 `allow_execute: false`、`allow_motion: false`（可结合 `${VAR:-false}` 占位符支持现场环境变量覆盖）；只有配置锁与单次调用参数同时为 `true` 才允许驱动真机。
5. **契约先于实现，提交必过 `manage.py check`**：公共能力命名 `robonix/skill/<skill>/<action>` 必须先对齐接口再变更；每次提交前必须在仓库根目录运行检查与单测。

---

## 五、常用命令速查

```bash
# 1. 查看全部已注册插件与机器人角色
python3 integration/manage.py list

# 2. 校验所有插件依赖、互斥规则、子模块 gitlink、文件完整性与角色清单
PYTHONNOUSERSITE=1 python3 integration/manage.py check

# 3. 为指定角色生成隔离运行清单 (.artifacts/robot/<role>/robonix_manifest.yaml)
PYTHONNOUSERSITE=1 python3 integration/manage.py render -c station_a_windows
PYTHONNOUSERSITE=1 python3 integration/manage.py render -c station_b_dual_piper
PYTHONNOUSERSITE=1 python3 integration/manage.py render -c mobile_thor_candy
PYTHONNOUSERSITE=1 python3 integration/manage.py render -c bench_mock

# 4. 零硬件干跑与离线单元测试
ROBONIX_ADVERTISE_HOST=127.0.0.1 python3 integration/run.py up -c bench_mock --dry-run
PYTHONNOUSERSITE=1 python3 -m unittest discover -s plugins/vla/tests -v
PYTHONNOUSERSITE=1 python3 -m unittest discover -s plugins/peer_comm/tests -v
PYTHONPATH=integration PYTHONNOUSERSITE=1 python3 -m unittest -v test_profiles test_robot_configs test_jobs
```

> 工位 B（Thor 双臂 CAN 拉起、APXinf BF16 服务启动、Dry-run / 真机丝滑调参）实操命令见 [plugins/vla/README.md](vla/README.md)。
