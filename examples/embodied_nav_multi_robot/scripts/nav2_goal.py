"""Run inside the navigation container. EOF on stdin requests cancellation."""
import json
import math
import os
import select
import sys
import time

import numpy as np
import rclpy
from action_msgs.msg import GoalStatus
from geometry_msgs.msg import Twist
from nav2_msgs.action import NavigateToPose
from rclpy.action import ActionClient
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from rclpy.time import Time
from scipy.spatial.transform import Rotation
from sensor_msgs.msg import PointCloud2
from std_msgs.msg import String
from tf2_ros import Buffer, TransformListener


def _station_a_xy():
    raw = os.getenv("ROBONIX_STATION_A_XY", "2.5327,3.1290")
    parts = [float(p.strip()) for p in raw.split(",")]
    return parts[0], parts[1]


def _rear_blocked(cloud_msg, tf_buf, back_reach):
    if cloud_msg is None:
        return True, "no lidar cloud"
    try:
        tf_lidar = tf_buf.lookup_transform("base_link", "lidar", Time())
    except Exception as exc:
        return True, f"lidar TF missing ({exc})"
    fields = {f.name: f for f in cloud_msg.fields if f.name in ("x", "y", "z")}
    endian = ">" if cloud_msg.is_bigendian else "<"
    dtype = np.dtype({
        "names": ["x", "y", "z"],
        "formats": [endian + "f4", endian + "f4", endian + "f4"],
        "offsets": [fields["x"].offset, fields["y"].offset, fields["z"].offset],
        "itemsize": cloud_msg.point_step,
    })
    arr = np.frombuffer(cloud_msg.data, dtype=dtype, count=cloud_msg.width * cloud_msg.height)
    xyz = np.column_stack((arr["x"], arr["y"], arr["z"])).astype(np.float64)
    xyz = xyz[np.isfinite(xyz).all(axis=1) & (xyz != 0).any(axis=1)]
    p, q = tf_lidar.transform.translation, tf_lidar.transform.rotation
    pts = Rotation.from_quat([q.x, q.y, q.z, q.w]).apply(xyz) + [p.x, p.y, p.z]
    band = pts[(pts[:, 2] >= 0.12) & (pts[:, 2] <= 1.35)]
    hits = band[(band[:, 0] >= -back_reach) & (band[:, 0] <= -0.24) & (np.abs(band[:, 1]) <= 0.25)]
    if len(hits) >= 3:
        return True, f"{len(hits)} rear hits within x>=-{back_reach:.2f}m"
    return False, ""


