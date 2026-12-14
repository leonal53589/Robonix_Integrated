# Robonix 本地集成指南

在仓库根执行以下命令。Python 3.10+ 和 PyYAML 可完成目录检查和清单生成，无需连接 Thor。

### 按角色顶层配置启动（推荐）

顶层角色配置位于 `configs/robots/`（架构与插件规范详见 [plugins/README.md](../plugins/README.md)，设计背景见 [PLUGIN_ARCHITECTURE_PLAN_ZH.md](./PLUGIN_ARCHITECTURE_PLAN_ZH.md)）：
- `station_a_windows`：工位 A Windows 双臂 ACT（仅 `vla` + `peer_comm`，零导航）
- `station_b_dual_piper`：工位 B Linux 双臂 OpenPI/APXinf（仅 `vla` + `peer_comm`，零导航）
- `mobile_thor_candy`：移动小车（`classic` + `embodied` 共享 `nav_base` 并存 + `vla` + `peer_comm`）
- `bench_mock`：零硬件桌面联调

```bash
python3 integration/manage.py list
python3 integration/manage.py check
python3 integration/manage.py render -c station_b_dual_piper
ROBONIX_ADVERTISE_HOST=127.0.0.1 python3 integration/run.py up -c bench_mock --dry-run
```

### 按插件组合启动

```bash
python3 integration/manage.py plan embodied fixed
python3 integration/manage.py render embodied fixed
```

`render` 将 Thor 的原生启动清单和外部程序参数分别写入 `.artifacts/robot/system+embodied+fixed/robonix_manifest.yaml` 和 `plan.json`。生成的路径相对本次目录，换机后重新生成。选择 `classic vla` 时，系统同时加载 classic_nav 和 vla。生成清单不会启动设备。

## 代码与运行边界

| 选择 | 归属与接口 | 实际运行位置 |
|---|---|---|
| system | Robonix 的 Atlas、Soma、Executor 和 `plugins/peer_comm`（以及 `examples/embodied_nav_multi_robot` 既有 Web/SSE 服务） | Thor 或工位部署系统，多机双向事件与取消联动 |
| nav_base | ODIN1 定位、Nav2 底盘与局部代价地图共享基础层（被 `classic` 与 `embodied` 共同依赖） | Thor |
| classic | 原生 classic_nav 通过 NavigateToPose 使用 modules/project_slam 的 ODIN1、定位和 Nav2 服务（可与 `embodied` 共存） | Thor 的 Ranger 工作空间，默认关闭控制 |
| embodied | 原生 embodied_nav Skill 通过 navigate、status、cancel 调用 8090 上的 LightNav 控制台，可与 `classic` 共享 `nav_base` | Thor |
| fixed | 原生 piper_arm Skill 的 lift、status、cancel。使用 modules/piper_sdk 的 0.7.0a1 | Thor 或独立工位（与 `vla` 互斥底臂硬件） |
| vla | 统一 VLA 插件 [plugins/vla](../plugins/vla)（`mock` / `partner_b_linux_apxinf` / `partner_a_win_act` 三适配器隔离接入 `modules/SongLing_Arm`） | 策略服务器与客户端分进程 |

每个插件在 `integration/plugins/` 下放一个 YAML。文件名用于选择，`requires` 按依赖顺序加载，`exclusive` 标出同一台机器的硬件排他锁（如 `fixed` 与 `vla` 竞争 `arm`，`nav_base` 独占 `can_chassis`/`odin1_lidar`；`classic` 与 `embodied` 通过 `requires: [nav_base]` 共享底盘并存）。不同机器通过 `configs/robots/<role>.yaml` 分别渲染隔离清单。

原生 Skill 仍使用 package_manifest.yaml、capabilities 下的 TOML 和 srv、scripts/build.sh 与 start.sh。新技能按 `plugins/<技能名>` 存放，在 `integration/plugins/` 注册 YAML 并由 `configs/robots/*.yaml` 选择启用。

## 队友协作与插件开发规范

### 1. 我只需要改哪里？

