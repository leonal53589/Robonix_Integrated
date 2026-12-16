> **导航提示**：本目录保留早期多机联动示例文档。正式统一的角色配置（工位 A Windows / 工位 B Linux Thor / 移动车）与最新开发规范请直接查看全仓唯一总入口 [../../integration/README.md](../../integration/README.md)。

# 基于 Robonix 的具身导航部署、多机监督与异步控制指南

本文档记录机器人 A（Thor 端 LightNav 具身导航）直接纳入 **Robonix 全托管部署**（`Atlas` + `Soma` + `Executor` + 异步 `embodied_nav` Skill）的实现结构，以及**本机总控（Supervisor）实时监督进度与定点停止 Skill** 的验证步骤。

---

## 1. 升级后的架构与接口

针对多机产线中“**被动待命、总机监看实时进度、随时对单个 Skill 发停止指令**”的需求，`embodied_nav` 已升级为 Robonix 标准异步长任务三件套（兼容 `robonix-executor` 的 `async_poll` / `ControlPlan` 机制）：

1. **`robonix/skill/embodied_nav/navigate`**（[`navigate.v1.toml`](skills/embodied_nav/capabilities/navigate.v1.toml)）
   - 校验 LightNav 就绪状态（含 `.35s` 传感器刷新窗口内的短暂抖动容错），立即返回 `accepted`、`run_id` 与初始态 `RUNNING`。
2. **`robonix/skill/embodied_nav/navigate/status`**（[`status.v1.toml`](skills/embodied_nav/capabilities/navigate/status.v1.toml)）
   - 实时上报标准状态枚举 `state`（`RUNNING` / `SUCCEEDED` / `FAILED` / `CANCELED` / `TIMEOUT`）、当前里程计位姿（`pose_x/y/yaw`）、已行进距离 `travel_m`、线速度 `speed_mps`、前向障碍物距离 `front_obstacle_x_m`、耗时 `elapsed_s` 与可选对端回执 `peer_ack_json`。
3. **`robonix/skill/embodied_nav/navigate/cancel`**（[`cancel.v1.toml`](skills/embodied_nav/capabilities/navigate/cancel.v1.toml)）
   - 按 `run_id`（留空则停止当前活动任务）立刻触发 Thor LightNav 控制台 `POST /api/stop`，在途中急停机器人 A 并将任务置为 `CANCELED`。

---

## 2. Thor 端全托管部署清单

新增部署目录 [`deploy/thor/`](deploy/thor/robonix_manifest.yaml)：

- [`robonix_manifest.yaml`](deploy/thor/robonix_manifest.yaml)：声明 `atlas`（`0.0.0.0:50051`）、`soma`（`0.0.0.0:50091`）、`executor`（`0.0.0.0:50061`）与技能 `embodied_nav`。
- [`soma.yaml`](deploy/thor/soma.yaml) / [`thor_robot.urdf`](deploy/thor/thor_robot.urdf)：机器人 A 的 Soma 本体描述。
- [`boot.sh`](deploy/thor/boot.sh) / [`stop.sh`](deploy/thor/stop.sh)：自动识别 Tailscale IP 设置 `ROBONIX_ADVERTISE_HOST` 后调用 `rbnx boot -v -f robonix_manifest.yaml` 拉起整套 Robonix。

> [!NOTE]
> 由 `rbnx boot` 启动后，`embodied_nav` Skill 会停在 `INACTIVE`（被动待命），首次被 `Executor` 或总机调用时即可运行，且在收到 `Driver(CMD_DEACTIVATE/SHUTDOWN)` 时会自动执行保护性停机。

---

## 3. 推荐两命令 + Web 总控操作方式（取代开多个终端）

只需 **Thor 1 个命令 + 本机 1 个命令 + 浏览器界面** 即可完成全部多机监控、任务下发、进度观察、单点急停与到达回执查看：

### 前置：代码或合约变更后在 Thor 重新构建

```bash
export PATH="$HOME/.cargo/bin:$HOME/.local/bin:$PATH"
cd /home/iml1/robonix
rbnx validate examples/embodied_nav_multi_robot/skills/embodied_nav
rbnx build -p examples/embodied_nav_multi_robot/skills/embodied_nav
```

### 步骤 1（Thor，1 个终端）：一键拉起 LightNav `:8090` 控制台 + 全套 Robonix

