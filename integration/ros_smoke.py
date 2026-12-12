"""Run only in a disposable Humble container with --network none and no devices."""
import json
import os
import subprocess
import sys
import threading
import time

import rclpy
from nav2_msgs.action import NavigateToPose
from rclpy.action import ActionServer, CancelResponse
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.executors import MultiThreadedExecutor

if os.listdir("/sys/class/net") != ["lo"]:
    sys.exit("requires isolated loopback only")
rclpy.init()
node = rclpy.create_node("test_nav2")
ready = threading.Event()


def execute(handle):
    pose = handle.request.pose
    if pose.header.frame_id != "map" or pose.pose.position.x != 1. or pose.pose.orientation.w != 1.:
        handle.abort()
    elif pose.pose.position.y == 0.:
        handle.succeed()
    else:
        ready.set()
        for _ in range(100):
            if handle.is_cancel_requested:
                handle.canceled()
                break
            time.sleep(.05)
        else:
            handle.abort()
    return NavigateToPose.Result()


server = ActionServer(node, NavigateToPose, "navigate_to_pose", execute_callback=execute,
                      callback_group=ReentrantCallbackGroup(), cancel_callback=lambda _: CancelResponse.ACCEPT)
executor = MultiThreadedExecutor(num_threads=3)
executor.add_node(node)
threading.Thread(target=executor.spin, daemon=True).start()
try:
    for y, state in [("0", "SUCCEEDED"), ("1", "CANCELED")]:
        with subprocess.Popen([sys.executable, sys.argv[1], "1", y, "0", "10"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as p:
            if y == "1":
                if not ready.wait(8):
                    raise RuntimeError("server did not receive goal")
                p.stdin.close()
            p.wait(15)
            result = json.loads(p.stdout.read().splitlines()[-1])
            print(result)
            if result["state"] != state:
                raise RuntimeError(result)
finally:
    executor.shutdown()
    server.destroy()
    node.destroy_node()
    rclpy.shutdown()