| 任务类型 | 只改哪里（互不干扰） | 不要动什么 |
|---|---|---|
| **Partner A（工位 A / Windows ACT）** | [partner_a_win_act.py](../plugins/vla/vla_skill/adapters/partner_a_win_act.py)、[station_a_windows.yaml](../configs/robots/station_a_windows.yaml)、`modules/SongLing_Arm/act*` | `partner_b_*`、`mobile_thor_candy.yaml`、导航插件 |
| **Partner B（工位 B / Linux OpenPI）** | [partner_b_linux_apxinf.py](../plugins/vla/vla_skill/adapters/partner_b_linux_apxinf.py)、[station_b_dual_piper.yaml](../configs/robots/station_b_dual_piper.yaml)、`modules/SongLing_Arm/vla/` | `partner_a_*`、`station_a_windows.yaml`、共享 `CaptureSession` 兼容签名 |
| **移动小车 / 导航 / 调度** | `configs/robots/mobile_thor_candy.yaml`、`plugins/peer_comm/`、`classic`/`embodied` | 产线 A/B 工位独立策略逻辑 |
| **新增全新 Skill 插件** | 1) 新建 `plugins/<skill>/`（含 `package_manifest.yaml` + `capabilities/` + `driver.py`）<br>2) 新建 `integration/plugins/<plugin>.yaml`<br>3) 加入目标 `configs/robots/<role>.yaml` 的 `plugins:` 列表 | 不修改 Robonix 内核，不在子模块内嵌 `third_party/robonix` |

### 2. 三条硬约束

1. **只改自己插件与自己角色配置**：训练/采集/驱动等底层代码若在 `modules/SongLing_Arm` 内修改，提交子模块后记得在主仓库同步 `git add modules/SongLing_Arm`，并避免破坏共享函数（如 `CaptureSession.__init__`）的既有参数兼容。
2. **契约稳定**：`robonix/skill/vla/run*` 与 `robonix/skill/peer_comm/*` 的 `.srv` / `.toml` 属于跨机接口，新增字段或改名需所有人对齐后再改。
3. **默认安全锁**：提交到仓库的 `configs/robots/*.yaml` 默认保持 `allow_execute: false` / `allow_motion: false`（支持通过 `${PIPER_VLA_ALLOW_EXECUTE:-false}` / `${ROBONIX_VLA_ALLOW_EXECUTE:-false}` 在现场环境按需开启）。

### 3. 提交前自检（零硬件离线可跑）

```bash
python3 integration/manage.py check
python3 integration/manage.py render -c <你的角色名>
PYTHONNOUSERSITE=1 python3 -m unittest discover -s plugins/vla/tests -v
```

## 四项技能统一复测

在独立测试环境使用已安装的 rbnx、uv 和 Python 3.12。先在仓库根目录构建，再按组合启动。两组需分开运行。

```bash
export PATH="$HOME/.cargo/bin:$HOME/.local/bin:$PATH"
app=examples/embodied_nav_multi_robot
for name in classic_nav vla embodied_nav piper_arm peer_receiver; do
    rbnx build -p "$app/skills/$name" || break
done
export ROBONIX_ADVERTISE_HOST=127.0.0.1
python3 integration/run.py boot classic vla
```

另开一个终端，在同一仓库根目录运行。下面的 task 命令默认模拟，查询和取消时将 RUN_ID 替换成 start 的返回值。模拟任务约 0.75 秒就结束，可用 smoke 自动验证取消。

```bash
export PATH="$HOME/.cargo/bin:$HOME/.local/bin:$PATH"
export ROBONIX_ADVERTISE_HOST=127.0.0.1 ROBONIX_ATLAS=127.0.0.1:50051
b=examples/embodied_nav_multi_robot/skills/vla/rbnx-build
export PYTHONPATH="$PWD/$b/codegen/proto_gen"
py="$b/venv/bin/python"
"$py" integration/smoke.py classic vla
"$py" integration/task.py classic start --pose 1 2 0
"$py" integration/task.py classic status --run-id RUN_ID
"$py" integration/task.py classic cancel --run-id RUN_ID
"$py" integration/task.py vla start --text 'pick' --steps 2
python3 integration/run.py shutdown classic vla
```

