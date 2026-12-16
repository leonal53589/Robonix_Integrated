> **导航提示**：本文件为早期单机联调记录（当时将 Windows 端暂称“工位 B”）。当前全仓正式角色命名统一为 **工位 A = Windows (`station_a_windows.yaml`)、工位 B = Linux Thor (`station_b_dual_piper.yaml`)**，请以总入口 [../../integration/README.md](../../integration/README.md) 为准。

# 移动机器人 A（具身导航 + 从臂）与工位 B（Windows 固定机械臂）联动使用手册

本文档精简说明两件事：
1. 如何在机器人 A（Thor + 本机总控）运行 **“具身导航 + 机械臂控制 + 对外完成广播”** 这一组完整任务；
2. 如何在另一台电脑（伙伴的 **Windows 电脑** / 独立 Robonix）**部署 PiPER SDK 运动代码** 并 **订阅上述完成接口**，在收到完成消息后启动下一组机械臂任务。

> **为什么不用 ROS 2 DDS 跨机订阅？**<br>
> LightNav 在 Thor 上运行于 `ROS_LOCALHOST_ONLY=1` 隔离域，且跨 Windows/Linux、校园网（禁用 UDP 组播）及 Tailscale 时，ROS 2 DDS 发现极易失联。因此本工程在总控层原生内置了 **TCP/HTTP SSE 实时事件流 + 可选 HTTP Webhook + 可选跨机 Robonix MCP**，直接穿透局域网与 Tailscale。

---

## 一、总体架构与完成事件格式

```text
[Thor: LightNav + Robonix (embodied_nav + piper_arm)]
                 │  (1) 具身导航到点  ->  (2) can0 从臂抬起
                 ▼
[总控 Supervisor (:8099)]  ── 广播 robot_a_task_completed ──▶  [Windows 端 (工位 B)]
   ├─ GET /api/completions/stream (SSE 实时订阅)                 ├─ subscribe_and_run.py
   ├─ GET /api/completions?after_seq=0 (JSON 轮询)               ├─ piper_windows_arm.py (SDK)
   ├─ 可选 POST Webhook (--webhook-url)                          └─ 或触发 Windows Robonix/VLA
   └─ 可选 跨 Atlas MCP (--partner-atlas <win-ip>:50051)
```

机器人 A 完成两段任务后，对外发出标准化 JSON 事件：

```json
{
  "seq": 1,
  "event_id": "evt-xxxxxxxxxxxx",
  "event_type": "robot_a_task_completed",
  "task_id": "live-seq-001",
  "source_robot_id": "robot_a_thor",
  "status": "SUCCEEDED",
  "ok": true,
  "nav": { "run_id": "...", "state": "SUCCEEDED", "travel_m": 3.78, "pose": {"x": 3.73, "y": -0.52, "yaw": -0.17} },
  "arm": { "run_id": "...", "state": "SUCCEEDED", "can_interface": "can0", "joint_index": 2, "lift_delta_deg": 25.0 },
  "message": "Robot A completed nav (...) and arm (...); Station B may begin."
}
```

---

## 二、如何运行机器人 A（具身导航 + 从臂 + 对外发布接口）

### 1. 启动 Thor 端 Robonix
*(若需真车底盘运动，请先按实车流程把 LightNav `:8090` 启动并扫描至 `READY`；仅做 Mock 联调则跳过 `8090`)*

```bash
ssh iml1@100.107.12.25 \
  'bash /home/iml1/robonix/examples/embodied_nav_multi_robot/deploy/thor/boot.sh'
```

### 2. 启动本机总控台（提供 `:8099` 对外订阅接口）

```bash
bash /home/leona/WorkingSpace/VLA/project/robonix/examples/embodied_nav_multi_robot/scripts/start_web_console.sh
```
*(默认监听 `0.0.0.0:8099`，局域网与 Tailscale 对端电脑均可直接访问；浏览器打开 `http://127.0.0.1:8099`。)*

### 3. 触发“具身导航 + 从臂”整组任务（以下任选一种）

