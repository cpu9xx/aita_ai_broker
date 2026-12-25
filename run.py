"""A机/B机统一入口。sender pull→下单→push，receiver pull→下单，不push。"""

import subprocess
import sys
from datetime import datetime
from pathlib import Path

import userConfig
from gateway_lifecycle import GATEWAY_STOP_FAILED

THIS_DIR = Path(__file__).resolve().parent
PYTHON = sys.executable
GIT = ["git"]
PULL = GIT + ["fetch", "--all"]
RESET = GIT + ["reset", "--hard", "origin/main"]


def git_pull():
    for cmd in (PULL, RESET):
        completed = subprocess.run(cmd, cwd=str(THIS_DIR), text=True, capture_output=True)
        if completed.returncode != 0:
            print(f"run.py: git error ({cmd[1]}): {completed.stderr.strip()}", flush=True)
            return False
    print("run.py: git sync done", flush=True)
    return True


def run_push():
    completed = subprocess.run([PYTHON, "push.py"], cwd=str(THIS_DIR))
    return completed.returncode == 0


def run_broker():
    role = userConfig.role
    if role == "receiver" and not git_pull():
        return "同步目标文件失败"

    result = subprocess.run([PYTHON, "main.py"], cwd=str(THIS_DIR))
    if result.returncode not in (0, GATEWAY_STOP_FAILED):
        target = THIS_DIR / "target" / f"{userConfig.order_date:%Y%m%d}.json"
        if not target.exists():
            return f"缺少目标文件 {target.name}，请检查策略任务"
        return "main.py 调仓或生成报告失败，请查看 reports/broker_failures.log，重跑前先核对 IB 订单"

    failures = []
    if result.returncode == GATEWAY_STOP_FAILED:
        failures.append("关闭 Gateway 失败")

    if role == "sender" and not run_push():
        failures.append("推送目标文件失败")

    if failures:
        return "调仓程序已完成，" + "；".join(failures)
    print(f"run.py: {role} done", flush=True)
    return None


def main():
    try:
        failure = run_broker()
    except Exception as exc:
        print(f"run.py: {exc}", flush=True)
        failure = f"{type(exc).__name__}，请核对 IB 订单和本机任务日志"
    if not failure:
        return 0

    from feishu_sender import send_feishu

    print(f"run.py: {failure}", flush=True)
    send_feishu(failure, title=f"IB Broker 运行失败 {datetime.now():%Y-%m-%d %H:%M} ({userConfig.role})",
                mode="app_text", attempts=3)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
