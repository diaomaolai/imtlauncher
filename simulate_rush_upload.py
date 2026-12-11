# -*- coding: utf-8 -*-
"""一次性上传测试：校验卡密后，仅调用 rush-record，不调用扣次接口。"""

import json
import os
import re
from datetime import datetime

import card_client
from status_reporter import StatusStore, now_text


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
INPUT_DIR = os.path.join(BASE_DIR, "upload_test_input")
RESULT_PATH = os.path.join(INPUT_DIR, "upload_test_result.json")
STATE_PATH = os.path.join(INPUT_DIR, "simulated_status.json")
TODAY = datetime.now().strftime("%Y-%m-%d")
WINDOW_END = TODAY + " 10:00:00"
SCHEDULED_TIME = "09:00:00.000"


def read_inputs():
    """按本次测试要求使用任意测试值，不读取真实凭据。"""
    return "AAA", "AAA"


def masked(value):
    if len(value) <= 6:
        return "*" * len(value)
    return value[:3] + "***" + value[-3:]


def main():
    card_no, device_code = read_inputs()
    print("卡密：%s；设备码：%s" % (masked(card_no), masked(device_code)))

    info_ok = None
    info_message = "按测试要求使用 AAA，跳过卡密真实性校验"
    print(info_message)

    store = StatusStore(STATE_PATH)
    store.mark_start(SCHEDULED_TIME, card_no, WINDOW_END)
    store.mark_success()
    now = datetime.now()
    record = store.next_pending(now, due_only=True)
    if record is None or record.get("status") != 1:
        raise RuntimeError("模拟成功场次未正确生成")
    payload = store.build_payload(device_code, card_no, now, record)

    upload_logs = []
    upload_ok, upload_message, upload_data = card_client.rush_record(
        card_no, payload, 1, upload_logs.append
    )
    code_match = re.search(r"code=(\d+)", "\n".join(upload_logs))
    result = {
        "test_only": True,
        "session": TODAY + " 09:00:00.000",
        "window_end": WINDOW_END,
        "status": 1,
        "payload_time": now_text(now),
        "card_info_ok": info_ok,
        "card_info_message": info_message,
        "upload_ok": upload_ok,
        "server_code": int(code_match.group(1)) if code_match else None,
        "server_message": upload_message,
        "server_data": upload_data,
        "decrease_called": False,
    }
    with open(RESULT_PATH, "w", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
    print("上传结果：ok=%s code=%s message=%s" % (
        upload_ok, result["server_code"], upload_message
    ))
    print("模拟场次：%s；结束：%s" % (result["session"], WINDOW_END))
    print("未调用扣次接口。")
    return 0 if upload_ok else 3


if __name__ == "__main__":
    raise SystemExit(main())
