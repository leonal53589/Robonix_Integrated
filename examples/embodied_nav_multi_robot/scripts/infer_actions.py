"""SongLing policy client. Synthetic observations only, no arm or camera driver."""
import json
from pathlib import Path
import sys

import numpy as np

arm = Path(__file__).resolve().parents[3] / "modules/SongLing_Arm"
sys.path[:0] = [
    str(arm),
    str(arm / "policies/openpi/packages/openpi-client/src"),
    str(arm / "data-collecting"),
    str(arm / "vla/packages/openpi-client/src"),
]
from piperx_toolkit.deploy.openpi_remote import OpenPIRemotePolicy


def infer(prompt, steps, port):
    policy = OpenPIRemotePolicy("127.0.0.1", port, prompt=prompt, observation_format="piperx",
                                action_dim=14, chunk_size=50)
    images = {view: np.zeros((224, 224, 3), dtype=np.uint8)
              for view in ("front", "left_wrist", "right_wrist")}
    state = np.zeros(14, dtype=np.float32)
    actions = np.stack([policy.predict(images, state) for _ in range(steps)])
    if actions.shape != (steps, 14) or not np.isfinite(actions).all():
        raise ValueError("invalid dual-arm actions")
    return dict(state="SUCCEEDED", detail="synthetic observation, no execution", actions=actions.tolist())


if __name__ == "__main__":
    print(json.dumps(infer(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]))))
