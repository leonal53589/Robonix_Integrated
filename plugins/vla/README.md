# VLA 插件实机部署与调优手册（工位 B / Jetson AGX Thor）

本手册面向 `station_b_dual_piper`（Linux SocketCAN + 3×RealSense D435 + APXinf BF16 推理服务），提供从连接 Thor、拉起双路 CAN、启动模型服务到真机丝滑闭环部署的完整命令速查。

> 架构总览与多角色规范见 [plugins/README.md](../README.md)，能力契约见 [CAPABILITY.md](CAPABILITY.md)。

---

## 1. 本地电脑连接 Thor 与端口转发

```bash
# 1) 若直连网口未自动激活（Ubuntu 本机）
nmcli connection up thor-direct

# 2) 登录 Thor 交互终端（实机跑臂推荐，方便看实时日志和随时 Ctrl+C 急停）
ssh thor

# 3) 可选：仅在本地电脑调用 Thor 上的 APXinf 8000 服务时，另开终端建隧道
ssh -N -L 8000:127.0.0.1:8000 thor
```

---

## 2. 在 Thor 上拉起双路 USB-CAN（SocketCAN）

Ubuntu/Thor 使用内核 `gs_usb` + SocketCAN 将 USB-CAN 适配器映射为 `canX`（波特率 **1 Mbps**）。部署脚本通过 `modules/SongLing_Arm/.work/data-collecting/desktop.json` 中的 **USB 序列号**自动绑定左右臂，不受 `canX` 编号漂移影响。

> 注意：Thor 主板自带 `can0–can3` 为片上 CAN，不是双臂 USB-CAN；需先查带 USB 序列号的接口再拉起。

```bash
# 查看各 canX 对应的 USB 序列号与当前状态
for i in /sys/class/net/can*; do
  [ -e "$i" ] || continue
  n=$(basename "$i")
  usb=$(readlink -f "$i/device/.." 2>/dev/null || true)
  ser=$(cat "$usb/serial" 2>/dev/null || echo "onboard")
  echo "$n -> state=$(cat "$i/operstate") serial=$ser"
done

# 拉起双臂对应的 USB-CAN（按上一步查到的接口名替换 can4 / can5）
sudo ip link set dev can4 up type can bitrate 1000000
sudo ip link set dev can5 up type can bitrate 1000000

# 验证接口已 UP 且能收到 0x2A5~0x2A8 关节/夹爪反馈帧
ip -br link show dev can4 dev can5
candump -n 10 can4
candump -n 10 can5
```

也可从本地电脑一行远程拉起（加 `-t` 以支持 `sudo` 密码输入）：
```bash
ssh -t thor "sudo ip link set dev can4 up type can bitrate 1000000 && sudo ip link set dev can5 up type can bitrate 1000000 && ip -br link show dev can4 dev can5"
```

---

## 3. 在 Thor 上启动 / 检查 APXinf BF16 模型服务

```bash
# 检查 8000 端口与常驻服务
ss -tln | grep ':8000 ' || echo "not listening"
tail -n 30 /tmp/apxinf_robonix_step4999.log 2>/dev/null || true

# 若未运行，从新仓库常驻拉起 Step 4999 BF16 服务（仅监听 127.0.0.1:8000）
cd ~/Robonix_Integrated/modules/SongLing_Arm/vla
nohup ../third_party/APXinf-robo/.venv/bin/python \
  scripts/serve_policy_apxinf.py \
  --model-dir checkpoints/plate_transfer_v1_full_step4999_bf16 \
  --precision bf16 \
  --host 127.0.0.1 \
  --port 8000 \
  --default-prompt "pick up a plate with the left arm, hold it steady, pick up a candy with the right arm and place it on the plate, then transfer the plate to the right" \
  >/tmp/apxinf_robonix_step4999.log 2>&1 </dev/null &
echo $! > /tmp/apxinf_robonix_step4999.pid
```

停止常驻服务：
```bash
kill "$(cat /tmp/apxinf_robonix_step4999.pid)"
```

---

## 4. Dry-Run 与实机闭环部署命令

