# -*- coding: utf-8 -*-
"""一次性实际上传三种测试报文；每种仅请求一次，不登录、不扣次。"""

import json
import os
import re
from datetime import datetime

import card_client
from status_reporter import StatusStore


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
INPUT_DIR = os.path.join(BASE_DIR, "upload_test_input")
RESULT_PATH = os.path.join(INPUT_DIR, "report_cases_result.json")
CASES = (
    ("成功6瓶", "success_6", "09:00:00.000", "10:00:00", 1, 6),
    ("失败0瓶", "failure_0", "20:00:00.000", "21:00:00", 0, 0),
    ("成功2瓶", "success_2", "09:00:00.000", "10:00:00", 1, 2),
)


def main():
    today = datetime.now().strftime("%Y-%m-%d")
    results = []
    for label, key, scheduled, end_clock, status, quantity in CASES:
        window_end = today + " " + end_clock
        state_path = os.path.join(INPUT_DIR, "case_%s.json" % key)
        store = StatusStore(state_path)
        store.mark_start(scheduled, "AAA", window_end)
        if status == 1:
            store.mark_success(quantity)
        record = store.next_pending(due_only=False)
        now = datetime.now()
        payload = store.build_payload("AAA", "AAA", now, record)

        logs = []
        # 每个用例在此调用一次；脚本没有循环重试。
        ok, message, data = card_client.rush_record(
            "AAA", payload, status, logs.append
        )
        code_match = re.search(r"code=(\d+)", "\n".join(logs))
        code = int(code_match.group(1)) if code_match else None
        content_matches = (
            data.get("result") == payload
            and int(data.get("status", -1)) == status
        )
        item = {
            "label": label,
            "request_result": payload,
            "request_status": status,
            "upload_ok": ok,
            "server_code": code,
            "server_message": message,
            "server_id": data.get("id"),
            "server_rush_time": data.get("rush_time"),
            "server_result": data.get("result"),
            "server_status": data.get("status"),
            "content_matches": content_matches,
            "decrease_called": False,
        }
        results.append(item)
        print("\n[%s]" % label)
        print("请求：%s" % payload)
        print("响应：id=%s code=%s message=%s content_matches=%s" % (
            item["server_id"], code, message, content_matches
        ))
        print("服务器报文：%s" % item["server_result"])

    with open(RESULT_PATH, "w", encoding="utf-8") as handle:
        json.dump(results, handle, ensure_ascii=False, indent=2)
    all_ok = all(
        item["upload_ok"] and item["server_code"] == 200
        and item["content_matches"]
        for item in results
    )
    print("\n三项核对：%s；未调用登录和扣次接口。" % (
        "全部一致" if all_ok else "存在不一致"
    ))
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
