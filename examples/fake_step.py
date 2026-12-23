"""Stand-in for real release tooling, so the example runs anywhere.

    python3 fake_step.py <step> <release> [target]

Prints what a real step would do and exits 0. To rehearse failures:

    FAIL_STEP=perf_test    makes that step exit 1
    FAIL_REGION=fic-east-2c  makes the health check for that region exit 1
"""

import os
import sys

step, release = sys.argv[1], sys.argv[2]
target = sys.argv[3] if len(sys.argv) > 3 else ""

if os.environ.get("FAIL_STEP") == step:
    print(f"{step} {release} {target}: simulated failure")
    sys.exit(1)
if step == "health" and os.environ.get("FAIL_REGION") == target:
    print(f"health {target}: error rate 4.2% above 1% threshold (simulated)")
    sys.exit(1)
print(f"{step} {release} {target}".rstrip() + ": ok")