```bash
bash /home/iml1/robonix/examples/embodied_nav_multi_robot/deploy/thor/start_all.sh
```
*(若 `:8090` 已提前打开，它会自动复用不重复拉起；也可以加 `--no-console` 仅启动 Robonix。)*

### 步骤 2（Laptop，1 个终端）：一键拉起 `peer_receiver` + 多机 Web 总控台

```bash
bash /home/leona/WorkingSpace/VLA/project/robonix/examples/embodied_nav_multi_robot/scripts/start_web_console.sh
```

启动后在浏览器打开 **`http://127.0.0.1:8099`**（[`index_zh.html`](web/static/index_zh.html)）：
- 可实时看到 **Atlas 注册节点**、**Thor LightNav 就绪阶段（`OFF`/`NEEDS_SCAN`/`READY`）**、**导航实时位姿/里程/速度/障距**、**本机 `peer_receiver` 到达回执历史**与 **Executor RTDL 调度事件**；
- 支持界面切换 **Mock 安全演练 / Live 实车执行**、切换 **Direct Async MCP / Executor RTDL**、激活/待命 Skill，并在行进中随时点击红色 **“立即停止此 Skill (navigate/cancel)”** 按钮急停。
- 如需上实车运行，先经 SSH 端口转发（`ssh -L 8090:127.0.0.1:8090 iml1@100.107.12.25`）在 `http://127.0.0.1:8090` 点启动与 360° 扫描至第 4 步“已就绪”，再回到 `http://127.0.0.1:8099` 选 `Live 实车执行` 下发即可。

### 备选：无界面命令行模式（[`supervisor.py`](scripts/supervisor.py)）

1. **查看全局注册与最新任务状态**：
   ```bash
   ROBONIX_ATLAS=100.107.12.25:50051 \
     /home/leona/WorkingSpace/VLA/project/robonix/.venv/bin/python \
     /home/leona/WorkingSpace/VLA/project/robonix/examples/embodied_nav_multi_robot/scripts/supervisor.py status
   ```
2. **Mock 安全测试实时进度 + 自动中途取消**（零底盘运动）：
   ```bash
   ROBONIX_ATLAS=100.107.12.25:50051 \
     /home/leona/WorkingSpace/VLA/project/robonix/.venv/bin/python \
     /home/leona/WorkingSpace/VLA/project/robonix/examples/embodied_nav_multi_robot/scripts/supervisor.py run \
     --poll-s 0.4 --cancel-after-s 0.5 --task-id "mock-cancel-001"
   ```
3. **通过 Thor `robonix-executor` 下发 RTDL 计划**（由 Executor 自动 2 秒轮询并在 `Ctrl+C` 时发 `ControlPlan(cancel)`）：
   ```bash
   ROBONIX_ATLAS=100.107.12.25:50051 \
     /home/leona/WorkingSpace/VLA/project/robonix/.venv/bin/python \
     /home/leona/WorkingSpace/VLA/project/robonix/examples/embodied_nav_multi_robot/scripts/supervisor.py rtdl-run \
     --task-id "rtdl-mock-001" --instruction "verify executor async orchestration"
   ```
4. **实车真机联调（确认 LightNav 控制台处于 `READY` 后执行；行进中随时 `Ctrl+C` 或另开终端执行 `supervisor.py cancel` 即刻刹停）**：
   ```bash
   ROBONIX_ATLAS=100.107.12.25:50051 \
     /home/leona/WorkingSpace/VLA/project/robonix/.venv/bin/python \
     /home/leona/WorkingSpace/VLA/project/robonix/examples/embodied_nav_multi_robot/scripts/supervisor.py run \
     --live --timeout-s 180 --poll-s 1.0 --task-id "live-sup-001" \
     --instruction "走到正前方的四组机械臂工作台前，在距离机械臂约一米的空地上停下"
   ```
   另开本机终端随时紧急单点停止该 Skill：
   ```bash
   ROBONIX_ATLAS=100.107.12.25:50051 \
     /home/leona/WorkingSpace/VLA/project/robonix/.venv/bin/python \
     /home/leona/WorkingSpace/VLA/project/robonix/examples/embodied_nav_multi_robot/scripts/supervisor.py cancel
   ```

### 步骤 4：停机清理（Thor）

```bash
bash /home/iml1/robonix/examples/embodied_nav_multi_robot/deploy/thor/stop.sh
```