### 4.1 无上电干跑（先验证相机、CAN 反馈、模型输出与首步偏差）
```bash
cd ~/Robonix_Integrated/modules/SongLing_Arm
.venv-ctrl/bin/python data-collecting/scripts/deploy_openpi_bimanual.py \
  --desktop-config .work/data-collecting/desktop.json \
  --backend sdk --camera-backend realsense \
  --gripper-unit meter --observation-format aloha \
  --host 127.0.0.1 --port 8000 \
  --chunk-size 50 --exec-chunk-size 25 --prefetch-lead-steps 18 --chunk-blend-steps 4 \
  --hz 30 --speed-ratio 40 \
  --profile-timing \
  --prompt "pick up a plate with the left arm, hold it steady, pick up a candy with the right arm and place it on the plate, then transfer the plate to the right"
```
确认开头输出 `Preflight dry-run OK: max_start_joint_diff=...` 小于 `0.5 rad`（约 `28.6°`），且三路相机与双臂反馈正常，按 `Ctrl+C` 结束干跑。

### 4.2 实机上电运行（连贯丝滑推荐参数）
确认工作区清空、双臂不在示教模式、实体急停与 `Ctrl+C` 触手可及后执行：
```bash
cd ~/Robonix_Integrated/modules/SongLing_Arm
.venv-ctrl/bin/python data-collecting/scripts/deploy_openpi_bimanual.py \
  --desktop-config .work/data-collecting/desktop.json \
  --backend sdk --camera-backend realsense \
  --gripper-unit meter --observation-format aloha \
  --host 127.0.0.1 --port 8000 \
  --chunk-size 50 --exec-chunk-size 30 --prefetch-lead-steps 22 --chunk-blend-steps 8 \
  --lowpass-alpha 0.6 --max-joint-delta-rad 0.05 \
  --hz 30 --speed-ratio 60 \
  --profile-timing --execute \
  --prompt "pick up a plate with the left arm, hold it steady, pick up a candy with the right arm and place it on the plate, then transfer the plate to the right"
```
> 运行中随时按 `Ctrl+C` 会触发 `safe_stop()` 低速保持在当前位姿（不会直接失能掉臂）。

---

## 5. 动作连贯 / 丝滑度调参速查

当前默认开启松灵高跟随模式（`high_follow: true`, `mit_mode=0xAD`），该模式下固件会直接高速跟踪 30 Hz 目标点（`--speed-ratio` 基本不作用于高跟随内部速度规划），因此决定连贯丝滑度的核心是控制端 4 个参数：

| 现象（结合 `--profile-timing` 判断） | 根因 | 推荐调整 |
|---|---|---|
| `overruns` 持续上涨、隔 1 秒卡顿一下 | 离散状态长度变化触发 CUDA Graph 重捕获（470–550 ms），超出异步预取提前量 | 增大 `--exec-chunk-size 30 --prefetch-lead-steps 22`（提前量 733 ms，彻底兜住重捕获） |
| `overruns=0`，但换 chunk 处“顿一下/折一下” | 新旧 chunk 预测轨迹在边界处略有分叉，混合窗口太短 | 增大 `--chunk-blend-steps 8`（甚至 `10`；夹爪免混合，不影响开合清晰度） |
| 机械臂行进中有高频微颤/抖动 | 高跟随模式直接放大了 30 Hz 帧间噪声 | 降低 `--lowpass-alpha` 到 `0.55–0.65`（仅滤波 6 轴关节，夹爪不经过 EMA） |
| 偶发动作偏冲/速度太快 | 单步允许最大角增量偏宽 | 收紧 `--max-joint-delta-rad` 到 `0.04–0.05`（30 Hz 下约 `69–86°/s`） |
| 精细操作（如夹糖）响应偏慢/滞后 | 滤波过重或单 chunk 执行过长 | 回调为 `--exec-chunk-size 25 --prefetch-lead-steps 19 --chunk-blend-steps 6 --lowpass-alpha 0.7` |

---

## 6. Robonix 角色清单与离线自检

```bash
cd ~/Robonix_Integrated
PY=modules/SongLing_Arm/.venv-ctrl/bin/python

# 规划 / 渲染工位 B 独立清单
"$PY" integration/manage.py plan -c station_b_dual_piper
"$PY" integration/manage.py render -c station_b_dual_piper

# 离线安全回归测试
"$PY" -m unittest plugins/vla/tests/test_vla_plugin.py plugins/peer_comm/tests/test_peer_comm.py -v
```