def _undock_if_from_station_a(node, goal_x, goal_y, interrupted):
    undock_dist = float(os.getenv("ROBONIX_STATION_A_UNDOCK_M", "0.15"))
    if undock_dist <= 0.0:
        return True, ""
    ax, ay = _station_a_xy()
    if math.hypot(goal_x - ax, goal_y - ay) <= 0.30:
        return True, ""

    tf_buf = Buffer()
    TransformListener(tf_buf, node)
    state = {"cloud": None, "guard": ""}
    qos_be = QoSProfile(depth=1, reliability=ReliabilityPolicy.BEST_EFFORT)
    qos_tl = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)
    node.create_subscription(PointCloud2, "/odin1/cloud_raw", lambda m: state.__setitem__("cloud", m), qos_be)
    node.create_subscription(String, "/navigation_velocity_guard/state", lambda m: state.__setitem__("guard", m.data), qos_tl)
    cmd_pub = node.create_publisher(Twist, "/cmd_vel", 1)

    tf_map = None
    wait_until = time.monotonic() + 3.0
    while time.monotonic() < wait_until:
        if interrupted():
            return False, "canceled before undock"
        rclpy.spin_once(node, timeout_sec=0.05)
        try:
            tf_map = tf_buf.lookup_transform("map", "base_link", Time())
        except Exception:
            pass
        if tf_map is not None and state["cloud"] is not None:
            break
    if tf_map is None:
        return False, "map -> base_link TF missing for Station A undock check"

    tr0 = tf_map.transform.translation
    if math.hypot(tr0.x - ax, tr0.y - ay) > 0.25:
        return True, ""

    blocked, reason = _rear_blocked(state["cloud"], tf_buf, 0.28 + undock_dist + 0.05)
    if blocked:
        return False, f"Station A undock blocked ({reason})"

    move_deadline = time.monotonic() + 8.0
    guard_since = None
    try:
        while time.monotonic() < move_deadline:
            if interrupted():
                return False, "canceled during Station A undock"
            tick_end = time.monotonic() + 0.05
            rclpy.spin_once(node, timeout_sec=0.01)
            blocked, reason = _rear_blocked(state["cloud"], tf_buf, 0.36)
            if blocked:
                return False, f"Station A undock aborted ({reason})"
            if state["guard"] == "near obstacle":
                guard_since = guard_since or time.monotonic()
                if time.monotonic() - guard_since > 0.40:
                    return False, "Station A undock aborted (velocity_guard near obstacle)"
            else:
                guard_since = None
            try:
                tf_now = tf_buf.lookup_transform("map", "base_link", Time()).transform.translation
            except Exception:
                while time.monotonic() < tick_end:
                    rclpy.spin_once(node, timeout_sec=0.01)
                continue
            if math.hypot(tf_now.x - tr0.x, tf_now.y - tr0.y) >= undock_dist - 0.005:
                return True, ""
            cmd = Twist()
            cmd.linear.x = -0.05
            cmd_pub.publish(cmd)
            while time.monotonic() < tick_end:
                rclpy.spin_once(node, timeout_sec=0.01)
        return False, "Station A undock timed out"
    finally:
        for _ in range(5):
            cmd_pub.publish(Twist())
            time.sleep(0.03)


def navigate(node, x, y, yaw, timeout):
    client = ActionClient(node, NavigateToPose, "navigate_to_pose")
    deadline = time.monotonic() + timeout

    def interrupted():
        return time.monotonic() >= deadline or bool(select.select([sys.stdin], [], [], 0)[0])

    ok, undock_err = _undock_if_from_station_a(node, x, y, interrupted)
    if not ok:
        return ("CANCELED" if "canceled" in undock_err else "FAILED"), undock_err

    while not client.wait_for_server(timeout_sec=.1):
        if interrupted():
            return "FAILED", "Nav2 unavailable, no goal sent"
    if interrupted():
        return "CANCELED", "no goal sent"
    goal = NavigateToPose.Goal()
    goal.pose.header.frame_id = "map"
    goal.pose.header.stamp = node.get_clock().now().to_msg()
    pose = goal.pose.pose
    pose.position.x, pose.position.y = x, y
    pose.orientation.z, pose.orientation.w = math.sin(yaw / 2), math.cos(yaw / 2)
    pending = client.send_goal_async(goal)
    rclpy.spin_until_future_complete(node, pending, timeout_sec=4.)
    if not pending.done():
        return "FAILED", "goal acknowledgement unknown, verify stop locally"
    handle = pending.result()
    if not handle.accepted:
        return "FAILED", "goal rejected"
    result = handle.get_result_async()
    while not result.done():
        if interrupted():
            handle.cancel_goal_async()
            rclpy.spin_until_future_complete(node, result, timeout_sec=2.)
            if not result.done():
                return "FAILED", "cancel unconfirmed, verify stop locally"
            break
        rclpy.spin_once(node, timeout_sec=.05)
    status = result.result().status
    state = {GoalStatus.STATUS_SUCCEEDED: "SUCCEEDED", GoalStatus.STATUS_CANCELED: "CANCELED"}
    return state.get(status, "FAILED"), f"Nav2 action status {status}"


if __name__ == "__main__":
    rclpy.init(args=[])
    node = rclpy.create_node("robonix_classic_goal")
    try:
        state, detail = navigate(node, *map(float, sys.argv[1:]))
        print(json.dumps(dict(state=state, detail=detail)))
    finally:
        node.destroy_node()
        rclpy.shutdown()
