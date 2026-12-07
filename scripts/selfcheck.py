#!/usr/bin/env python3
"""交付前自测脚本。

用法：
  python3 scripts/selfcheck.py                 # 仅跑核心引擎断言（无需 Flask）
  BASE_URL=http://127.0.0.1:5000 python3 scripts/selfcheck.py   # 额外跑在线 HTTP 冒烟

退出码 0 表示全部通过。
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import engine  # noqa: E402
from app.demo import DEMO_BOARD  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {detail}")


def engine_checks() -> None:
    print("== 引擎规则 ==")
    check("演示数据通过录入校验", engine.validate_board_payload(DEMO_BOARD) == [])

    result = engine.plan_board(DEMO_BOARD)
    check("演示案例存在可行方案", result["feasible"], result.get("message", ""))
    check("4 根挂条各有 2 种搭配", len(result["combos"]) == 4 and
          all(len(sc["combos"]) == 2 for sc in result["combos"]))
    check("枚举空间为 16", result["total_assignments"] == 16)
    check("最优最薄余厚 = 4.0 mm（28-12-12）",
          abs(result["report"]["min_residual_mm"] - 4.0) < 1e-6,
          str(result["report"]["min_residual_mm"]))
    check("最优选组为全 A",
          result["choice"] == {str(sc["strip_id"]): 0 for sc in result["combos"]})

    holes = engine.flatten_holes(DEMO_BOARD)
    pairs = engine.find_overlaps(holes, DEMO_BOARD["width_mm"])
    check("识别出 3 对正反投影重叠", len(pairs) == 3, f"got {len(pairs)}")

    # 翻面镜像：背面 x=1000 / W=1200 -> 投影 200
    h = next(h for h in holes if h["x_mm"] == 1000 and h["face"] == "back")
    px, py = engine.projected_xy(h, 1200)
    check("沿竖边翻面水平镜像 W-x", abs(px - 200) < 1e-9 and abs(py - 200) < 1e-9,
          f"({px},{py})")

    # 同面重叠拦截
    bad = {"width_mm": 300, "height_mm": 300, "thickness_mm": 20, "strips": [
        {"face": "front", "holes": [
            {"x_mm": 100, "y_mm": 100, "diameter_mm": 30},
            {"x_mm": 120, "y_mm": 100, "diameter_mm": 30}]}]}
    errs = engine.validate_board_payload(bad)
    check("同面重叠被拦截", any("同面" in e and "重叠" in e for e in errs), str(errs))

    # 无解场景：薄板 + 重合大孔
    impossible = {"width_mm": 200, "height_mm": 200, "thickness_mm": 10, "strips": [
        {"face": "front", "holes": [
            {"x_mm": 100, "y_mm": 100, "diameter_mm": 8},
            {"x_mm": 40, "y_mm": 40, "diameter_mm": 6}]},
        {"face": "back", "holes": [
            {"x_mm": 100, "y_mm": 100, "diameter_mm": 8},
            {"x_mm": 160, "y_mm": 40, "diameter_mm": 6}]}]}
    r = engine.plan_board(impossible)
    check("余厚非正时报排不出", not r["feasible"] and bool(r["diagnostics"]))


def http_json(base: str, method: str, path: str, payload=None):
    url = base.rstrip("/") + path
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, {"_raw": raw[:200]}
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            return e.code, {}


def http_checks(base: str) -> None:
    print(f"== 在线 HTTP 冒烟（{base}） ==")
    status, health = http_json(base, "GET", "/api/health")
    check("GET /api/health 200", status == 200 and health.get("ok") is True, str(health))

    status, demo = http_json(base, "POST", "/api/demo/boards", {})
    check("POST /api/demo/boards 201", status == 201, f"{status} {demo}")
    bid = demo["board"]["id"]
    hid = demo["board"]["strips"][0]["holes"][0]["id"]
    check("演示方案可行且最薄 4mm", demo.get("feasible") and
          abs(demo["plan"]["min_residual_mm"] - 4.0) < 1e-6)

    status, act = http_json(base, "POST", f"/api/holes/{hid}/actual", {"depth_mm": 12})
    check("回填实测 12mm 成功并重排", status == 200 and act.get("actual_saved"), str(act)[:300])
    plans = act["board"]["plans"]
    check("旧演示表已停用、新表生效",
          any(p["status"] == "retired" and p["retired_reason"] == "actual_updated" for p in plans)
          and plans[0]["status"] == "active", str([(p["version"], p["status"]) for p in plans]))

    status, back = http_json(base, "POST", f"/api/holes/{hid}/actual", {"depth_mm": 9})
    check("更浅回填被 409 拒绝", status == 409 and back.get("code") == "ACTUAL_NOT_DEEPER",
          f"{status} {back}")

    status, bad = http_json(base, "POST", "/api/boards", {
        "name": "校验冒烟", "width_mm": 100, "height_mm": 100, "thickness_mm": 20,
        "strips": [{"face": "front", "holes": [
            {"x_mm": 10, "y_mm": 50, "diameter_mm": 40},
            {"x_mm": 50, "y_mm": 50, "diameter_mm": 6}]}]})
    check("越界孔位返回 400 与错误清单", status == 400 and bool(bad.get("errors")), str(bad)[:300])

    status, page = http_json(base, "GET", "/")
    check("首页 HTML 可访问", status == 200)
    for asset in ("/static/app.js", "/static/styles.css"):
        try:
            with urllib.request.urlopen(base.rstrip("/") + asset, timeout=10) as resp:
                check(f"静态资源 {asset} 200", resp.status == 200)
        except Exception as e:  # noqa: BLE001
            check(f"静态资源 {asset} 200", False, str(e))

    status, lst = http_json(base, "GET", "/api/boards")
    check("展板列表含刚创建的记录", status == 200 and any(b["id"] == bid for b in lst.get("boards", [])))


def main() -> int:
    engine_checks()
    base = os.environ.get("BASE_URL")
    if base:
        http_checks(base)
    print(f"\n结果：{PASS} 通过 / {FAIL} 失败")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