- **方式 1：Web 界面（`http://127.0.0.1:8099`）**
  - “到点后任务 2” 选 `到达后自动抬起从臂一段`，选 `Mock` 或 `Live`，点击 **“下发任务（含联动流程）”**。
  - 任务 1 与任务 2 **全部完成后**，会自动写入完成队列并推送给所有 SSE 订阅端（及可选 Webhook / 对端 Atlas）。

- **方式 2：命令行 [`supervisor.py`](scripts/supervisor.py)**
  ```bash
  # Mock 演练整组流程并自动向本地 :8099 SSE 接口广播完成事件：
  ROBONIX_ATLAS=100.107.12.25:50051 \
    /home/leona/WorkingSpace/VLA/project/robonix/.venv/bin/python \
    /home/leona/WorkingSpace/VLA/project/robonix/examples/embodied_nav_multi_robot/scripts/supervisor.py \
    nav-and-lift \
    --task-id "seq-mock-001" \
    --arm-delta-deg 25

  # 真车实跑（需 LightNav :8090 已 READY）+ 自动对外广播：
  ROBONIX_ATLAS=100.107.12.25:50051 \
    /home/leona/WorkingSpace/VLA/project/robonix/.venv/bin/python \
    /home/leona/WorkingSpace/VLA/project/robonix/examples/embodied_nav_multi_robot/scripts/supervisor.py \
    nav-and-lift --live \
    --instruction "走到正前方的白色桌子前，在距离桌子约一米的空地上停下" \
    --arm-can can0 --arm-joint 2 --arm-delta-deg 25 --arm-speed-pct 20
  ```

> [!TIP]
> 如需点对点跨两个 Robonix 主动调用对端 MCP Skill，只需追加参数：<br>
> `--partner-atlas <Windows或对端IP>:50051 --partner-contract robonix/skill/peer_receiver/notify_arrival`；<br>
> 如需主动 HTTP POST 推送，追加 `--webhook-url http://<Windows-IP>:8100/api/handoff`。

---

## 三、在另一台电脑（Windows 伙伴端）部署机械臂控制并订阅完成信号

将 [`partner_windows/`](partner_windows/README_zh.md) 目录整个复制到伙伴的 **Windows 电脑**：

1. **安装 PiPER SDK（Windows）**
   ```powershell
   cd partner_windows
   pip install -r requirements.txt
   ```
   [`piper_windows_arm.py`](partner_windows/piper_windows_arm.py) 使用 `C_PiperInterface_V2(can_auto_init=False)` + `CreateCanBus(..., judge_flag=False)`，已绕开 `piper_sdk` 默认的 Linux `/sys/class/net` 检查，可直接用 Windows `gs_usb` / `slcan`（或 WSL2 `socketcan`）控制固定机械臂。

2. **单机验证机械臂运动**
   ```powershell
   python piper_windows_arm.py --mock --joint 2 --delta-deg 15
   # 实机（按实际接口选 gs_usb 通道 0 或 slcan COM口）：
   python piper_windows_arm.py --bustype gs_usb --channel 0 --joint 2 --delta-deg 15 --speed-pct 15
   ```

3. **订阅机器人 A 的任务完成流，并自动启动工位 B 动作**
   *(把 `100.93.126.50` 替换为运行总控台的机器实际 Tailscale / 局域网 IP)*
   ```powershell
   # 先 --mock 联调测试（收到机器人 A 完成通知后打印并模拟动臂）：
   python subscribe_and_run.py --mode sse --url http://100.93.126.50:8099/api/completions/stream --mock

   # 联调通过后换为控制 Windows 真实固定机械臂：
   python subscribe_and_run.py --mode sse --url http://100.93.126.50:8099/api/completions/stream --bustype gs_usb --channel 0 --joint 2 --delta-deg 15

   # 或者触发 Windows 上的 Robonix / VLA 脚本（完整 JSON 通过环境变量 ROBONIX_HANDOFF_EVENT_JSON 传入）：
   python subscribe_and_run.py --mode sse --url http://100.93.126.50:8099/api/completions/stream --exec-cmd "python run_windows_vla_skill.py"
   ```

4. **随时在命令行手工查看最新完成事件（验证接口连通性）**
   ```powershell
   curl http://100.93.126.50:8099/api/completions?after_seq=0
   ```
