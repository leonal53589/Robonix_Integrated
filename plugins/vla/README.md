# VLA 插件实机部署与调优手册（工位 B / Jetson AGX Thor）

本手册面向 `station_b_dual_piper`（Linux SocketCAN + 3×RealSense D435 + APXinf BF16 推理服务），提供从连接 Thor、拉起双路 CAN、启动模型服务到真机高成功率丝滑部署的完整命令速查。

> 架构总览与多角色规范见 [plugins/README.md](../README.md)，能力契约见 [CAPABILITY.md](CAPABILITY.md)。

---

## 1. 本地电脑连接 Thor 与端口转发

```bash
# 1) 若直连网口未自动激活（Ubuntu 本机）
nmcli connection up thor-direct

# 2) 登录 Thor 交互终端（实机跑臂推荐，方便看实时日志和软件中断退出）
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
ip -br link show type can
candump -n 10 can4
candump -n 10 can5
```

也可从本地电脑一行远程拉起（加 `-t` 以支持 `sudo` 密码输入）：
```bash
ssh -t thor "sudo ip link set dev can4 up type can bitrate 1000000 && sudo ip link set dev can5 up type can bitrate 1000000 && ip -br link show type can"
```

---

## 3. 在 Thor 上启动 / 检查 APXinf BF16 模型服务

> **关键提示**：`--default-prompt` 与客户端 `--prompt` 必须与训练数据集逐字一致！当前 `plate_transfer_v1_full_step4999_bf16` 训练使用的 prompt 为：
> `Pick up the plate from the rack with the left arm and place it flat on the table, then pick up the plate with the right arm and move it to the target area.`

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
  --default-prompt "Pick up the plate from the rack with the left arm and place it flat on the table, then pick up the plate with the right arm and move it to the target area." \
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
  --chunk-size 50 --exec-chunk-size 32 --prefetch-lead-steps 24 --chunk-blend-steps 6 \
  --lowpass-alpha 0.95 --interp-substeps 5 \
  --hz 30 --speed-ratio 100 \
  --print-every 15 --profile-timing \
  --prompt "Pick up the plate from the rack with the left arm and place it flat on the table, then pick up the plate with the right arm and move it to the target area."
```
确认开头输出 `Preflight dry-run OK: max_start_joint_diff=...` 小于 `0.5 rad`（约 `28.6°`），且三路相机与双臂反馈正常，按 `Ctrl+C` 结束干跑。

### 4.2 实机上电运行（拍内 14 维同步线性微步插值参考参数）
确认工作区清空、双臂不在示教模式、**硬件急停开关触手可及**后执行：
```bash
cd ~/Robonix_Integrated/modules/SongLing_Arm
.venv-ctrl/bin/python data-collecting/scripts/deploy_openpi_bimanual.py \
  --desktop-config .work/data-collecting/desktop.json \
  --backend sdk --camera-backend realsense \
  --gripper-unit meter --observation-format aloha \
  --host 127.0.0.1 --port 8000 \
  --chunk-size 50 --exec-chunk-size 32 --prefetch-lead-steps 24 --chunk-blend-steps 6 \
  --lowpass-alpha 0.95 --interp-substeps 5 \
  --hz 30 --speed-ratio 100 \
  --print-every 15 --profile-timing --execute \
  --prompt "Pick up the plate from the rack with the left arm and place it flat on the table, then pick up the plate with the right arm and move it to the target area."
```
> 注意：`Ctrl+C` 仅发起软件退出请求（程序会尝试调用 `safe_stop()` 刷新当前位姿保持指令），**不能替代独立硬件急停开关与物理安全防护**。

---

## 5. 参数作用与平滑/跟踪调参参考

| 参数 | 作用 | 实验参考与调优建议 |
|---|---|---|
| `--prompt` | 任务语言条件，应与训练数据集逐字一致 | 避免随意改写，防止 OOD 文本条件影响策略表现 |
| `--lowpass-alpha` | 6 轴关节 EMA 平滑系数（`1.0` = 关闭；夹爪不经过 EMA） | 经验参考 `0.95`（或 `1.0`）；过小会增加关节相对夹爪开合的等效群延迟，精细抓放需现场对照验证 |
| `--interp-substeps` | 单 30 Hz 控制周期内对 14 维共用比例做线性微步插值（`1..10`，仅支持 `absolute_joint`；`5` → 名义 150 Hz 指令更新率，无跨拍滞后，等效约 0.4 拍周期内群延迟） | 经验参考 `5`（可试 `4–6`）；用于缓和 30 Hz 阶梯指令在高跟随模式下的顿挫，实际更新率受周期剩余预算与通信耗时制约，平滑度与成功率需单变量实机对照验证 |
| `--exec-chunk-size` / `--prefetch-lead-steps` | 差值决定重规划触发间隔，`lead/30s` 是抗重捕获缓冲 | 经验参考 `32 / 24`（800 ms 预取缓冲以缓解 Thor CUDA Graph 重捕获抖动）；也可用 `25 / 18` |
| `--chunk-blend-steps` | 新旧 chunk 切换时的关节线性过渡步数（夹爪免混合） | 经验参考 `6`（边界偏顿可试 `8`，若感觉滞后可回调 `4`） |
| `--max-joint-delta-rad` | 单 30 Hz 步相对实测位置的最大允许关节增量（硬安全限幅，微步亦受此盒约束） | 保持默认 `0.08`；过低会削峰导致快速动作滞后 |
| `--speed-ratio` | 底层 `MotionCtrl_2` 速度百分比 | 熟台验证参考 `100`；首次陌生桌面建议先用 `40` |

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