第一终端改用 `python3 integration/run.py boot embodied fixed`，第二终端执行 `"$py" integration/smoke.py embodied fixed`，结束后执行 `python3 integration/run.py shutdown embodied fixed`。单项入口为 `embodied start --text '到双开门前停下'` 和 `fixed start`。切换组合前先确认旧实例已退出。端口被占用时不要复用其他部署。

| Skill | MCP 契约前缀 | 参数和边界 |
|---|---|---|
| classic | robonix/skill/classic_nav/navigate | map 坐标 x、y 米，yaw 弧度。真实请求需 Executor 激活、部署 allow_nav2 为 true、已有 ranger-odin-navigation 容器和 Nav2 Action 服务。默认关闭 |
| vla | robonix/skill/vla/infer | prompt、steps。加 --policy 连接本机 8000，送入三路黑图与 14 维零状态，返回 result_json.actions，不连接机械臂 |
| embodied | robonix/skill/embodied_nav/navigate | instruction 与可选的到达通知 |
| fixed | robonix/skill/piper_arm/lift | PiPER 关节、相对角度、速度、保持时间 |

各契约追加 /status 或 /cancel，参数为 run_id。新增两个 Skill 每实例只接收一个活动任务，保留最近 64 条记录，超时范围大于 0 到 300 秒。取消被受理后继续查询终态。Nav2 回执只代表 Action 状态，无法证明轮速已归零。失联、超时或取消未确认时需要现场核验。固定动作与具身导航原有硬件接口仍然存在，模拟客户端不应暴露给不受信任的网络。

## 入口与环境

以下命令按角色单独使用，运行前先配好对应环境。仓库不自带编译好的 rbnx、ROS 工作空间、CAN 配置、地图点云、模型、相机标定或策略服务。

- 总控机使用 Robonix Python 环境。运行 `python3 integration/run.py web system`，默认仅监听 127.0.0.1，端口 8099。跨机发布按 [工位联动手册](../examples/embodied_nav_multi_robot/WORKFLOW_HANDOFF_ZH.md) 配置 WEB_HOST 与网络。Web 仍沿用原先的导航与抬臂界面。
- Thor 需要先按 [原生部署指南](../examples/embodied_nav_multi_robot/README_zh.md) 为这个检出构建所选 Skill 和 rbnx。设置 ROBONIX_ADVERTISE_HOST 为 Thor 地址后，使用 `python3 integration/run.py boot embodied fixed`。结束时保持相同环境和参数顺序，执行 `python3 integration/run.py shutdown embodied fixed`。boot 只加载清单，不自动启动模型或下发任务。
- `python3 integration/run.py console embodied` 在 8090 启动禁止运动的管理服务。令牌路径随 modules/results/console 设置。原有 start_all.sh 会启用运动权限且默认指向旧目录，集成入口没有调用它。车端的 ros_sensor_local 应由 modules/Embodied_Navigation/deploy/thor/build_sensor_local.sh 在 modules 下重建，NAV_WORKSPACE 指向已构建的 modules/project_slam。原部署使用 /home/iml1/nav/RANGER_DELTA_Odin1_Nav，详见 [部署文档](../modules/Embodied_Navigation/deploy/thor/README.md)。
- `python3 integration/run.py classic` 仅用于已准备好 Docker、CAN、ROS 安装和地图的 Thor，启动传统导航的无控制模式。它仍会占用传感器。两份 odin_relocalization.yaml 保留开发侧 map.bin 绝对路径，部署时需替换成实际路径。不要在运行具身导航时另启传统导航。
- `python3 integration/run.py vla --prompt 'pick'` 需要本地 127.0.0.1:8000 运行兼容的 OpenPI 策略服务。未启动服务时上游客户端会等待。默认配置见 [vla_mock.yaml](vla_mock.yaml)，单独传 --camera-backend mock 不会覆盖上游逐相机 RealSense 设置。训练入口见 [VLA 说明](../modules/SongLing_Arm/vla/README.md)。现有抬臂是单臂相对关节运动，VLA 客户端按双臂 14 维状态工作，需单独核对真实设备映射。

## 版本与恢复

Robonix 基线 a7ec8606，主分支副本 integration/local，upstream 指向 syswonder/robonix。保留本机协作示例新增的工作流广播和 Windows 文件。导航基线 d78a1ed 及控制台修改，传统导航基线 609d45c 及本地脚本和配置，VLA 基线 50a680b，SDK 基线 b847e53。旧工作区和 Thor 部署都独立保留。modules/project_slam 与 modules/Embodied_Navigation 作为同级目录满足运行脚本的相对路径约定。

