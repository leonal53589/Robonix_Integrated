> **导航提示**：本目录为早期单臂 SSE 订阅联动示例。正式 Windows 双臂 ACT 部署与工位 A 配置请查看 [../../../integration/README.md](../../../integration/README.md) 与 [../../../modules/SongLing_Arm/policies/act/README.md](../../../modules/SongLing_Arm/policies/act/README.md)。

# Windows 端（工位 B 固定 PiPER 机械臂）部署与订阅说明

本目录可整份复制到伙伴的 **Windows 电脑** 上直接运行，包含两件事：
1. [`piper_windows_arm.py`](piper_windows_arm.py)：基于 AgileX `piper_sdk` 的跨平台安全控制代码（使用 `can_auto_init=False` + `CreateCanBus(..., judge_flag=False)`，绕开 Linux `/sys/class/net` 检查，原生支持 Windows）。
2. [`subscribe_and_run.py`](subscribe_and_run.py)：零额外依赖（仅 Python 标准库）的订阅/监听桥接程序，收到移动机器人 A **“具身导航 + 从臂动作完成”** 后自动触发固定机械臂或调用 Windows 上的 Robonix/VLA 脚本。

---

## 1. 安装依赖（Windows PowerShell / Conda 环境）

```powershell
cd partner_windows
pip install -r requirements.txt
```

> [!NOTE]
> - **如果是 `gs_usb`（如烛光/OpenMoko USB-CAN）**：Windows 原生使用需确保设备通过 Zadig 绑定了 `WinUSB` 驱动并安装 `gs-usb`；**也可以在 WSL2 Ubuntu 中直接用 `socketcan`（`--bustype socketcan --channel can0`）**。
> - **如果是串口转 CAN（`slcan`）**：直接传 `--bustype slcan --channel COM5`（按设备管理器实际 COM 口）。
> - **先做“零硬件”联调验证**：任何命令加上 `--mock` 即可在不接机械臂的情况下验证全部联调逻辑。

---

## 2. 单机测试固定机械臂（PiPER SDK）

```powershell
# 1) 只读探针（确认能读到机械臂关节角与 ctrl_mode）
python piper_windows_arm.py --bustype gs_usb --channel 0 --probe

# 2) Mock 演练（不动实机）
python piper_windows_arm.py --mock --joint 2 --delta-deg 15

# 3) 实机小幅安全测试（J2 相对当前位置 +15°，15% 低速，若处于示教模式 0x02 会自动拒绝执行）
python piper_windows_arm.py --bustype gs_usb --channel 0 --joint 2 --delta-deg 15 --speed-pct 15
```

---

## 3. 订阅机器人 A 完成事件并自动启动下一组任务

假设控制端运行在 IP `100.93.126.50`（或同局域网 IP）且端口 `8099`：

### 方式 A（推荐）：实时订阅 SSE 完成事件流（无需改动网络组播/ROS 域）

```powershell
# 先用 --mock 演练（收到完成信号只打印并模拟触发）
python subscribe_and_run.py --mode sse --url http://100.93.126.50:8099/api/completions/stream --mock

# 确认链路没问题后，去掉 --mock 改接实机：
python subscribe_and_run.py --mode sse --url http://100.93.126.50:8099/api/completions/stream --bustype gs_usb --channel 0 --joint 2 --delta-deg 15
```

### 方式 B：联动触发 Windows 本机已有的 Robonix / VLA 命令

如果你在 Windows 上已有自己的 Robonix skill 或 VLA 推理脚本，只需加 `--exec-cmd`：

```powershell
python subscribe_and_run.py `
  --mode sse `
  --url http://100.93.126.50:8099/api/completions/stream `
  --exec-cmd "python your_windows_vla_or_robonix_trigger.py"
```

触发时会自动把完整的机器人 A 完成 JSON 放在环境变量 `ROBONIX_HANDOFF_EVENT_JSON` 中传给你的脚本。

### 方式 C：被动 Webhook 接收（如果由机器人 A 主动 POST 推送到 Windows）

```powershell
python subscribe_and_run.py --mode webhook --port 8100 --mock
```
然后机器人 A 侧传参 `--webhook-url http://<Windows-IP>:8100/api/handoff` 即可。
