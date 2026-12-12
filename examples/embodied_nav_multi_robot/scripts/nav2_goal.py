"""Run inside the navigation container. EOF on stdin requests cancellation."""
import json
import math
import select
import sys
import time

import rclpy
from action_msgs.msg import GoalStatus
from nav2_msgs.action import NavigateToPose
from rclpy.action import ActionClient


def navigate(node, x, y, yaw, timeout):
    client = ActionClient(node, NavigateToPose, "navigate_to_pose")
    deadline = time.monotonic() + timeout

    def interrupted():
        return time.monotonic() >= deadline or bool(select.select([sys.stdin], [], [], 0)[0])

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