`git submodule status --recursive` 显示固定提交。用 `git -C modules/Embodied_Navigation status -sb` 和 `git -C modules/project_slam status -sb` 分别查看开发状态。check 显示 modified 表示子模块还有额外本地变更。修改子模块时先在对应仓库保存版本，再在父仓库更新 gitlink。GitHub 未必包含本地提交，发布前要确认子模块版本可以从相应远端获取。单独复制父仓库的 Git 历史无法保存子模块暂存内容。离线迁移应使用包含 .git 和全部子目录的本地快照，在空目录解包。

传统导航的两个外部依赖仍由 dependencies.repos 固定。离线快照中已提供 ranger_ros2 和稀疏检出的 ranger_delta_description。普通源码检出缺失时，在 modules/project_slam 下用 `vcs import src < dependencies.repos` 恢复。原始地图、权重、环境和历史数据继续独立管理。使用前检查本机配置与 [Thor 部署说明](../modules/project_slam/deploy/thor/README.md) 中的部署要求。

## 离线验证

使用安装了 PyYAML、numpy、Pillow、msgpack、websockets>=14 和 typing_extensions 的 Python 运行 `python3 -m unittest discover -s integration`。测试启动临时回环策略服务，核验实际客户端发送的文字、三路 224×224 RGB 和 14 维状态，返回合成动作。没有实车或模型准确性结论。原生技能的 mock 测试和本机工作流测试位于 examples/embodied_nav_multi_robot。

## 首版验证记录 · 2026-12-12

Thor 独立目录 /home/iml1/Robonix_Integrated_1212，复用已安装的 rbnx 1.1.0-beta.1 和标准契约。测试清单将 Atlas、Executor、Soma 绑定回环端口 51051、51061、51091。启动时使用 rbnx boot --no-update-check。五个包构建成功。

- 本机与 Thor 各通过 9 项 integration 单测。使用上面的 Python 环境执行 `"$py" -m unittest discover -s integration`。
- 两组共四个技能分别经 Atlas 和 MCP 验证模拟成功、查询与取消。额外把 peer_receiver 放入同一回环清单，收到 acknowledged。尚未跨机器验证 Windows 工位。
- VLA 通过真实 SongLing 客户端访问 18120 上的临时模拟策略，返回两步 14 维动作。另有非有限值拒绝测试。未加载训练权重、真实相机或双臂。
- ROS 2 Humble 使用隔离的模拟 ActionServer 与真实 rclpy 客户端，核对目标和取消，返回状态码 4 与 5。未启动实车定位、规划、LightNav 推理或硬件控制。未验证真实 Executor 激活后向运行中底盘派发。
- 测试后已关闭本次服务。复测 ROS 接口可在 Thor 仓库根执行以下命令。

```bash
docker run --rm --network none \
  -v "$PWD/integration/ros_smoke.py:/check.py:ro" \
  -v "$PWD/examples/embodied_nav_multi_robot/scripts/nav2_goal.py:/goal.py:ro" \
  --entrypoint bash ranger-odin:humble-arm64 \
  -c 'source /opt/ros/humble/setup.bash && python3 /check.py /goal.py'
```

## 发布顺序

本地开发分支 integration/local，origin 预设为 leonal53589/Robonix_Integrated，upstream 保留原仓库且本地禁用向其推送。个人仓库需先创建并确认权限。两个导航模块的本地版本为 516bedb 和 56067f1。发布前核对地图和实验数据的可见范围。若现有导航远端不适合存放这些数据，应改用个人私有远端并更新 .gitmodules。确认可发布后按顺序操作，不强推。

```bash
git -C modules/Embodied_Navigation push -u origin integration/local
git -C modules/project_slam push -u origin integration/local
git push --recurse-submodules=check -u origin integration/local
git push origin integrated-v0.1.0
```

新仓库在 GitHub 上将 integration/local 设为默认分支即可。其他机器使用 git clone --recurse-submodules 获取，另按上文恢复 vendor 依赖。
